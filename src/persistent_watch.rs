//! Bounded tenant-local deployment watcher. Reads only bounded Madosho files;
//! all other files are observed through event-triggered metadata reconciliation. The HTTP path
//! reads an atomic generation and never accesses the filesystem.
use std::{collections::BTreeMap,ffi::{CString,OsStr,OsString},fs::{self,File},io::{self,Read},os::{fd::{AsRawFd,FromRawFd},unix::{ffi::OsStrExt,fs::MetadataExt}},path::{Path,PathBuf},sync::{Arc,Mutex,atomic::{AtomicBool,AtomicU64,Ordering}},thread::{self,JoinHandle},time::Duration};
const MAX_ENTRIES:usize=100_000;
const MAX_DIRS:usize=8192;
const MAX_DEPTH:usize=64;
const MAX_PATH_BYTES:usize=32*1024*1024;
const DEBOUNCE_MS:i32=200;
const RECOVERY_MS:i32=1000;
const MARKER:&str=".tensekai-generation";
type Fingerprint=(u64,u64,u32,u64,i64,i64,i64,i64);
#[derive(Default, PartialEq, Eq)]
struct Snapshot {
    local:BTreeMap<PathBuf,Fingerprint>,
    extra:crate::observer_scope::Extras,
}
fn changed_entries<K:Ord,V:Eq>(old:&BTreeMap<K,V>,new:&BTreeMap<K,V>)->usize{
    old.iter().filter(|(path,stamp)|new.get(*path)!=Some(*stamp)).count()
        +new.keys().filter(|path|!old.contains_key(*path)).count()
}
fn error(msg:&str)->io::Error{io::Error::other(msg)}
pub fn default_excludes()->Vec<PathBuf>{
    [".git","node_modules","storage/logs","storage/framework/cache","storage/framework/sessions",
     "storage/framework/views","public/uploads","Madosho.rules.errors.log"].into_iter().map(PathBuf::from).collect()
}
pub fn validate_excludes(excludes:&[PathBuf])->io::Result<()>{
    if excludes.len()>128{return Err(error("too many persistent watch exclusions"))}
    for path in excludes{
        if path.as_os_str().is_empty()||path.as_os_str().as_bytes().len()>1024||
            !path.components().all(|c|matches!(c,std::path::Component::Normal(_)))||
            path==Path::new(MARKER)||Path::new("public/index.php").starts_with(path){
            return Err(error("invalid persistent watch exclusion"))
        }
    }
    Ok(())
}
fn ignored(relative:&Path,excludes:&[PathBuf])->bool{
    excludes.iter().any(|p|relative.starts_with(p))
}
fn fingerprint(m:&fs::Metadata)->Fingerprint{
    (m.dev(),m.ino(),m.mode(),m.len(),m.mtime(),m.mtime_nsec(),m.ctime(),m.ctime_nsec())
}
fn inotify()->io::Result<File>{
    let raw=unsafe{libc::inotify_init1(libc::IN_NONBLOCK|libc::IN_CLOEXEC)};
    if raw<0{return Err(io::Error::last_os_error())}
    Ok(unsafe{File::from_raw_fd(raw)})
}
#[derive(Clone)]
enum Filter { Owned(PathBuf), Discovery(PathBuf), Name(OsString) }
struct Watches { fd:File, filters:BTreeMap<i32,Vec<Filter>>, effective_excludes:Vec<PathBuf> }
impl Watches {
    fn new()->io::Result<Self>{Ok(Self{fd:inotify()?,filters:BTreeMap::new(),effective_excludes:Vec::new()})}
    fn add(&mut self,dir:&File,filter:Filter)->io::Result<()>{
        let path=CString::new(format!("/proc/self/fd/{}",dir.as_raw_fd()))?;
        let mask=libc::IN_CLOSE_WRITE|libc::IN_MOVED_TO|libc::IN_MOVED_FROM|libc::IN_DELETE|
            libc::IN_ATTRIB|libc::IN_CREATE|libc::IN_MOVE_SELF|libc::IN_DELETE_SELF|libc::IN_ONLYDIR;
        let wd=unsafe{libc::inotify_add_watch(self.fd.as_raw_fd(),path.as_ptr(),mask)};
        if wd<0{return Err(io::Error::last_os_error())}
        self.filters.entry(wd).or_default().push(filter);
        Ok(())
    }
    // Watch each ancestor by the exact next component. This catches atomic
    // replacement and missing-parent creation without following symlinks.
    fn path(&mut self,scope:&File,path:&Path,extra:bool)->io::Result<()>{
        let mut parent=scope.try_clone()?;
        let mut parts=path.components().peekable();
        while let Some(part)=parts.next(){
            let name=part.as_os_str();
            self.add(&parent,Filter::Name(name.to_owned()))?;
            if parts.peek().is_none(){break}
            match crate::observer_scope::subdir(&parent,Path::new(name)){
                Ok(dir)=>parent=dir,
                Err(e) if e.kind()==io::ErrorKind::NotFound=>break,
                Err(e)=>return Err(e),
            }
            if extra {self.add(&parent,Filter::Name("Madosho".into()))?;}
        }
        Ok(())
    }
    fn drain(&mut self,excludes:&[PathBuf])->bool{
        let mut dirty=false;let mut buf=[0u8;16384];
        let header=std::mem::size_of::<libc::inotify_event>();
        for _ in 0..16{
            match self.fd.read(&mut buf){
                Ok(n) if n>0=>{
                    let mut offset=0;
                    while offset+header<=n{
                        let ev=unsafe{std::ptr::read_unaligned(buf.as_ptr().add(offset).cast::<libc::inotify_event>())};
                        let end=offset+header+ev.len as usize;
                        if end>n{return true}
                        let raw=&buf[offset+header..end];
                        let name=OsStr::from_bytes(raw.split(|b|*b==0).next().unwrap_or_default());
                        offset=end;
                        if ev.mask&(libc::IN_Q_OVERFLOW|libc::IN_IGNORED|libc::IN_UNMOUNT|libc::IN_MOVE_SELF|libc::IN_DELETE_SELF)!=0{
                            dirty=true;continue
                        }
                        let Some(filters)=self.filters.get(&ev.wd)else{dirty=true;continue};
                        dirty|=filters.iter().any(|filter|match filter{
                            Filter::Name(wanted)=>wanted.as_os_str()==name,
                            Filter::Owned(relative)=>!ignored(&relative.join(name),excludes)&&!ignored(&relative.join(name),&self.effective_excludes),
                            Filter::Discovery(relative)=>name==OsStr::new("Madosho")||
                                (ev.mask&libc::IN_ISDIR!=0&&!ignored(&relative.join(name),excludes)&&!ignored(&relative.join(name),&self.effective_excludes)),
                        });
                    }
                    if offset!=n{return true}
                },
                Ok(_)=>return true,
                Err(e) if e.kind()==io::ErrorKind::WouldBlock=>return dirty,
                Err(e) if e.kind()==io::ErrorKind::Interrupted=>continue,
                Err(_)=>return true,
            }
        }
        true // bounded drain exhausted: conservatively reconcile
    }
}
fn eventfd()->io::Result<File>{
    let raw=unsafe{libc::eventfd(0,libc::EFD_CLOEXEC|libc::EFD_NONBLOCK)};
    if raw<0{return Err(io::Error::last_os_error())}
    Ok(unsafe{File::from_raw_fd(raw)})
}
fn wake(fd:&File){
    let one=1u64.to_ne_bytes();
    loop{
        let n=unsafe{libc::write(fd.as_raw_fd(),one.as_ptr().cast(),one.len())};
        if n>=0||io::Error::last_os_error().kind()!=io::ErrorKind::Interrupted{return}
    }
}
fn wait_for_event(watches:&Watches,signal:&File,timeout:i32)->io::Result<()>{
    let mut fds=[
        libc::pollfd{fd:watches.fd.as_raw_fd(),events:libc::POLLIN,revents:0},
        libc::pollfd{fd:signal.as_raw_fd(),events:libc::POLLIN,revents:0},
    ];
    loop{
        let n=unsafe{libc::poll(fds.as_mut_ptr(),fds.len() as libc::nfds_t,timeout)};
        if n>=0{
            let mut counter=0u64;
            if fds[1].revents&libc::POLLIN!=0{
                unsafe{libc::read(signal.as_raw_fd(),(&mut counter as *mut u64).cast(),8);}
            }
            if fds.iter().any(|p|p.revents&(libc::POLLERR|libc::POLLHUP|libc::POLLNVAL)!=0){
                return Err(error("observer poll failed"))
            }
            return Ok(())
        }
        let e=io::Error::last_os_error();
        if e.kind()!=io::ErrorKind::Interrupted{return Err(e)}
    }
}
// Build a fresh watch set while scanning: changes to already visited
// directories are queued in the new FD. Every scan is bounded. The root
// belongs to this unprivileged satellite, not to the privileged master.
#[cfg(test)]
fn scan(scope:&File,app_relative:&Path,excludes:&[PathBuf],require_marker:bool,stale:impl Fn()->bool)->io::Result<(Snapshot,Watches,std::collections::BTreeSet<PathBuf>)>{
    scan_protected(scope,app_relative,excludes,&[],require_marker,stale)
}
fn scan_protected(scope:&File,app_relative:&Path,excludes:&[PathBuf],protected:&[PathBuf],require_marker:bool,stale:impl Fn()->bool)->io::Result<(Snapshot,Watches,std::collections::BTreeSet<PathBuf>)>{
    let mut fd=Watches::new()?;
    fd.path(scope,app_relative,false)?;
    let project=crate::observer_scope::subdir(scope,app_relative)?;
    fd.add(&project,Filter::Owned(PathBuf::new()))?;
    let config=crate::observer_scope::settings(&project)?;
    let extra=crate::observer_scope::normalize_paths(scope,&config.extra)?;
    let local_excludes=crate::observer_scope::normalize_paths(&project,&config.exclude)?;
    // Runtime data may be ignored, never the declaration, mandatory
    // generation marker, known framework source, or an approved entrypoint.
    let reserved=["Madosho",".tensekai-generation","public/index.php","composer.json","composer.lock",".env","vendor","bootstrap","config","routes","app"];
    for path in &local_excludes{
        if reserved.iter().map(Path::new).chain(protected.iter().map(PathBuf::as_path)).any(|p|p.starts_with(path)||path.starts_with(p))||
            path.extension().and_then(|x|x.to_str()).is_some_and(|x|["php","phtml","phar"].iter().any(|v|x.eq_ignore_ascii_case(v))){
            return Err(io::Error::new(io::ErrorKind::InvalidData,"observer exclusion overlaps protected source"))
        }
    }
    let mut effective=excludes.to_vec();
    effective.extend(local_excludes);
    // HTTP rules have a separate last-good live loader and must not
    // request a bootstrap generation change in a standalone application.
    effective.push(PathBuf::from("Madosho.rules"));
    effective.sort_unstable();effective.dedup();
    validate_excludes(&effective)?;
    fd.effective_excludes=effective.clone();
    let excludes=effective.as_slice();
    for path in &extra {fd.path(scope,path,true)?;}
    let mut snapshot=Snapshot {
        extra:crate::observer_scope::extras(scope,app_relative,&extra,true)?,
        ..Default::default()
    };
    let mut pending=vec![(PathBuf::new(),0usize)];
    let mut dirs=0usize;let mut entries=0usize;let mut bytes=0usize;
    while let Some((relative,depth))=pending.pop(){
        if stale(){return Err(io::ErrorKind::Interrupted.into())}
        dirs+=1;
        if depth>MAX_DEPTH||dirs>MAX_DIRS{return Err(error("persistent watch directory limit exceeded"))}
        let directory=crate::observer_scope::subdir(&project,&relative)?;
        let path=PathBuf::from(format!("/proc/self/fd/{}",directory.as_raw_fd()));
        fd.add(&directory,Filter::Discovery(relative.clone()))?;
        if depth>0 && config.isekai==Some(true)
            && crate::observer_scope::settings(&directory)?.isekai.is_some() {
            // Boundary contents belong to the child, not to the parent.
            continue;
        }
        fd.add(&directory,Filter::Owned(relative.clone()))?;
        for entry in fs::read_dir(&path)?{
            if stale(){return Err(io::ErrorKind::Interrupted.into())}
            let entry=entry?;
            entries+=1;
            if entries>MAX_ENTRIES{return Err(error("persistent watch entry limit exceeded"))}
            let rel=relative.join(entry.file_name());
            if ignored(&rel,excludes){continue}
            bytes=bytes.saturating_add(rel.as_os_str().as_bytes().len());
            if bytes>MAX_PATH_BYTES{return Err(error("persistent watch path budget exceeded"))}
            let m=fs::symlink_metadata(entry.path())?;
            if m.is_dir(){pending.push((rel,depth+1));}
            else if m.is_file()||m.file_type().is_symlink(){snapshot.local.insert(rel,fingerprint(&m));}
        }
    }
    // An explicit deployment marker remains mandatory, and must not be
    // a symlink or special file. Its metadata is in the snapshot too.
    match fs::symlink_metadata(format!("/proc/self/fd/{}/{MARKER}",project.as_raw_fd())){
        Ok(m) if m.is_file()=>{},
        Err(e) if !require_marker&&e.kind()==io::ErrorKind::NotFound=>{},
        _=>return Err(error("invalid persistent generation marker")),
    }
    if crate::observer_scope::settings(&project)?!=config {
        return Err(io::Error::new(io::ErrorKind::InvalidData,"observer config changed during scan"));
    }
    let discovered=discover_apps_watched(scope,app_relative,excludes,&stale,Some(&mut fd))?;
    Ok((snapshot,fd,discovered))
}
// Boundary discovery is deliberately separate from the parent file snapshot.
// Scan only directory entries and exact Madosho declarations, including below
// explicit false boundaries. An error in a child discovery does not invalidate
// the parent's published generation or give the child routing authority.
#[cfg(test)]
fn discover_apps(scope:&File,app_relative:&Path,excludes:&[PathBuf],stale:impl Fn()->bool)->io::Result<std::collections::BTreeSet<PathBuf>>{
    discover_apps_watched(scope,app_relative,excludes,stale,None)
}
fn discover_apps_watched(scope:&File,app_relative:&Path,excludes:&[PathBuf],stale:impl Fn()->bool,mut watches:Option<&mut Watches>)->io::Result<std::collections::BTreeSet<PathBuf>>{
    let project=crate::observer_scope::subdir(scope,app_relative)?;
    let mut found=std::collections::BTreeSet::new();
    let mut pending=vec![(PathBuf::new(),0usize)];
    let(mut dirs,mut entries,mut bytes)=(0usize,0usize,0usize);
    while let Some((relative,depth))=pending.pop(){
        if stale(){return Err(io::ErrorKind::Interrupted.into())}
        dirs+=1;
        if dirs>MAX_DIRS||depth>MAX_DEPTH{return Err(error("observer discovery directory limit"))}
        let directory=crate::observer_scope::subdir(&project,&relative)?;
        if let Some(f)=watches.as_deref_mut(){f.add(&directory,Filter::Discovery(relative.clone()))?;}
        if depth>0&&crate::observer_scope::settings(&directory)?.isekai==Some(true){
            found.insert(relative.clone());
        }
        let path=PathBuf::from(format!("/proc/self/fd/{}",directory.as_raw_fd()));
        for item in fs::read_dir(path)?{
            if stale(){return Err(io::ErrorKind::Interrupted.into())}
            let item=item?;
            entries+=1;
            if entries>MAX_ENTRIES{return Err(error("observer discovery entry limit"))}
            if !item.file_type()?.is_dir(){continue}
            let rel=relative.join(item.file_name());
            if ignored(&rel,excludes){continue}
            bytes=bytes.saturating_add(rel.as_os_str().as_bytes().len());
            if bytes>MAX_PATH_BYTES{return Err(error("observer discovery path limit"))}
            pending.push((rel,depth+1));
        }
    }
    Ok(found)
}
// Log metadata only, never file contents. Bound detail output under bulk deploy.
fn log_files<V:Eq>(app:&Path,epoch:u64,scope:&str,old:&BTreeMap<PathBuf,V>,new:&BTreeMap<PathBuf,V>,remaining:&mut usize){
    for (path,stamp) in old{
        let change=match new.get(path){Some(next) if next==stamp=>continue,Some(_)=>"modified",None=>"deleted"};
        if *remaining==0{return}
        eprintln!("TENSEKAI_OBSERVER_FILE {}",serde_json::json!({"app":app.to_string_lossy(),"generation":epoch,"scope":scope,"path":path.to_string_lossy(),"change":change}));
        *remaining-=1;
    }
    for path in new.keys().filter(|path|!old.contains_key(*path)){
        if *remaining==0{return}
        eprintln!("TENSEKAI_OBSERVER_FILE {}",serde_json::json!({"app":app.to_string_lossy(),"generation":epoch,"scope":scope,"path":path.to_string_lossy(),"change":"created"}));
        *remaining-=1;
    }
}
// Serializes generation publication against an explicit fence; filesystem
// operations are never performed under this lock.
struct RefreshFence {
    wanted:AtomicU64,
    publish:Mutex<()>,
    generation:Arc<AtomicU64>,
    cache:Arc<crate::http_cache::Cache>,
}
impl RefreshFence {
    fn version(&self)->u64{self.wanted.load(Ordering::Acquire)}
    fn fence(&self)->bool{
        self.generation.store(0,Ordering::Release);
        self.cache.clear()
    }
    #[allow(dead_code)] // Wired by the future authenticated admin channel.
    fn request(&self)->io::Result<u64>{
        let _lock=self.publish.lock().map_err(|_|error("deployment fence poisoned"))?;
        let next=self.version().checked_add(1).ok_or_else(||error("deployment refresh overflow"))?;
        self.wanted.store(next,Ordering::Release);
        if !self.fence(){return Err(error("deployment cache fence failed"))}
        Ok(next)
    }
    fn complete(&self,ticket:u64,epoch:u64)->bool{
        let Ok(_lock)=self.publish.lock()else{return false};
        if self.version()!=ticket||!self.fence(){return false}
        self.generation.store(epoch,Ordering::Release);
        true
    }
    fn failed(&self,ticket:u64,clear:bool)->bool{
        let Ok(_lock)=self.publish.lock()else{return false};
        if self.version()!=ticket{return false}
        self.generation.store(0,Ordering::Release);
        if clear{let _=self.cache.clear();}
        true
    }
}

