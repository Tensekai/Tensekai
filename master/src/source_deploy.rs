//! Bounded inotify-triggered source staging for a single managed native app.
//! The master never follows tenant symlinks or opens tenant special files.
//! Only a new root-owned release is passed to the generational supervisor.
use std::{collections::{BTreeMap,BTreeSet},ffi::{CString,OsString,OsStr},fs::{self,File,OpenOptions},io::{self,Read,Write},os::{fd::{AsRawFd,FromRawFd},unix::{ffi::OsStrExt,fs::{MetadataExt,OpenOptionsExt}}},path::{Path,PathBuf},time::{Duration,Instant,SystemTime,UNIX_EPOCH}};
use sha2::{Digest,Sha256};
const MAX_ENTRIES:usize=100_000;
const MAX_BYTES:u64=1024*1024*1024;
const MAX_FILE:u64=128*1024*1024;
fn err(s:&str)->io::Error{io::Error::other(s)}
fn raw_file(fd:i32)->io::Result<File>{if fd<0{Err(io::Error::last_os_error())}else{Ok(unsafe{File::from_raw_fd(fd)})}}
fn pin(dir:&File,name:&OsStr)->io::Result<File>{
    let n=CString::new(name.as_bytes())?;
    raw_file(unsafe{libc::openat(dir.as_raw_fd(),n.as_ptr(),libc::O_PATH|libc::O_NOFOLLOW|libc::O_CLOEXEC)})
}
fn fd_path(f:&File)->PathBuf{PathBuf::from(format!("/proc/self/fd/{}",f.as_raw_fd()))}
fn seal(f:&File,gid:u32,mode:u32)->io::Result<()>{
    if unsafe{libc::fchown(f.as_raw_fd(),0,gid)}<0||unsafe{libc::fchmod(f.as_raw_fd(),mode)}<0{return Err(io::Error::last_os_error())}
    Ok(())
}
type Stamp=(u64,u64,u32,u64,i64,i64,i64,i64);
fn stamp(m:&fs::Metadata)->Stamp{(m.dev(),m.ino(),m.mode(),m.len(),m.mtime(),m.mtime_nsec(),m.ctime(),m.ctime_nsec())}
fn allowed(m:&fs::Metadata,owner:u32,dev:u64,gid:u32)->bool{
    let readable=if m.is_dir(){0o5}else{0o4};
    let root_safe=owner!=0||(m.mode()&0o022==0&&((m.mode()&readable)==readable||(m.gid()==gid&&(m.mode()>>(3)&readable)==readable)));
    root_safe&&m.uid()==owner&&m.dev()==dev&&m.mode()&0o6002==0&&(m.is_dir()||(m.is_file()&&m.nlink()==1))
}
#[derive(Clone,PartialEq,Eq)]
enum Filter { All, Name(OsString), Discovery }
struct Watches{fd:File,dirs:BTreeMap<i32,Vec<Filter>>}
impl Watches{
    fn new()->io::Result<Self>{Ok(Self{fd:raw_file(unsafe{libc::inotify_init1(libc::IN_CLOEXEC|libc::IN_NONBLOCK)})?,dirs:BTreeMap::new()})}
    fn add(&mut self,dir:&File,_relative:PathBuf,name:Option<OsString>)->io::Result<()>{
        self.filter(dir,name.map_or(Filter::All,Filter::Name))
    }
    fn filter(&mut self,dir:&File,filter:Filter)->io::Result<()>{
        let p=CString::new(fd_path(dir).as_os_str().as_bytes())?;
        let wd=unsafe{libc::inotify_add_watch(self.fd.as_raw_fd(),p.as_ptr(),libc::IN_ONLYDIR|libc::IN_CLOSE_WRITE|libc::IN_CREATE|libc::IN_DELETE|libc::IN_MOVED_FROM|libc::IN_MOVED_TO|libc::IN_ATTRIB|libc::IN_DELETE_SELF|libc::IN_MOVE_SELF)};
        if wd<0{return Err(io::Error::last_os_error())}
        let filters=self.dirs.entry(wd).or_default();if !filters.contains(&filter){filters.push(filter);}Ok(())
    }
    fn dirty(&mut self)->bool{
        let mut dirty=false;let mut buf=[0u8;16384];let h=std::mem::size_of::<libc::inotify_event>();
        for _ in 0..16{
            match self.fd.read(&mut buf){
                Ok(0)=>return true,
                Ok(n)=>{
                    let mut pos=0;
                    while pos+h<=n{
                        let ev=unsafe{std::ptr::read_unaligned(buf.as_ptr().add(pos).cast::<libc::inotify_event>())};
                        let end=pos+h+ev.len as usize;
                        if end>n{return true}
                        let name=OsStr::from_bytes(buf[pos+h..end].split(|b|*b==0).next().unwrap_or_default());
                        pos=end;
                        if ev.mask&(libc::IN_Q_OVERFLOW|libc::IN_IGNORED|libc::IN_UNMOUNT|libc::IN_MOVE_SELF|libc::IN_DELETE_SELF)!=0{dirty=true;continue}
                        dirty|=self.dirs.get(&ev.wd).is_none_or(|filters|filters.iter().any(|filter|match filter{Filter::All=>true,Filter::Name(v)=>v.as_os_str()==name,Filter::Discovery=>name==OsStr::new("Madosho")||ev.mask&libc::IN_ISDIR!=0}));
                    }
                    if pos!=n{return true}
                }
                Err(e) if e.kind()==io::ErrorKind::WouldBlock=>return dirty,
                Err(e) if e.kind()==io::ErrorKind::Interrupted=>continue,
                Err(_)=>return true,
            }
        }
        true
    }
}
struct Budget{entries:usize,dirs:usize,paths:usize,bytes:u64,files:BTreeMap<PathBuf,Stamp>,nested:BTreeSet<PathBuf>}
fn copy_file(src:&File,name:&OsStr,input:&File,md:&fs::Metadata,target:&Path,rel:&Path,gid:u32,b:&mut Budget)->io::Result<()>{
            b.bytes=b.bytes.checked_add(md.len()).ok_or_else(||err("source size overflow"))?;
            if md.len()>MAX_FILE||b.bytes>MAX_BYTES{return Err(err("source byte limit"))}
            let mut from=File::open(fd_path(input))?.take(md.len()+1);
            let mut to=OpenOptions::new().write(true).create_new(true).mode(0o600).open(target)?;
            if io::copy(&mut from,&mut to)?!=md.len()||stamp(&input.metadata()?)!=stamp(&md)||
                stamp(&pin(src,name)?.metadata()?)!=stamp(&md){
                return Err(io::ErrorKind::Interrupted.into())
            }
            seal(&to,gid,0o640|if md.mode()&0o111!=0{0o110}else{0})?;
            to.sync_all()?;
            b.files.insert(rel.to_owned(),stamp(&md));
    Ok(())
}
fn stage_dir(root:&Path,relative:&Path,gid:u32)->io::Result<PathBuf>{
    let mut path=root.to_owned();
    for part in relative.components(){
        if !matches!(part,std::path::Component::Normal(_)){return Err(err("invalid stage directory"))}
        path.push(part.as_os_str());
        match fs::create_dir(&path){
            Ok(())=>{seal(&File::open(&path)?,gid,0o750)?;File::open(path.parent().ok_or_else(||err("missing stage parent"))?)?.sync_all()?;},
            Err(e) if e.kind()==io::ErrorKind::AlreadyExists=>crate::observer::check_dir(&path)?,
            Err(e)=>return Err(e),
        }
    }
    Ok(path)
}
// Only read a Madosho pinned to a permitted file belonging to the source owner
// or to the administrator and already readable by the site group.
fn declaration(dir:&File,uid:u32,gid:u32,dev:u64)->io::Result<Option<bool>>{
    let file=match pin(dir,OsStr::new("Madosho")){
        Ok(f)=>f,
        Err(e) if e.kind()==io::ErrorKind::NotFound=>return Ok(None),
        Err(e)=>return Err(e),
    };
    let md=file.metadata()?;
    if !md.is_file()||!(md.uid()==uid||md.uid()==0)||!allowed(&md,md.uid(),dev,gid)||md.len()>64*1024{return Err(err("invalid extra ancestor Madosho"))}
    let mut text=String::new();File::open(fd_path(&file))?.take(64*1024+1).read_to_string(&mut text)?;
    if stamp(&pin(dir,OsStr::new("Madosho"))?.metadata()?)!=stamp(&md)||text.len()>64*1024{return Err(io::ErrorKind::Interrupted.into())}
    Ok(crate::observer_scope::parse(&text)?.isekai)
}
fn copy_extra(scope:&File,app:&Path,extra:&Path,target:&Path,uid:u32,gid:u32,w:&mut Watches,b:&mut Budget)->io::Result<()>{
    if app.as_os_str().is_empty()||extra.starts_with(app){return Err(err("extra file must be outside the application"))}
    let dev=scope.metadata()?.dev();
    let mut directory=scope.try_clone()?;let mut relative=PathBuf::new();
    let mut parts=extra.components().peekable();
    while let Some(part)=parts.next(){
        let name=part.as_os_str();
        w.add(&directory,relative.clone(),Some(name.to_owned()))?;
        let file=match pin(&directory,name){
            Ok(f)=>f,
            Err(e) if e.kind()==io::ErrorKind::NotFound=>return Ok(()),
            Err(e)=>return Err(e),
        };
        let md=file.metadata()?;
        if !(md.uid()==uid||md.uid()==0)||!allowed(&md,md.uid(),dev,gid){return Err(err("unsafe extra file or ancestor"))}
        if parts.peek().is_none(){
            if !md.is_file(){return Err(err("extra observer target must be regular file"))}
            b.entries+=1;if b.entries>MAX_ENTRIES{return Err(err("source entry limit"))}
            let out=stage_dir(target,&relative,gid)?.join(name);
            copy_file(&directory,name,&file,&md,&out,extra,gid,b)?;
            File::open(out.parent().ok_or_else(||err("missing extra destination parent"))?)?.sync_all()?;
            return Ok(())
        }
        if !md.is_dir(){return Err(err("extra ancestor must be a directory"))}
        relative.push(name);
        w.add(&file,relative.clone(),Some("Madosho".into()))?;
        if declaration(&file,uid,gid,dev)?.is_some(){
            return Err(err("extra file crosses independent application boundary"))
        }
        directory=file;
    }
    Err(err("empty extra path"))
}
// An explicit nested Madosho is an ownership boundary; only declarations
// and directory topology are watched below it. No ordinary child file is
// copied, hashed, or admitted into its parent's generation.
fn discover(dir:&File,relative:&Path,depth:usize,uid:u32,dev:u64,gid:u32,w:&mut Watches,b:&mut Budget)->io::Result<()>{
    b.dirs+=1;
    if depth>64||b.dirs>8192{return Err(err("nested discovery directory limit"))}
    let md=dir.metadata()?;
    if !md.is_dir()||!(md.uid()==uid||md.uid()==0)||!allowed(&md,md.uid(),dev,gid){return Err(err("invalid nested discovery directory"))}
    w.filter(dir,Filter::Discovery)?;
    if declaration(dir,uid,gid,dev)?==Some(true){b.nested.insert(relative.to_owned());}
    for entry in fs::read_dir(fd_path(dir))?{
        let entry=entry?;
        b.entries+=1;if b.entries>MAX_ENTRIES{return Err(err("nested discovery entry limit"))}
        let name=entry.file_name();
        if name.as_os_str()==OsStr::new(".git")||!entry.file_type()?.is_dir(){continue}
        let child=pin(dir,&name)?;
        let rel=relative.join(&name);
        b.paths=b.paths.saturating_add(rel.as_os_str().as_bytes().len());
        if b.paths>32*1024*1024{return Err(err("nested path budget exceeded"))}
        discover(&child,&rel,depth+1,uid,dev,gid,w,b)?;
    }
    if stamp(&dir.metadata()?)!=stamp(&md){return Err(io::ErrorKind::Interrupted.into())}
    Ok(())
}
fn copy_tree(src:&File,dst:&Path,relative:&Path,depth:usize,owner:u32,dev:u64,gid:u32,w:&mut Watches,b:&mut Budget)->io::Result<()>{
    b.dirs+=1;
    if depth>64||b.dirs>8192{return Err(err("source directory limit"))}
    let before=src.metadata()?;
    if !before.is_dir()||!allowed(&before,owner,dev,gid){return Err(err("invalid source directory"))}
    w.add(src,relative.to_owned(),None)?;
    for entry in fs::read_dir(fd_path(src))?{
        let name=entry?.file_name();
        b.entries+=1;
        if b.entries>MAX_ENTRIES{return Err(err("source entry limit"))}
        // The snapshot contains deployable files, not repository internals.
        if name.as_os_str()==OsStr::new(".git"){continue}
        let input=pin(src,&name)?;
        let md=input.metadata()?;
        if !allowed(&md,owner,dev,gid){return Err(err("source ownership, links or filesystem boundary rejected"))}
        let target=dst.join(&name);let rel=relative.join(&name);
        b.paths=b.paths.saturating_add(rel.as_os_str().as_bytes().len());
        if b.paths>32*1024*1024{return Err(err("source path budget exceeded"))}
        if md.is_dir(){
            // Install declaration watch before classification, including
            // Classic boundaries. An ordinary file in a pruned subtree
            // cannot trigger the parent's generation.
            w.filter(&input,Filter::Discovery)?;
            if declaration(&input,owner,gid,dev)?.is_some(){
                discover(&input,&rel,depth+1,owner,dev,gid,w,b)?;
                continue
            }
            fs::create_dir(&target)?;
            seal(&File::open(&target)?,gid,0o750)?;
            copy_tree(&input,&target,&rel,depth+1,owner,dev,gid,w,b)?;
        }else{
            copy_file(src,&name,&input,&md,&target,&rel,gid,b)?;
        }
    }
    if stamp(&src.metadata()?)!=stamp(&before){return Err(io::ErrorKind::Interrupted.into())}
    File::open(dst)?.sync_all()?;
    Ok(())
}
pub struct Candidate{pub config:PathBuf,root:PathBuf,files:BTreeMap<PathBuf,Stamp>,keep:bool,created_config:bool}
impl Drop for Candidate{
    fn drop(&mut self){if !self.keep{if self.created_config{let _=fs::remove_file(&self.config);}let _=fs::remove_dir_all(&self.root);}}
}
impl Candidate{pub fn retain(&mut self){self.keep=true;}}
pub struct Source{
    path:PathBuf,parent:Option<File>,name:OsString,scope:Option<File>,app_relative:PathBuf,uid:u32,gid:u32,dir:PathBuf,prefix:String,
    watches:Watches,pending:Option<Instant>,accepted:BTreeMap<PathBuf,Stamp>,nested:BTreeSet<PathBuf>,last:Option<PathBuf>,previous:Option<PathBuf>
}
impl Source{
    pub fn new(path:PathBuf,scope_path:Option<&Path>,marker:&Path,uid:u32,gid:u32)->io::Result<Self>{
        if !path.is_absolute()||fs::canonicalize(&path)?!=path{return Err(err("source root must be canonical absolute directory"))}
        let parent_path=path.parent().ok_or_else(||err("missing source parent"))?;
        let dir=marker.parent().ok_or_else(||err("missing marker parent"))?.to_owned();
        if path.starts_with(&dir)||dir.starts_with(&path){return Err(err("source root and protected release store must be separate"))}
        let (scope,app_relative)=if let Some(scope)=scope_path{
            if !scope.is_absolute()||fs::canonicalize(scope)?!=scope||scope==path.as_path()||scope.starts_with(&dir)||dir.starts_with(scope){return Err(err("invalid source observer root"))}
            crate::observer::check_dir(scope)?;
            let relative=path.strip_prefix(scope).map_err(|_|err("source must be inside observer root"))?.to_owned();
            (Some(File::open(scope)?),relative)
        }else{(None,PathBuf::new())};
        let parent=if scope.is_none(){crate::observer::check_dir(parent_path)?;Some(File::open(parent_path)?)}else{None};
        let name=path.file_name().ok_or_else(||err("missing source name"))?.to_owned();
        let hash=format!("{:x}",Sha256::digest(marker.as_os_str().as_bytes()));
        let prefix=format!("tensekai-auto-{uid}-{}-",&hash[..16]);
        let watches=Watches::new()?;
        Ok(Self{path,parent,name,scope,app_relative,uid,gid,dir,prefix,watches,pending:Some(Instant::now()),accepted:BTreeMap::new(),nested:BTreeSet::new(),last:None,previous:None})
    }
    // Called by the existing supervisor monitor. No periodic source metadata
    // scans: only a nonblocking inotify read and a debounce after an event.
    pub fn retry(&mut self){self.pending=Some(Instant::now());}
    pub fn ready(&mut self)->bool{
        if self.watches.dirty(){self.pending=Some(Instant::now());}
        if self.pending.is_some_and(|t|t.elapsed()>=Duration::from_millis(300)){self.pending=None;true}else{false}
    }
    // Reopen the configured source from the administrator-owned scope
    // every time, watching ancestor names. Never trust a mutable parent
    // pathname or an orphaned descriptor after a directory replacement.
    fn open_source(&self,w:&mut Watches)->io::Result<File>{
        if let Some(scope)=&self.scope{
            let mut parent=scope.try_clone()?;let dev=parent.metadata()?.dev();
            let mut relative=PathBuf::new();
            for part in self.app_relative.components(){
                let name=part.as_os_str();
                w.add(&parent,relative.clone(),Some(name.to_owned()))?;
                let next=pin(&parent,name)?;let md=next.metadata()?;
                if !md.is_dir()||!(md.uid()==self.uid||md.uid()==0)||!allowed(&md,md.uid(),dev,self.gid){return Err(err("invalid configured source ancestor"))}
                relative.push(name);parent=next;
            }
            Ok(parent)
        }else{
            let parent=self.parent.as_ref().ok_or_else(||err("missing protected source parent"))?;
            w.add(parent,PathBuf::new(),Some(self.name.clone()))?;
            pin(parent,&self.name)
        }
    }
    pub fn prepare(&mut self,current:&Path)->io::Result<Option<Candidate>>{
        let t=SystemTime::now().duration_since(UNIX_EPOCH).map_err(io::Error::other)?.as_nanos();
        let stem=format!("{}{t:039}-{}",self.prefix,std::process::id());
        let root=self.dir.join(&stem);let config=self.dir.join(format!("{stem}.toml"));
        fs::create_dir(&root)?;
        let mut candidate=Candidate{config,root,files:BTreeMap::new(),keep:false,created_config:false};
        let mut fresh=Watches::new()?;
        let mut declarations=BTreeSet::new();
        let result=(||{
            seal(&File::open(&candidate.root)?,self.gid,0o750)?;
            let source=self.open_source(&mut fresh)?;
            let md=source.metadata()?;
            if !md.is_dir()||!(md.uid()==self.uid||md.uid()==0){return Err(err("source root owner rejected"))}
            let mut budget=Budget{entries:0,dirs:0,paths:0,bytes:0,files:BTreeMap::new(),nested:BTreeSet::new()};
            let app_target=stage_dir(&candidate.root,&self.app_relative,self.gid)?;
            copy_tree(&source,&app_target,&self.app_relative,0,md.uid(),md.dev(),self.gid,&mut fresh,&mut budget)?;
            let config=crate::observer_scope::settings(&File::open(&app_target)?)?;
            if config.isekai!=Some(true){return Err(err("source Madosho must declare isekai=true"))}
            // Standalone scope options are separately qualified. Managed staging
            // must normalize and validate these options before copying files.
            if !config.exclude.is_empty()||config.extra.iter().any(|p|p.is_absolute()){return Err(err("managed observer path options are not qualified"))}
            if !config.extra.is_empty(){
                let scope=self.scope.as_ref().ok_or_else(||err("extra files require source_observer_root"))?;
                for extra in &config.extra{copy_extra(scope,&self.app_relative,extra,&candidate.root,self.uid,self.gid,&mut fresh,&mut budget)?;}
            }
            if stamp(&self.open_source(&mut fresh)?.metadata()?)!=stamp(&md){return Err(io::ErrorKind::Interrupted.into())}
            candidate.files=budget.files;declarations=budget.nested;
            let mut worker:toml::Value=toml::from_str(&fs::read_to_string(current)?).map_err(io::Error::other)?;
            let app=worker.get_mut("application").and_then(toml::Value::as_table_mut).ok_or_else(||err("missing application"))?;
            app.insert("root".into(),toml::Value::String(app_target.to_str().ok_or_else(||err("non-UTF8 release root"))?.to_owned()));
            if self.scope.is_some(){app.insert("observer_root".into(),toml::Value::String(candidate.root.to_str().ok_or_else(||err("non-UTF8 release scope"))?.to_owned()));}else{app.remove("observer_root");}
            let bytes=toml::to_string(&worker).map_err(io::Error::other)?;
            let mut f=OpenOptions::new().write(true).create_new(true).mode(0o600).open(&candidate.config)?;
            candidate.created_config=true;
            f.write_all(bytes.as_bytes())?;seal(&f,self.gid,0o640)?;f.sync_all()?;
            crate::immutable_release::validate(&candidate.config,&worker)?;
            File::open(&self.dir)?.sync_all()?;
            Ok(())
        })();
        let dirty=fresh.dirty()||self.watches.dirty();
        self.watches=fresh;
        if dirty||result.as_ref().err().is_some_and(|e|e.kind()==io::ErrorKind::Interrupted){
            self.pending=Some(Instant::now());return Err(io::ErrorKind::Interrupted.into())
        }
        result?;
        if declarations!=self.nested{
            for path in declarations.difference(&self.nested){eprintln!("TENSEKAI_SOURCE_NESTED_DISCOVERED {}",serde_json::json!({"source":self.path.to_string_lossy(),"path":path.to_string_lossy()}));}
            for path in self.nested.difference(&declarations){eprintln!("TENSEKAI_SOURCE_NESTED_REMOVED {}",serde_json::json!({"source":self.path.to_string_lossy(),"path":path.to_string_lossy()}));}
            self.nested=declarations;
        }
        if self.last.as_deref()==Some(current)&&self.accepted==candidate.files{return Ok(None)}
        Ok(Some(candidate))
    }
    pub fn activated(&mut self,mut candidate:Candidate){
        let changed=self.accepted.iter().filter(|(p,s)|candidate.files.get(*p)!=Some(*s)).count()
            +candidate.files.keys().filter(|p|!self.accepted.contains_key(*p)).count();
        // A retiring worker shares this log sink and may write during activation.
        // Serialize the whole record before writing it, including the newline.
        let line=format!("TENSEKAI_SOURCE_DEPLOY_ACTIVATED {}\n",serde_json::json!({"source":self.path.to_string_lossy(),"revision":candidate.config.file_name().unwrap_or_default().to_string_lossy(),"changed_files":changed}));
        let _=io::stderr().lock().write_all(line.as_bytes());
        let mut count=0usize;
        for (p,s) in &self.accepted{
            if candidate.files.get(p)==Some(s){continue}
            if count<128{eprintln!("TENSEKAI_SOURCE_DEPLOY_FILE {}",serde_json::json!({"path":p.to_string_lossy(),"change":if candidate.files.contains_key(p){"modified"}else{"deleted"}}));}
            count+=1;
        }
        for p in candidate.files.keys().filter(|p|!self.accepted.contains_key(*p)){
            if count<128{eprintln!("TENSEKAI_SOURCE_DEPLOY_FILE {}",serde_json::json!({"path":p.to_string_lossy(),"change":"created"}));}
            count+=1;
        }
        if count>128{eprintln!("TENSEKAI_SOURCE_DEPLOY_DETAILS_OMITTED count={}",count-128);}
        self.accepted=std::mem::take(&mut candidate.files);
        self.previous=self.last.replace(candidate.config.clone());
        candidate.keep=true;
    }
    // Only names reserved by this marker are eligible, and never the current,
    // desired or immediately previous release. Called only after retirement.
    pub fn prune(&self,current:&Path,desired:Option<&Path>)->io::Result<()>{
        let mut names=Vec::new();
        for e in fs::read_dir(&self.dir)?{
            let e=e?;let name=e.file_name();
            if name.to_str().is_some_and(|s|s.starts_with(&self.prefix)&&s.ends_with(".toml")){
                names.push(e.path());
            }
        }
        names.sort();
        // Keep the newest two even across supervisor restarts.
        let keep_from=names.len().saturating_sub(2);
        for p in &names[..keep_from]{
            if p==current||desired==Some(p.as_path())||self.previous.as_ref()==Some(p){continue}
            let root=p.with_extension("");
            let cfg=fs::symlink_metadata(p)?;
            if !cfg.is_file()||cfg.uid()!=0||cfg.mode()&0o022!=0||cfg.len()>1024*1024{continue}
            let bytes=fs::read_to_string(p)?;
            let value:toml::Value=toml::from_str(&bytes).map_err(io::Error::other)?;
            let Some(app)=value.get("application")else{continue};
            let Some(app_root)=app.get("root").and_then(toml::Value::as_str).map(Path::new)else{continue};
            if app_root!=root.as_path()&&(app.get("observer_root").and_then(toml::Value::as_str)!=root.to_str()||!app_root.starts_with(&root)){continue}
            crate::observer::check_dir(&root)?;
            fs::remove_file(p)?;fs::remove_dir_all(root)?;
        }
        Ok(())
    }
}
