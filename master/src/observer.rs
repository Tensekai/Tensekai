//! Observe an administrator-published, immutable worker config revision.
//! No recursive scanning, and no file checks in HTTP request handling.
use serde::Deserialize;
use std::{ffi::CString,fs::{self,File,OpenOptions},io::{self,Read,Write},os::{fd::{FromRawFd,AsRawFd},unix::{ffi::OsStrExt,fs::{MetadataExt,OpenOptionsExt}}},path::{Path,PathBuf},time::{Duration,Instant}};
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct DeployConfig{
    pub marker:PathBuf,
    pub generation_memory_mib:u64,
    pub generation_pids_max:u64,
    #[serde(default)]
    pub require_k128:bool,
    // Transitional qualification for the original, linked native owner.
    #[serde(default)]
    pub probe_owner_qualification:bool,
    #[serde(default)]
    pub source_root:Option<PathBuf>,
    #[serde(default)]
    pub source_observer_root:Option<PathBuf>,
    #[serde(default)]
    pub source_owner_uid:Option<u32>,
}
fn invalid(s:&str)->io::Error{io::Error::new(io::ErrorKind::InvalidInput,s)}
pub fn check_dir(dir:&Path)->io::Result<()>{
    for p in dir.ancestors(){
        let m=fs::symlink_metadata(p)?;
        if !m.is_dir()||m.uid()!=0||m.mode()&0o022!=0{return Err(invalid("deploy directory must be protected and root owned"))}
    }
    Ok(())
}
pub(crate) fn revision(marker:&Path)->io::Result<PathBuf>{
    let mut f=OpenOptions::new().read(true).custom_flags(libc::O_NOFOLLOW|libc::O_NONBLOCK).open(marker)?;
    let m=f.metadata()?;
    if !m.is_file()||m.uid()!=0||m.mode()&0o077!=0||m.len()>256{return Err(invalid("invalid private deploy marker"))}
    let mut s=String::new();
    (&mut f).take(257).read_to_string(&mut s)?;
    let name=s.trim();
    if name.len()>128||!name.ends_with(".toml")||name.starts_with('.')||
        !name.bytes().all(|b|b.is_ascii_alphanumeric()||matches!(b,b'-'|b'_'|b'.')){
        return Err(invalid("marker must name a local immutable revision TOML"))
    }
    Ok(marker.parent().ok_or_else(||invalid("missing deploy parent"))?.join(name))
}
pub struct Observer{marker:PathBuf,state:PathBuf,fd:File,last:Option<PathBuf>,last_check:Instant,invalid:bool}
impl Observer{
    pub fn new(marker:PathBuf)->io::Result<(Self,PathBuf)>{
        let dir=marker.parent().ok_or_else(||invalid("missing deploy directory"))?;
        check_dir(dir)?;
        let raw=unsafe{libc::inotify_init1(libc::IN_NONBLOCK|libc::IN_CLOEXEC)};
        if raw<0{return Err(io::Error::last_os_error())}
        let fd=unsafe{File::from_raw_fd(raw)};
        let path=CString::new(dir.as_os_str().as_bytes()).map_err(|_|invalid("invalid deploy directory"))?;
        let mask=libc::IN_CLOSE_WRITE|libc::IN_MOVED_TO|libc::IN_DELETE|libc::IN_ATTRIB|libc::IN_CREATE|libc::IN_MOVE_SELF|libc::IN_DELETE_SELF;
        if unsafe{libc::inotify_add_watch(fd.as_raw_fd(),path.as_ptr(),mask)}<0{return Err(io::Error::last_os_error())}
        let name=marker.file_name().and_then(|n|n.to_str()).ok_or_else(||invalid("invalid marker filename"))?;
        if name.len()>128||name.starts_with('.')||!name.bytes().all(|b|b.is_ascii_alphanumeric()||matches!(b,b'-'|b'_'|b'.')){return Err(invalid("invalid marker filename"))}
        let state=dir.join(format!(".{name}.last-good"));
        // Only an absent state permits the first-deploy path. Corrupt or
        // inaccessible committed state must never silently select a candidate.
        let initial=match revision(&state){
            Ok(p)=>p,
            Err(e) if e.kind()==io::ErrorKind::NotFound=>revision(&marker)?,
            Err(e)=>return Err(e),
        };
        Ok((Self{marker,state,fd,last:Some(initial.clone()),last_check:Instant::now(),invalid:false},initial))
    }
    pub fn commit(&self,config:&Path)->io::Result<()>{
        let dir=self.state.parent().ok_or_else(||invalid("missing state parent"))?;
        check_dir(dir)?;
        if config.parent()!=Some(dir){return Err(invalid("revision outside deploy directory"))}
        let name=config.file_name().and_then(|n|n.to_str()).ok_or_else(||invalid("invalid revision name"))?;
        let tmp=self.state.with_extension(format!("tmp-{}",std::process::id()));
        let mut f=OpenOptions::new().write(true).create_new(true).mode(0o600).custom_flags(libc::O_NOFOLLOW).open(&tmp)?;
        let result=(||{
            writeln!(f,"{name}")?;
            f.sync_all()?;
            fs::rename(&tmp,&self.state)?;
            Ok(())
        })();
        if result.is_err(){let _=fs::remove_file(&tmp);return result}
        // After rename the state is logically committed; a directory fsync
        // error is an explicit durability warning, not a false rollback.
        if let Err(e)=File::open(dir).and_then(|d|d.sync_all()){
            eprintln!("PHRUNNER_DEPLOY_STATE_DURABILITY_WARNING: {e}");
        }
        Ok(())
    }
    pub(crate) fn desired(&self)->io::Result<PathBuf>{revision(&self.marker)}
    pub(crate) fn source_lock(&self)->io::Result<File>{
        let dir=self.marker.parent().ok_or_else(||invalid("missing marker directory"))?;
        check_dir(dir)?;
        let marker_name=self.marker.file_name().and_then(|p|p.to_str()).ok_or_else(||invalid("invalid source marker"))?;
        let lock=OpenOptions::new().read(true).write(true).create(true).mode(0o600).custom_flags(libc::O_NOFOLLOW|libc::O_NONBLOCK).open(dir.join(format!(".{marker_name}.publish-lock")))?;
        let md=lock.metadata()?;
        if !md.is_file()||md.uid()!=0||md.mode()&0o077!=0||md.nlink()!=1{return Err(invalid("invalid source publication lock"))}
        if unsafe{libc::flock(lock.as_raw_fd(),libc::LOCK_EX|libc::LOCK_NB)}!=0{return Err(io::Error::last_os_error())}
        Ok(lock)
    }
    pub(crate) fn publish_source(&mut self,_held_lock:&File,expected:&Path,next:&Path)->io::Result<()>{
        let dir=self.marker.parent().ok_or_else(||invalid("missing marker directory"))?;
        check_dir(dir)?;
        if next.parent()!=Some(dir)||revision(&self.marker)?!=expected{return Err(invalid("desired revision changed during source staging"))}
        let name=next.file_name().and_then(|p|p.to_str()).ok_or_else(||invalid("invalid revision name"))?;
        if name.len()>128||!name.ends_with(".toml")||name.starts_with('.')||!name.bytes().all(|b|b.is_ascii_alphanumeric()||matches!(b,b'-'|b'_'|b'.')){return Err(invalid("invalid source revision name"))}
        let tmp=dir.join(format!(".{}.source-{}",self.marker.file_name().unwrap_or_default().to_string_lossy(),std::process::id()));
        let mut out=OpenOptions::new().create_new(true).write(true).mode(0o600).custom_flags(libc::O_NOFOLLOW).open(&tmp)?;
        let result=(||{
            writeln!(out,"{name}")?;out.sync_all()?;
            if revision(&self.marker)?!=expected{return Err(invalid("desired revision changed during source staging"))}
            fs::rename(&tmp,&self.marker)?;
            Ok(())
        })();
        if result.is_err(){let _=fs::remove_file(&tmp);return result}
        self.last=Some(next.to_owned());
        if let Err(e)=File::open(dir).and_then(|d|d.sync_all()){eprintln!("TENSEKAI_SOURCE_MARKER_DURABILITY_WARNING: {e}");}
        Ok(())
    }
    pub fn changed(&mut self)->Option<PathBuf>{
        // Coalesce bursts; periodic bounded reconciliation also handles lost
        // inotify events. A marker names an immutable revision; retry by
        // publishing a new revision name, never by modifying a failed one.
        let mut buf=[0u8;8192];
        let dirty=match self.fd.read(&mut buf){Ok(n)=>n>0,Err(e)=>e.kind()!=io::ErrorKind::WouldBlock};
        if !dirty&&self.last_check.elapsed()<Duration::from_secs(5){return None}
        self.last_check=Instant::now();
        match revision(&self.marker){
            Ok(path)=>{
                self.invalid=false;
                if self.last.as_ref()==Some(&path){return None}
                self.last=Some(path.clone());Some(path)
            }
            Err(e)=>{
                if !self.invalid{eprintln!("PHRUNNER_DEPLOY_MARKER_INVALID: {e}");self.invalid=true;}
                None
            }
        }
    }
}