pub struct Watcher{
    stop:Arc<AtomicBool>,
    thread:Option<JoinHandle<()>>,
    wakeup:File,
    #[allow(dead_code)]
    refresh:Arc<RefreshFence>,
}
impl Watcher{
    #[cfg(test)]
    pub fn start(root:PathBuf,scope_root:PathBuf,excludes:Vec<PathBuf>,generation:Arc<AtomicU64>,cache:Arc<crate::http_cache::Cache>,require_marker:bool)->io::Result<Self>{
        Self::start_protected(root,scope_root,excludes,Vec::new(),generation,cache,require_marker)
    }
    pub fn start_protected(root:PathBuf,scope_root:PathBuf,excludes:Vec<PathBuf>,protected:Vec<PathBuf>,generation:Arc<AtomicU64>,cache:Arc<crate::http_cache::Cache>,require_marker:bool)->io::Result<Self>{
        validate_excludes(&excludes)?;
        let app_relative=root.strip_prefix(&scope_root).map_err(|_|error("invalid tenant observer root"))?.to_owned();
        let scope=File::open(scope_root)?;
        let (mut current,mut fd,mut discovered)=scan_protected(&scope,&app_relative,&excludes,&protected,require_marker,||false)?;
        let wakeup=eventfd()?;
        let wake_reader=wakeup.try_clone()?;
        generation.store(1,Ordering::Release);
        let refresh=Arc::new(RefreshFence{wanted:AtomicU64::new(0),publish:Mutex::new(()),generation,cache});
        let fence=refresh.clone();
        let stop=Arc::new(AtomicBool::new(false));let signal=stop.clone();
        let thread=thread::Builder::new().name("tensekai-bootstrap-watch".into()).spawn(move||{
            let mut epoch=1u64;let mut valid=true;let mut handled=0u64;let mut retry=false;
            if !discovered.is_empty(){eprintln!("TENSEKAI_OBSERVER_NESTED_APPLICATIONS count={}",discovered.len());}
            loop{
                if signal.load(Ordering::Acquire){break}
                let ticket=fence.version();
                let forced=ticket!=handled;
                if !forced&&!retry{
                    if wait_for_event(&fd,&wake_reader,-1).is_err(){
                        let _=fence.failed(ticket,true);
                        eprintln!("TENSEKAI_PERSISTENT_WATCH_UNAVAILABLE");
                        break
                    }
                    if signal.load(Ordering::Acquire){break}
                    if fence.version()!=ticket{continue}
                    if !fd.drain(&excludes){continue}
                }
                // Debounce only after a filesystem event; idle wait above has
                // no timer. Error recovery retries are explicitly bounded.
                if !forced{
                    thread::sleep(Duration::from_millis(if retry{RECOVERY_MS}else{DEBOUNCE_MS} as u64));
                    let _=fd.drain(&excludes);
                }
                if signal.load(Ordering::Acquire){break}
                if fence.version()!=ticket{continue}
                let result=scan_protected(&scope,&app_relative,&excludes,&protected,require_marker,||signal.load(Ordering::Relaxed)||fence.version()!=ticket);
                if signal.load(Ordering::Acquire){break}
                if fence.version()!=ticket{continue}
                match result{
                    Ok((next,mut newfd,next_discovered))=>{
                        // A change during traversal invalidates this candidate.
                        // Reconcile again instead of publishing a mixed snapshot.
                        if newfd.drain(&excludes){fd=newfd;retry=true;continue}
                        retry=false;
                        if next_discovered!=discovered{
                            eprintln!("TENSEKAI_OBSERVER_NESTED_APPLICATIONS count={}",next_discovered.len());
                            discovered=next_discovered;
                        }
                        if forced||!valid||next!=current{
                            let Some(next_epoch)=epoch.checked_add(1)else{return};
                            if !fence.complete(ticket,next_epoch){valid=false;retry=true;continue}
                            epoch=next_epoch;
                            let reason=if forced{"manual"}else{"filesystem"};
                            let old_extra:BTreeMap<_,_>=current.extra.iter().filter_map(|(p,v)|v.map(|stamp|(p.clone(),stamp))).collect();
                            let new_extra:BTreeMap<_,_>=next.extra.iter().filter_map(|(p,v)|v.map(|stamp|(p.clone(),stamp))).collect();
                            let changes=changed_entries(&current.local,&next.local)+changed_entries(&old_extra,&new_extra);
                            eprintln!("TENSEKAI_PERSISTENT_GENERATION epoch={epoch} reason={reason} changed_entries={changes}");
                            let mut remaining=128usize;
                            eprintln!("TENSEKAI_OBSERVER_CHANGE {}",serde_json::json!({"app":app_relative.to_string_lossy(),"generation":epoch,"reason":reason,"changed_files":changes,"state":"reload_requested","omitted_file_details":changes.saturating_sub(remaining)}));
                            log_files(&app_relative,epoch,"local",&current.local,&next.local,&mut remaining);
                            log_files(&app_relative,epoch,"extra",&old_extra,&new_extra,&mut remaining);
                            current=next;valid=true;
                        }
                        fd=newfd;
                    }
                    Err(e) if e.kind()==io::ErrorKind::InvalidData && !forced && valid=>{
                        if !retry{eprintln!("TENSEKAI_OBSERVER_CONFIG_RETAINED");}
                        retry=true;
                    }
                    Err(e)=>{
                        if !retry{eprintln!("TENSEKAI_OBSERVER_WATCH_RECOVERY error={:?}",e.kind());}
                        // Keep the old watch set until a complete replacement
                        // is ready. Fail closed; never revert to idle polling.
                        if valid{let _=fence.failed(ticket,true);}
                        valid=false;retry=true;
                    }
                }
                handled=ticket;
            }
        })?;
        Ok(Self{stop,thread:Some(thread),refresh,wakeup})
    }

