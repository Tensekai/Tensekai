//! Tenant-identity file observer. The pinned private root is never opened as
//! a privileged master. Request handlers read a compiled immutable snapshot.
use crate::madosho_rules::Policy;
use std::{ffi::{CString,CStr},fs::File,io::{self,Read,Write},os::{fd::{AsRawFd,FromRawFd},unix::{fs::MetadataExt,net::UnixStream}},path::Path,sync::{Arc,RwLock,atomic::{AtomicBool,Ordering}},thread::{self,JoinHandle},time::{Duration,Instant,SystemTime,UNIX_EPOCH}};
const LIMIT:usize=16*1024;
const LOG_LIMIT:u64=1024*1024;
pub struct Active{pub policy:Option<Arc<Policy>>,pub cache_allowed:bool}
pub type Snapshot=Arc<RwLock<Active>>;
#[derive(PartialEq,Eq)]
enum Source{Missing,Bytes(Vec<u8>),Invalid(&'static str)}
fn open(root:&File,name:&CStr,flags:i32,mode:u32)->io::Result<File>{
    let fd=unsafe{libc::openat(root.as_raw_fd(),name.as_ptr(),flags|libc::O_CLOEXEC|libc::O_NOFOLLOW|libc::O_NONBLOCK,mode)};
    if fd<0{return Err(io::Error::last_os_error())}
    Ok(unsafe{File::from_raw_fd(fd)})
}
fn source(root:&File)->Source{
    let f=match open(root,c"Madosho.rules",libc::O_RDONLY,0){
        Ok(f)=>f,
        Err(e) if e.kind()==io::ErrorKind::NotFound=>return Source::Missing,
        Err(_)=>return Source::Invalid("E_OPEN"),
    };
    match f.metadata(){
        Ok(m) if m.is_file()&&m.nlink()==1&&m.len()<=LIMIT as u64=>{},
        _=>return Source::Invalid("E_FILE"),
    }
    let mut buf=Vec::new();
    if f.take((LIMIT+1) as u64).read_to_end(&mut buf).is_err(){return Source::Invalid("E_READ")}
    if buf.len()>LIMIT{return Source::Invalid("E_SIZE")}
    Source::Bytes(buf)
}
fn diagnostic(root:&File,line:usize,code:&str,had_valid:bool){
    let ms=SystemTime::now().duration_since(UNIX_EPOCH).unwrap_or_default().as_millis();
    let action=if had_valid{"last-good"}else{"default-front-controller"};
    let record=format!("ts_unix_ms={ms} severity=ERROR file=Madosho.rules line={line} code={code} action={action}\n");
    // Reject symlinks, special files and existing hard links before append.
    // This is tenant-writable diagnostics, not authoritative audit evidence.
    let result=(||->io::Result<()>{
        let mut f=open(root,c"Madosho.rules.errors.log",libc::O_WRONLY|libc::O_CREAT|libc::O_APPEND,0o600)?;
        let m=f.metadata()?;
        if !m.is_file()||m.nlink()!=1||m.uid()!=unsafe{libc::geteuid()}||m.mode()&0o077!=0||m.len().saturating_add(record.len() as u64)>LOG_LIMIT{
            return Err(io::Error::other("unsafe or full diagnostic log"))
        }
        f.write_all(record.as_bytes())
    })();
    if result.is_err(){eprintln!("TENSEKAI_MADOSHO_RULES_DIAGNOSTIC_UNAVAILABLE code={code} action={action}");}
}
struct Broker{socket:UnixStream}
impl Broker{
    fn connect(managed:bool)->io::Result<Option<(Self,Option<Vec<u8>>)>>{
        let Some(value)=std::env::var_os("TENSEKAI_MADOSHO_RULES_STATE_FD")else{return Ok(None)};
        std::env::remove_var("TENSEKAI_MADOSHO_RULES_STATE_FD");
        if !managed{return Err(io::Error::other("Madosho.rules state requires supervised worker"))}
        let fd=value.to_str().and_then(|v|v.parse::<i32>().ok()).filter(|fd|*fd>=3).ok_or_else(||io::Error::other("invalid state channel"))?;
        if unsafe{libc::fcntl(fd,libc::F_GETFD)}<0{return Err(io::Error::last_os_error())}
        if unsafe{libc::fcntl(fd,libc::F_SETFD,libc::FD_CLOEXEC)}<0{return Err(io::Error::last_os_error())}
        let mut socket=unsafe{UnixStream::from_raw_fd(fd)};
        socket.peer_addr()?;
        socket.set_read_timeout(Some(Duration::from_secs(5)))?;
        socket.set_write_timeout(Some(Duration::from_secs(5)))?;
        let mut h=[0u8;4];socket.read_exact(&mut h)?;
        let n=u32::from_be_bytes(h);
        let initial=if n==u32::MAX{None}else{
            if n as usize>LIMIT{return Err(io::Error::other("invalid state length"))}
            let mut bytes=vec![0;n as usize];socket.read_exact(&mut bytes)?;Some(bytes)
        };
        Ok(Some((Self{socket},initial)))
    }
    fn commit(&mut self,bytes:&[u8])->io::Result<()>{
        self.socket.write_all(&(bytes.len() as u32).to_be_bytes())?;
        self.socket.write_all(bytes)?;
        let mut ack=[0];self.socket.read_exact(&mut ack)?;
        if ack[0]!=1{return Err(io::Error::other("state commit refused"))}
        Ok(())
    }
}
struct Loader{cache:Arc<crate::http_cache::Cache>,root:File,snapshot:Snapshot,last:Option<Source>,valid:bool,broker:Option<Broker>,durable:bool,commit_failed:bool}
impl Loader{
    fn update(&mut self)->io::Result<()>{
        let next=source(&self.root);
        if self.last.as_ref()==Some(&next){return Ok(())}
        // Fence every observed source change, including invalid/deleted policy.
        // Hold the snapshot write lock while advancing the cache epoch.
        {
            let mut slot=self.snapshot.write().map_err(|_|io::Error::other("routing state poisoned"))?;
            slot.cache_allowed=false;
            if !self.cache.clear(){return Err(io::Error::other("cache invalidation failed"))}
        }
        match &next{
            Source::Missing if !self.valid=>{},
            Source::Missing=>diagnostic(&self.root,0,"E_REMOVED",true),
            Source::Invalid(code)=>diagnostic(&self.root,0,code,self.valid),
            Source::Bytes(bytes)=>match std::str::from_utf8(bytes){
                Err(_)=>diagnostic(&self.root,0,"E_UTF8",self.valid),
                Ok(s)=>match Policy::compile(s){
                    Err(e)=>diagnostic(&self.root,e.line,e.code,self.valid),
                    Ok(p)=>{
                        if self.durable{
                            // An acknowledgement is required before publication.
                            // A broken channel is never treated as volatile mode.
                            let result=self.broker.as_mut().ok_or_else(||io::Error::other("state broker unavailable")).and_then(|b|b.commit(bytes));
                            if let Err(e)=result{
                                self.broker.take();
                                if !self.commit_failed{diagnostic(&self.root,0,"E_STATE_COMMIT",self.valid);self.commit_failed=true;}
                                return Err(e)
                            }
                        }
                        self.commit_failed=false;
                        let empty=p.is_empty();
                        match self.snapshot.write(){
                            Ok(mut slot)=>{slot.policy=if empty{None}else{Some(Arc::new(p))};slot.cache_allowed=true;self.valid=true;}
                            Err(_)=>{eprintln!("TENSEKAI_MADOSHO_RULES_SNAPSHOT_POISONED");}
                        }
                    }
                }
            }
        }
        self.last=Some(next);Ok(())
    }
}
fn watch(root:&File)->io::Result<File>{
    let raw=unsafe{libc::inotify_init1(libc::IN_NONBLOCK|libc::IN_CLOEXEC)};
    if raw<0{return Err(io::Error::last_os_error())}
    let f=unsafe{File::from_raw_fd(raw)};
    let path=CString::new(format!("/proc/self/fd/{}",root.as_raw_fd())).unwrap();
    let mask=libc::IN_CLOSE_WRITE|libc::IN_MOVED_TO|libc::IN_MOVED_FROM|libc::IN_DELETE|libc::IN_ATTRIB|libc::IN_CREATE|libc::IN_MOVE_SELF|libc::IN_DELETE_SELF;
    if unsafe{libc::inotify_add_watch(f.as_raw_fd(),path.as_ptr(),mask)}<0{return Err(io::Error::last_os_error())}
    Ok(f)
}
pub struct Watcher{pub snapshot:Snapshot,stop:Arc<AtomicBool>,thread:Option<JoinHandle<()>>}
impl Watcher{
    pub fn start(root:&Path,managed:bool,cache:Arc<crate::http_cache::Cache>)->io::Result<Self>{
        let root=File::open(root)?;
        if !root.metadata()?.is_dir(){return Err(io::Error::other("invalid private root"))}
        let mut fd=match watch(&root){Ok(f)=>Some(f),Err(_)=>{eprintln!("TENSEKAI_MADOSHO_RULES_WATCH_FALLBACK");None}};
        let snapshot=Arc::new(RwLock::new(Active{policy:None,cache_allowed:false}));
        let (broker,initial)=match Broker::connect(managed)?{Some((b,initial))=>(Some(b),initial),None=>(None,None)};
        let durable=broker.is_some();
        let mut loader=Loader{cache,root,snapshot:snapshot.clone(),last:None,valid:false,broker,durable,commit_failed:false};
        if let Some(bytes)=initial{
            let policy=Policy::compile(std::str::from_utf8(&bytes).map_err(|_|io::Error::other("invalid committed Madosho.rules"))?).map_err(|_|io::Error::other("invalid committed Madosho.rules"))?;
            if !policy.is_empty(){let mut slot=snapshot.write().map_err(|_|io::Error::other("routing state poisoned"))?;slot.policy=Some(Arc::new(policy));slot.cache_allowed=true;}
            loader.valid=true;
            loader.last=Some(Source::Bytes(bytes));
        }
        if let Err(e)=loader.update(){if !loader.valid{return Err(e)}}
        let stop=Arc::new(AtomicBool::new(false));
        let signal=stop.clone();
        let thread=thread::Builder::new().name("madosho_rules-watch".into()).spawn(move||{
            let mut last=Instant::now();let mut buf=[0u8;8192];
            while !signal.load(Ordering::Acquire){
                thread::park_timeout(Duration::from_millis(250));
                if signal.load(Ordering::Acquire){break}
                let mut broken=false;
                let dirty=match fd.as_mut(){
                    Some(f)=>match f.read(&mut buf){
                        Ok(n)=>n>0,
                        Err(e) if e.kind()==io::ErrorKind::WouldBlock=>false,
                        Err(_)=>{broken=true;true},
                    },
                    None=>false,
                };
                if broken{fd=None;}
                // Periodic reconciliation covers overflow/lost watch and
                // unsupported filesystems; no filesystem access per request.
                if dirty||last.elapsed()>=Duration::from_secs(5){let _=loader.update();last=Instant::now();}
            }
        })?;
        Ok(Self{snapshot,stop,thread:Some(thread)})
    }
}
impl Drop for Watcher{
    fn drop(&mut self){
        self.stop.store(true,Ordering::Release);
        if let Some(t)=self.thread.take(){t.thread().unpark();let _=t.join();}
    }
}
