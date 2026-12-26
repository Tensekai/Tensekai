//! Root-private, bounded per-process lifecycle history. The panel consumes
//! structured events through a future authorized management interface.
//! Child stdout/stderr are deliberately separate and may contain secrets.
use serde::{Deserialize,Serialize};
use std::{fs::{self,File,OpenOptions},io::{self,Read,Write},os::unix::fs::{MetadataExt,OpenOptionsExt},path::{Path,PathBuf}};
use crate::process_manager::{Outcome,Phase};
const MAX_BYTES:u64=1024*1024;
const MAX_LINE:usize=4096;
const KEEP:usize=4;

#[derive(Clone,Copy,Debug,Serialize)]
#[serde(rename_all="snake_case")]
pub enum Kind{StartRequested,Started,SpawnFailed,Exited,RestartScheduled,RestartLimit,StopRequested,KillRequested,Stopped,Recovered,HealthHealthy,HealthUnhealthy,UnexpectedExit,DowntimeExceeded,MemoryLimit,PidLimit,SupervisionFault}

#[derive(Debug,Serialize)]
pub struct Event{
    pub version:u8,
    pub sequence:u64,
    pub unix_ms:u64,
    pub kind:Kind,
    pub phase:Phase,
    pub pid:Option<u32>,
    pub outcome:Option<Outcome>,
    pub uptime_ms:Option<u64>,
    pub downtime_ms:Option<u64>,
    pub retry_delay_ms:Option<u64>,
}
#[derive(Deserialize)]
struct Sequence{sequence:u64}
fn invalid(msg:&str)->io::Error{io::Error::new(io::ErrorKind::InvalidData,msg)}
fn protected_dir(path:&Path)->io::Result<()>{
    if !path.is_absolute()||fs::canonicalize(path)?!=path{return Err(invalid("process history requires canonical directory"))}
    for (i,p) in path.ancestors().enumerate(){
        let m=fs::symlink_metadata(p)?;
        if !m.is_dir()||m.uid()!=0||m.mode()&0o022!=0||(i==0&&m.mode()&0o777!=0o700){
            return Err(invalid("process history requires root-owned private directory"))
        }
    }
    Ok(())
}
fn checked(file:&File)->io::Result<()>{
    let m=file.metadata()?;
    if !m.is_file()||m.uid()!=0||m.nlink()!=1||m.mode()&0o777!=0o600{return Err(invalid("invalid process history file"))}
    Ok(())
}
fn open_existing(path:&Path)->io::Result<Option<File>>{
    match OpenOptions::new().read(true).custom_flags(libc::O_NOFOLLOW|libc::O_NONBLOCK).open(path){
        Ok(f)=>{checked(&f)?;Ok(Some(f))},
        Err(e) if e.kind()==io::ErrorKind::NotFound=>Ok(None),
        Err(e)=>Err(e)
    }
}
fn scan(file:File)->io::Result<u64>{
    let mut data=Vec::new();file.take(MAX_BYTES+1).read_to_end(&mut data)?;
    if data.len() as u64>MAX_BYTES{return Err(invalid("oversize process history"))}
    if !data.is_empty()&&!data.ends_with(b"\n"){return Err(invalid("incomplete process history record"))}
    let mut last=0;
    for line in data.split(|b|*b==b'\n').filter(|l|!l.is_empty()){
        if line.len()>MAX_LINE{return Err(invalid("oversize process event"))}
        let s:Sequence=serde_json::from_slice(line).map_err(io::Error::other)?;
        if s.sequence<=last{return Err(invalid("non-monotonic process history"))}
        last=s.sequence;
    }
    Ok(last)
}