    pub(crate) fn refresh_ticket(&self)->u64{self.refresh.version()}
    pub(crate) fn observer_generation(&self)->u64{self.refresh.generation.load(Ordering::Acquire)}

    // In-process only. Passing a directory and authenticating the caller
    // belongs to the supervisor, not to this tenant-local object.
    #[allow(dead_code)]
    pub(crate) fn request_refresh(&self)->io::Result<u64>{
        let ticket=self.refresh.request()?;
        wake(&self.wakeup);
        Ok(ticket)
    }
}
impl Drop for Watcher{
    fn drop(&mut self){self.stop.store(true,Ordering::Release);if let Some(t)=self.thread.take(){wake(&self.wakeup);let _=t.join();}}
}
#[cfg(test)]
mod tests{
    use super::*;
    use std::time::Instant;
    #[test]
    fn explicit_fence_rejects_stale_completion() {
        let generation=Arc::new(AtomicU64::new(1));
        let cache=Arc::new(crate::http_cache::Cache::new(4096,4,512));
        let fence=RefreshFence{wanted:AtomicU64::new(0),publish:Mutex::new(()),generation:generation.clone(),cache};
        let first=fence.version();
        let second=fence.request().unwrap();
        assert_eq!(generation.load(Ordering::Acquire),0);
        assert!(!fence.complete(first,2));
        let third=fence.request().unwrap();
        assert!(!fence.complete(second,2));
        assert!(fence.complete(third,2));
        assert_eq!(generation.load(Ordering::Acquire),2);
    }
    #[test]
    fn real_watcher_refresh_reconciles_even_without_file_changes(){
        let root=std::env::temp_dir().join(format!("tensekai-watcher-test-{}",std::process::id()));
        fs::create_dir(&root).unwrap();
        struct Cleanup(PathBuf);
        impl Drop for Cleanup{fn drop(&mut self){let _=fs::remove_dir_all(&self.0);}}
        let _cleanup=Cleanup(root.clone());
        let generation=Arc::new(AtomicU64::new(0));
        let cache=Arc::new(crate::http_cache::Cache::new(4096,4,512));
        let key=crate::http_cache::Key::new("a.test","/index.php","/index.php",None).unwrap();
        let now=Instant::now();
        let old=cache.epoch().unwrap();
        assert!(cache.insert(key.clone(),old,Default::default(),Arc::from(&b"old release"[..]),Duration::from_secs(30),now));
        let watcher=Watcher::start(root.clone(),root,vec![],generation.clone(),cache.clone(),false).unwrap();
        assert_eq!(generation.load(Ordering::Acquire),1);
        assert_eq!(watcher.request_refresh().unwrap(),1);
        assert!(cache.get(&key,old,now).is_none());
        assert!(!cache.insert(key,old,Default::default(),Arc::from(&b"late fill"[..]),Duration::from_secs(30),now));
        let start=Instant::now();
        while generation.load(Ordering::Acquire)!=2{
            assert!(start.elapsed()<Duration::from_secs(5),"refresh never reconciled");
            thread::sleep(Duration::from_millis(10));
        }
    }
    #[test]
    fn nested_mode_and_external_files_are_scoped() {
        let root = std::env::temp_dir().join(format!("tensekai-observer-scope-{}", std::process::id()));
        fs::create_dir(&root).unwrap();
        struct Cleanup(PathBuf);
        impl Drop for Cleanup {
            fn drop(&mut self) { let _ = fs::remove_dir_all(&self.0); }
        }
        let _cleanup = Cleanup(root.clone());
        for path in ["a/v2", "a/v3", "b", "www/api", "www/api2"] {
            fs::create_dir_all(root.join(path)).unwrap();
        }
        let put = |path: &str, value: &str| fs::write(root.join(path), value).unwrap();
        put("a/Madosho", "isekai=true\n[observer]\nextra_files=[\"www/api/index.php\"]");
        put("a/v2/Madosho", "isekai=false");
        put("a/v3/Madosho", "rewrite = \"local\"");
        put("b/Madosho", "isekai=true\n[observer]\nextra_files=[\"www/api2/index.php\"]");
        put("www/api/index.php", "old A");
        put("www/api2/index.php", "old B");
        let scope = File::open(&root).unwrap();
        let scan_app = |name: &str| scan(&scope, Path::new(name), &[], false, ||false).unwrap().0;
        let first = scan_app("a");
        let b = scan_app("b");
        put("a/v2/source.php", "changed Classic child");
        put("a/v2/Madosho", "isekai=true");
        put("www/react.html", "frontend changed");
        assert!(scan_app("a")==first && scan_app("b")==b);
        put("www/api/new-index.php", "new A");
        fs::rename(root.join("www/api/new-index.php"), root.join("www/api/index.php")).unwrap();
        assert!(scan_app("a")!=first && scan_app("b")==b);
        let after_replace = scan_app("a");
        fs::remove_file(root.join("www/api/index.php")).unwrap();
        assert!(scan_app("a")!=after_replace && scan_app("b")==b);
        put("www/api/index.php", "new A");
        let before_rewrite = scan_app("a");
        put("a/v3/source.php", "inside A");
        assert!(scan_app("a")!=before_rewrite);
        let generation=Arc::new(AtomicU64::new(0));
        let cache=Arc::new(crate::http_cache::Cache::new(4096,4,512));
        let _watcher=Watcher::start(root.join("a"),root.clone(),vec![],generation.clone(),cache,false).unwrap();
        put("a/v2/private.php", "nested");
        put("www/react.html", "another unrelated frontend update");
        thread::sleep(Duration::from_millis(1200));
        assert_eq!(generation.load(Ordering::Acquire),1);
        put("www/api/next.php","replacement through watcher");
        fs::rename(root.join("www/api/next.php"),root.join("www/api/index.php")).unwrap();
        let deadline=Instant::now()+Duration::from_secs(6);
        while generation.load(Ordering::Acquire)==1 {
            assert!(Instant::now()<deadline,"watcher missed explicit extra file");
            thread::sleep(Duration::from_millis(20));
        }
        assert_eq!(generation.load(Ordering::Acquire),2);
    }
    #[test]
    fn discovery_crosses_classic_boundaries_without_parent_file_ownership(){
        let root=std::env::temp_dir().join(format!("tensekai-nested-discovery-{}",std::process::id()));
        fs::create_dir(&root).unwrap();
        struct Cleanup(PathBuf);
        impl Drop for Cleanup{fn drop(&mut self){let _=fs::remove_dir_all(&self.0);}}
        let _cleanup=Cleanup(root.clone());
        for dir in ["app/classic/deep/api","app/rewrite/child","app/nested/inner","app/plain"]{
            fs::create_dir_all(root.join(dir)).unwrap();
        }
        let put=|path:&str,text:&str|fs::write(root.join(path),text).unwrap();
        put("app/Madosho","isekai=true");
        put("app/classic/Madosho","isekai=false");
        put("app/classic/deep/api/Madosho","isekai=true");
        put("app/rewrite/Madosho","rewrite = \"local\"");
        put("app/nested/Madosho","isekai=true");
        put("app/nested/inner/Madosho","isekai=true");
        std::os::unix::fs::symlink(root.join("app/nested"),root.join("app/alias")).unwrap();
        let scope=File::open(&root).unwrap();
        let names=discover_apps(&scope,Path::new("app"),&[],||false).unwrap();
        assert_eq!(names,["classic/deep/api","nested","nested/inner"].into_iter().map(PathBuf::from).collect::<std::collections::BTreeSet<_>>());
        let snapshot=||scan(&scope,Path::new("app"),&[],false,||false).unwrap().0;
        let before=snapshot();
        put("app/classic/deep/api/index.php","new child");
        put("app/nested/inner/index.php","new second child");
        assert!(before==snapshot(),"independent child writes must not change parent generation");
        put("app/rewrite/child/code.php","parent code");
        assert!(before!=snapshot(),"rewrite-only declaration remains part of parent");
    }
    #[test]
    fn exact_extra_watch_ignores_siblings_and_wakes_for_atomic_replacement(){
        let root=std::env::temp_dir().join(format!("tensekai-extra-events-{}",std::process::id()));
        fs::create_dir(&root).unwrap();
        struct Cleanup(PathBuf);
        impl Drop for Cleanup{fn drop(&mut self){let _=fs::remove_dir_all(&self.0);}}
        let _cleanup=Cleanup(root.clone());
        fs::create_dir(root.join("www")).unwrap();
        let scope=File::open(&root).unwrap();
        let mut watches=Watches::new().unwrap();
        watches.path(&scope,Path::new("www/index.php"),true).unwrap();
        fs::write(root.join("www/other.php"),"other").unwrap();
        assert!(!watches.drain(&[]));
        fs::rename(root.join("www/other.php"),root.join("www/index.php")).unwrap();
        assert!(watches.drain(&[]));
        let signal=eventfd().unwrap();
        wake(&signal);
        wait_for_event(&watches,&signal,-1).unwrap();
    }
    #[test]
    fn madosho_not_public(){
        assert!(crate::routing::normalize("/nested/Madosho").is_none());
        assert!(crate::routing::normalize("/%4Dadosho").is_none());
    }
    #[test]
    fn exclusions_are_relative_and_cannot_hide_marker_or_index(){
        for p in ["../escape","/tmp","public",".tensekai-generation","public/index.php"]{
            assert!(validate_excludes(&[p.into()]).is_err(),"{p}");
        }
        assert!(validate_excludes(&default_excludes()).is_ok());
    }
    #[test]
    fn runtime_writes_and_routing_rules_do_not_advance_standalone_generation(){
        let scope=std::env::temp_dir().join(format!("tensekai-observer-exclusions-{}",std::process::id()));
        fs::create_dir(&scope).unwrap();
        struct Cleanup(PathBuf);
        impl Drop for Cleanup{fn drop(&mut self){let _=fs::remove_dir_all(&self.0);}}
        let _cleanup=Cleanup(scope.clone());
        let app=scope.join("site");
        fs::create_dir_all(app.join("storage/uploads")).unwrap();
        fs::create_dir_all(app.join("public")).unwrap();
        fs::create_dir_all(scope.join("www")).unwrap();
        fs::write(app.join("public/index.php"),"<?php echo 1;").unwrap();
        fs::write(scope.join("www/extra.php"),"<?php echo 2;").unwrap();
        fs::write(app.join("Madosho.rules"),"# original").unwrap();
        let config=format!("isekai=true\n[observer]\nextra_files=[{}]\nexclude=['storage/uploads',{}]\n",
            serde_json::to_string(scope.join("www/extra.php").to_str().unwrap()).unwrap(),
            serde_json::to_string(app.join("debug.txt").to_str().unwrap()).unwrap());
        fs::write(app.join("Madosho"),&config).unwrap();
        let generation=Arc::new(AtomicU64::new(0));
        let cache=Arc::new(crate::http_cache::Cache::new(4096,4,512));
        let watcher=Watcher::start_protected(app.clone(),scope.clone(),vec![],vec![PathBuf::from("public/index.php")],generation.clone(),cache,false).unwrap();
        fs::write(app.join("storage/uploads/new.txt"),"upload").unwrap();
        fs::write(app.join("debug.txt"),"debug").unwrap();
        fs::write(app.join("Madosho.rules"),"# rules change").unwrap();
        thread::sleep(Duration::from_millis(650));
        assert_eq!(generation.load(Ordering::Acquire),1);
        fs::write(scope.join("www/extra.php"),"<?php echo 3;").unwrap();
        let start=std::time::Instant::now();
        while generation.load(Ordering::Acquire)==1{
            assert!(start.elapsed()<Duration::from_secs(5));
            thread::sleep(Duration::from_millis(10));
        }
        assert_eq!(generation.load(Ordering::Acquire),2);
        drop(watcher);
        fs::write(app.join("Madosho"),"isekai=true\n[observer]\nexclude=['public/index.php']").unwrap();
        assert!(scan_protected(&File::open(&scope).unwrap(),Path::new("site"),&[],&[PathBuf::from("public/index.php")],false,||false).is_err());
        fs::write(app.join("Madosho"),"isekai=true\n[observer]\nextra_files=['/outside-satellite/file.php']").unwrap();
        assert!(scan(&File::open(&scope).unwrap(),Path::new("site"),&[],false,||false).is_err());
    }

}
