//! Opt-in, same-UID Unix control for a standalone satellite. Not an HTTP
//! endpoint and not a substitute for the managed supervisor's control plane.
use crate::persistent_watch::Watcher;
use std::{
    fs::{self, File, Permissions},
    io::{self, Read, Write},
    net::Shutdown,
    os::{fd::AsRawFd, unix::{ffi::OsStrExt, fs::{FileTypeExt, MetadataExt, PermissionsExt}, net::{UnixListener, UnixStream}}},
    path::{Path, PathBuf},
    sync::{Arc, RwLock, RwLockReadGuard, RwLockWriteGuard, atomic::{AtomicBool, AtomicU64, Ordering}},
    thread::{self, JoinHandle},
    time::{Duration, Instant},
};

const MAX_ROOT: usize = 1024;
const IO_LIMIT: Duration = Duration::from_secs(2);
const REFRESH: u8 = 1;

fn bad(message: &'static str) -> io::Error { io::Error::other(message) }
fn uid() -> u32 { unsafe { libc::geteuid() } }

fn peer_uid(stream: &UnixStream) -> io::Result<u32> {
    let mut peer=libc::ucred{pid:0,uid:0,gid:0};
    let mut size=std::mem::size_of::<libc::ucred>() as libc::socklen_t;
    let ok=unsafe{libc::getsockopt(stream.as_raw_fd(),libc::SOL_SOCKET,libc::SO_PEERCRED,
        (&mut peer as *mut libc::ucred).cast(),&mut size)};
    if ok!=0{return Err(io::Error::last_os_error())}
    if size as usize!=std::mem::size_of::<libc::ucred>(){return Err(bad("invalid deploy peer identity"))}
    Ok(peer.uid)
}

fn private_directory(socket:&Path)->io::Result<File>{
    let parent=socket.parent().filter(|p|p.is_absolute()).ok_or_else(||bad("deploy socket needs an absolute private directory"))?;
    if socket.file_name().is_none()||fs::canonicalize(parent)?!=parent{return Err(bad("deploy socket directory must be canonical"))}
    let directory=File::open(parent)?;
    let m=directory.metadata()?;
    if !m.is_dir()||m.uid()!=uid()||m.mode()&0o777!=0o700{return Err(bad("deploy socket directory must be owned by the service UID and mode 0700"))}
    Ok(directory)
}

fn read_until(s:&mut UnixStream,mut bytes:&mut [u8],deadline:Instant)->io::Result<()>{
    while !bytes.is_empty(){
        let budget=deadline.saturating_duration_since(Instant::now());
        if budget.is_zero(){return Err(io::ErrorKind::TimedOut.into())}
        s.set_read_timeout(Some(budget))?;
        match s.read(bytes){
            Ok(0)=>return Err(io::ErrorKind::UnexpectedEof.into()),
            Ok(n)=>bytes=&mut bytes[n..],
            Err(e) if e.kind()==io::ErrorKind::Interrupted=>{},
            Err(e)=>return Err(e)
        }
    }
    Ok(())
}

fn handle(mut stream:UnixStream,root:&Path,watcher:&Watcher)->io::Result<()>{
    if peer_uid(&stream)?!=uid(){return Err(io::ErrorKind::PermissionDenied.into())}
    let deadline=Instant::now()+IO_LIMIT;
    let mut header=[0;3];
    read_until(&mut stream,&mut header,deadline)?;
    let len=u16::from_be_bytes([header[1],header[2]]) as usize;
    if header[0]!=REFRESH||len==0||len>MAX_ROOT{return Err(bad("invalid deploy request"))}
    let mut body=vec![0;len];
    read_until(&mut stream,&mut body,deadline)?;
    stream.set_write_timeout(Some(IO_LIMIT))?;
    // The request only names a configured root. Never open a path from it.
    let response=if body!=root.as_os_str().as_bytes(){[0u8;9]}else{
        let mut r=[0u8;9];
        if let Ok(ticket)=watcher.request_refresh(){
            r[0]=1;
            r[1..].copy_from_slice(&ticket.to_be_bytes());
        }
        r
    };
    stream.write_all(&response)
}

// Opt-in standalone PHP dispatch gate. An acknowledged refresh never waits
// for handlers already running. The first new generation is admitted only
// after those handlers drain and PHP reports that its opcode cache is fenced.
pub(crate) struct OpcodeGate{
    lock:RwLock<()>,
    applied:AtomicU64,
    watcher:Arc<Watcher>,
    follow_observer:bool,
}
#[allow(dead_code)] // Guards pin scope through PHP teardown.
pub(crate) enum Admission<'a>{
    Current(u64,RwLockReadGuard<'a,()>),
    Refresh(u64,RwLockWriteGuard<'a,()>),
}
impl OpcodeGate{
    pub(crate) fn new(watcher:Arc<Watcher>)->Self{
        Self{lock:RwLock::new(()),applied:AtomicU64::new(0),watcher,follow_observer:false}
    }
    // Dynamic Classic database admission must pin the actual observed
    // generation, including filesystem changes, not only explicit refreshes.
    pub(crate) fn for_observer(watcher:Arc<Watcher>)->Self{
        Self{follow_observer:true,..Self::new(watcher)}
    }
    fn expected(&self)->Option<u64>{
        if self.follow_observer{self.watcher.observer_generation().checked_sub(1)}
        else{Some(self.watcher.refresh_ticket())}
    }
    pub(crate) fn observer_epoch(&self,ticket:u64)->Option<u64>{
        if self.follow_observer{ticket.checked_add(1)}else{None}
    }
    pub(crate) fn enter(&self)->Option<Admission<'_>>{
        let reader=self.lock.try_read().ok()?;
        let expected=self.expected()?;
        if self.applied.load(Ordering::Acquire)==expected{return Some(Admission::Current(expected,reader))}
        drop(reader);
        let writer=self.lock.try_write().ok()?;
        Some(Admission::Refresh(self.expected()?,writer))
    }
    pub(crate) fn publish(&self,ticket:u64){self.applied.store(ticket,Ordering::Release);}
}

struct SocketFile{_directory:File,path:PathBuf,dev:u64,ino:u64}
impl Drop for SocketFile{
    fn drop(&mut self){
        if let Ok(m)=fs::symlink_metadata(&self.path){
            if m.file_type().is_socket()&&(m.dev(),m.ino())==(self.dev,self.ino){let _=fs::remove_file(&self.path);}
        }
    }
}

pub(crate) struct Control{stop:Arc<AtomicBool>,worker:Option<JoinHandle<()>>,_socket:SocketFile}
impl Control{
    pub(crate) fn start(socket:&Path,root:PathBuf,watcher:Arc<Watcher>)->io::Result<Self>{
        if root.as_os_str().as_bytes().len()>MAX_ROOT||!root.is_absolute()||socket.starts_with(&root){
            return Err(bad("deploy socket must be outside the configured root"))
        }
        let dir=private_directory(socket)?;
        // The private parent FD pins the directory for bind and cleanup.
        let path=PathBuf::from(format!("/proc/self/fd/{}",dir.as_raw_fd())).join(socket.file_name().unwrap());
        // Refuse an existing socket; never unlink an active daemon's endpoint.
        let listener=UnixListener::bind(&path)?;
        let m=fs::symlink_metadata(&path)?;
        let guard=SocketFile{_directory:dir,path,dev:m.dev(),ino:m.ino()};
        fs::set_permissions(&guard.path,Permissions::from_mode(0o600))?;
        listener.set_nonblocking(true)?;
        let stop=Arc::new(AtomicBool::new(false));
        let signal=stop.clone();
        let worker=thread::Builder::new().name("tensekai-deploy-control".into()).spawn(move||{
            while !signal.load(Ordering::Acquire){
                match listener.accept(){
                    Ok((stream,_))=>{let _=handle(stream,&root,&watcher);}
                    Err(e) if e.kind()==io::ErrorKind::WouldBlock=>thread::park_timeout(Duration::from_millis(25)),
                    Err(e) if e.kind()==io::ErrorKind::Interrupted=>{},
                    Err(_)=>break,
                }
            }
        })?;
        Ok(Self{stop,worker:Some(worker),_socket:guard})
    }
}
impl Drop for Control{
    fn drop(&mut self){
        self.stop.store(true,Ordering::Release);
        if let Some(t)=self.worker.take(){t.thread().unpark();let _=t.join();}
    }
}

fn client(root:&Path,socket:&Path)->io::Result<u64>{
    let bytes=root.as_os_str().as_bytes();
    if !root.is_absolute()||bytes.len()>MAX_ROOT||fs::canonicalize(root)?!=root{
        return Err(bad("use the configured canonical absolute deployment directory"))
    }
    let dir=private_directory(socket)?;
    let pinned=PathBuf::from(format!("/proc/self/fd/{}",dir.as_raw_fd())).join(socket.file_name().unwrap());
    let m=fs::symlink_metadata(&pinned)?;
    if !m.file_type().is_socket()||m.uid()!=uid()||m.mode()&0o777!=0o600{return Err(bad("invalid deploy control socket"))}
    let mut stream=UnixStream::connect(&pinned)?;
    if peer_uid(&stream)?!=uid(){return Err(io::ErrorKind::PermissionDenied.into())}
    stream.set_write_timeout(Some(IO_LIMIT))?;
    let mut frame=Vec::with_capacity(3+bytes.len());
    frame.push(REFRESH);
    frame.extend_from_slice(&(bytes.len() as u16).to_be_bytes());
    frame.extend_from_slice(bytes);
    stream.write_all(&frame)?;
    stream.shutdown(Shutdown::Write)?;
    let mut response=[0u8;9];
    read_until(&mut stream,&mut response,Instant::now()+IO_LIMIT)?;
    if response[0]!=1{return Err(bad("deploy refresh refused for this root"))}
    let ticket=u64::from_be_bytes(response[1..].try_into().unwrap());
    if ticket==0{return Err(bad("invalid deploy refresh ticket"))}
    Ok(ticket)
}

pub(crate) fn cli(args:&[String])->io::Result<()>{
    let [action,root_flag,root,socket_flag,socket]=args else{
        return Err(bad("usage: deploy refresh --root ABSOLUTE_DIRECTORY --socket PRIVATE_SOCKET"))
    };
    if action!="refresh"||root_flag!="--root"||socket_flag!="--socket"{
        return Err(bad("usage: deploy refresh --root ABSOLUTE_DIRECTORY --socket PRIVATE_SOCKET"))
    }
    let ticket=client(Path::new(root),Path::new(socket))?;
    println!("{{\"status\":\"accepted\",\"ticket\":{ticket}}}");
    Ok(())
}

#[cfg(test)]
mod tests{
    use super::*;
    use crate::http_cache::Cache;
    use std::sync::atomic::AtomicU64;

    #[test]
    fn local_command_accepts_configured_classic_root_only(){
        let base=std::env::temp_dir().join(format!("tensekai-deploy-control-{}",std::process::id()));
        fs::create_dir(&base).unwrap();
        struct Cleanup(PathBuf);
        impl Drop for Cleanup{fn drop(&mut self){let _=fs::remove_dir_all(&self.0);}}
        let _cleanup=Cleanup(base.clone());
        let private=base.join("control");
        fs::create_dir(&private).unwrap();
        fs::set_permissions(&private,Permissions::from_mode(0o700)).unwrap();
        let a=base.join("a");
        let b=base.join("b");
        fs::create_dir(&a).unwrap();
        fs::create_dir(&b).unwrap();
        let generation=Arc::new(AtomicU64::new(0));
        let cache=Arc::new(Cache::new(4096,4,512));
        let watcher=Arc::new(Watcher::start(a.clone(),a.clone(),vec![],generation.clone(),cache.clone(),false).unwrap());
        let socket=private.join("deploy.sock");
        let control=Control::start(&socket,a.clone(),watcher.clone()).unwrap();
        let gate=OpcodeGate::new(watcher.clone());
        let old_handler=gate.enter().expect("original generation");
        assert!(matches!(&old_handler,Admission::Current(0,_)));
        assert!(Control::start(&socket,a.clone(),watcher).is_err());
        let old=cache.epoch().unwrap();
        assert!(client(&b,&socket).is_err());
        assert_eq!(cache.epoch(),Some(old));
        assert_eq!(client(&a,&socket).unwrap(),1);
        assert_ne!(cache.epoch(),Some(old));
        assert!(gate.enter().is_none(),"no new PHP while the old handler drains");
        drop(old_handler);
        let refresh=gate.enter().expect("exclusive refresh");
        assert!(matches!(&refresh,Admission::Refresh(1,_)));
        assert!(gate.enter().is_none());
        gate.publish(1);
        drop(refresh);
        assert!(matches!(gate.enter(),Some(Admission::Current(1,_))));
        let start=Instant::now();
        while generation.load(Ordering::Acquire)!=2{
            assert!(start.elapsed()<Duration::from_secs(5));
            thread::sleep(Duration::from_millis(10));
        }
        drop(control);
        assert!(!socket.exists());
    }
}