// One writer per protected process directory. No untrusted path segments.
// A persistent lock prevents duplicate supervisors using the same history.
pub struct Journal{dir:PathBuf,_lock:File,sequence:u64}
impl Journal{
    pub fn open(dir:&Path)->io::Result<Self>{
        use std::os::fd::AsRawFd;
        protected_dir(dir)?;
        let lock=OpenOptions::new().read(true).write(true).create(true).mode(0o600)
            .custom_flags(libc::O_NOFOLLOW|libc::O_NONBLOCK).open(dir.join(".history.lock"))?;
        checked(&lock)?;
        if unsafe{libc::flock(lock.as_raw_fd(),libc::LOCK_EX|libc::LOCK_NB)}!=0{return Err(io::Error::last_os_error())}
        // SIGKILL/power loss may interrupt the final append. Repair only
        // the unfinished tail of the active file under the exclusive lock;
        // malformed complete records and rotated files still fail closed.
        let active=Self::path(dir,0);
        if let Some(f)=open_existing(&active)?{
            let mut data=Vec::new();f.take(MAX_BYTES+1).read_to_end(&mut data)?;
            if data.len() as u64>MAX_BYTES{return Err(invalid("oversize process history"))}
            if !data.is_empty()&&!data.ends_with(b"\n"){
                let len=data.iter().rposition(|b|*b==b'\n').map_or(0,|p|p+1);
                let f=OpenOptions::new().write(true).custom_flags(libc::O_NOFOLLOW|libc::O_NONBLOCK).open(&active)?;
                checked(&f)?;f.set_len(len as u64)?;f.sync_data()?;File::open(dir)?.sync_all()?;
                eprintln!("TENSEKAI_PROCESS_HISTORY_INCOMPLETE_TAIL_RECOVERED");
            }
        }
        let mut sequence=0;
        for i in 0..=KEEP{
            if let Some(f)=open_existing(&Self::path(dir,i))?{sequence=sequence.max(scan(f)?);}
        }
        Ok(Self{dir:dir.to_owned(),_lock:lock,sequence})
    }
    fn path(dir:&Path,i:usize)->PathBuf{if i==0{dir.join("events.jsonl")}else{dir.join(format!("events.jsonl.{i}"))}}
    fn rotate(&self)->io::Result<()>{
        // All entries are in a root-private directory. Reject unexpected
        // file types before replacing any history.
        for i in 0..=KEEP{let _=open_existing(&Self::path(&self.dir,i))?;}
        for i in (0..KEEP).rev(){
            let old=Self::path(&self.dir,i);
            match fs::rename(&old,Self::path(&self.dir,i+1)){
                Ok(())=>{},Err(e) if e.kind()==io::ErrorKind::NotFound=>{},Err(e)=>return Err(e)
            }
        }
        File::open(&self.dir)?.sync_all()
    }
    // Bounded chronological page, with explicit retention gap reporting.
    pub fn since(&self,after:u64)->io::Result<serde_json::Value>{
        if after>self.sequence{return Err(invalid("event cursor ahead of journal"))}
        if after==self.sequence{return Ok(serde_json::json!({"events":[],"next":after,"latest":self.sequence,"gap":false}))}
        let mut events=Vec::new();let mut oldest=None;let mut next=after;let mut previous=0;
        'files: for i in (0..=KEEP).rev(){
            let Some(f)=open_existing(&Self::path(&self.dir,i))?else{continue};
            let mut data=Vec::new();f.take(MAX_BYTES+1).read_to_end(&mut data)?;
            if data.len() as u64>MAX_BYTES||!data.is_empty()&&!data.ends_with(b"\n"){return Err(invalid("invalid event history"))}
            for line in data.split(|b|*b==b'\n').filter(|l|!l.is_empty()){
                if line.len()>MAX_LINE{return Err(invalid("oversize process event"))}
                let seq:Sequence=serde_json::from_slice(line).map_err(io::Error::other)?;
                if seq.sequence<=previous{return Err(invalid("non-monotonic process events"))}
                previous=seq.sequence;oldest.get_or_insert(seq.sequence);
                if seq.sequence>after{
                    events.push(serde_json::from_slice::<serde_json::Value>(line).map_err(io::Error::other)?);
                    next=seq.sequence;if events.len()==16{break 'files}
                }
            }
        }
        Ok(serde_json::json!({"events":events,"next":next,"latest":self.sequence,"gap":oldest.is_some_and(|s|s>after.saturating_add(1))}))
    }
    pub fn latest(&self)->u64{self.sequence}
    pub fn append(&mut self,mut e:Event)->io::Result<u64>{
        e.version=1;
        e.sequence=self.sequence.checked_add(1).ok_or_else(||invalid("process event sequence exhausted"))?;
        let mut bytes=serde_json::to_vec(&e).map_err(io::Error::other)?;
        if bytes.len()>MAX_LINE{return Err(invalid("oversize process event"))}
        bytes.push(b'\n');
        let path=Self::path(&self.dir,0);
        if let Some(f)=open_existing(&path)?{
            if f.metadata()?.len().saturating_add(bytes.len() as u64)>MAX_BYTES{self.rotate()?;}
        }
        let mut f=OpenOptions::new().append(true).create(true).mode(0o600)
            .custom_flags(libc::O_NOFOLLOW|libc::O_NONBLOCK).open(path)?;
        checked(&f)?;
        f.write_all(&bytes)?;
        // Reserve the sequence even if sync fails; executor must surface
        // persistence failure, not retry blindly under the same sequence.
        self.sequence=e.sequence;
        f.sync_data()?;File::open(&self.dir)?.sync_all()?;
        Ok(self.sequence)
    }
}
#[cfg(test)]
mod tests{
    use super::*;
    #[test]fn event_contract_contains_no_command_or_environment(){
        let e=Event{version:1,sequence:1,unix_ms:42,kind:Kind::Exited,phase:Phase::Backoff,pid:Some(123),outcome:Some(Outcome::Exit(7)),uptime_ms:Some(500),downtime_ms:None,retry_delay_ms:Some(1000)};
        let v=serde_json::to_value(e).unwrap();
        assert_eq!(v["kind"],"exited");assert_eq!(v["phase"],"backoff");
        assert_eq!(v["outcome"]["kind"],"exit");assert_eq!(v["outcome"]["value"],7);
        assert!(v.get("args").is_none()&&v.get("env").is_none());
    }
}
