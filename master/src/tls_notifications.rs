//! Root-only optional persistent TLS event outbox and independent delivery.
//! Never invoked from an HTTP request or worker. At-least-once delivery.
use serde::{Deserialize,Serialize};
use sha2::{Digest,Sha256};
use std::{fs::{self,File,OpenOptions},io::{self,Read,Write},os::{fd::AsRawFd,unix::fs::{MetadataExt,OpenOptionsExt}},path::{Path,PathBuf},process::{Command,Stdio}};
type Result<T>=std::result::Result<T,Box<dyn std::error::Error>>;
#[derive(Debug,Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct Policy{pub directory:PathBuf,pub hook:Option<PathBuf>}
#[derive(Debug,Serialize,Deserialize)]
#[serde(deny_unknown_fields)]
struct Event{version:u8,id:String,host:String,kind:String,detail:Option<String>,expires:Option<i64>,created:i64}
const MAX_EVENTS:usize=4096;
const MAX_EVENT_BYTES:u64=4096;
fn digest(s:&[u8])->String{format!("{:x}",Sha256::digest(s))}
fn valid_id(s:&str)->bool{s.len()==64&&s.bytes().all(|b|b.is_ascii_digit()||(b'a'..=b'f').contains(&b))}
fn protected_dir(path:&Path)->Result<()>{
    if !path.is_absolute()||fs::canonicalize(path)?!=path{return Err("notification directory must be canonical absolute".into())}
    for (i,p) in path.ancestors().enumerate(){
        let m=fs::symlink_metadata(p)?;
        if !m.is_dir()||m.uid()!=0||m.mode()&0o022!=0||(i==0&&m.mode()&0o777!=0o700){
            return Err("notification directory must be root-owned 0700 with protected ancestors".into())
        }
    }
    Ok(())
}
fn protected_hook(path:&Path)->Result<()>{
    if !path.is_absolute()||fs::canonicalize(path)?!=path{return Err("notification hook must be canonical absolute".into())}
    for (i,p) in path.ancestors().enumerate(){
        let m=fs::symlink_metadata(p)?;
        if m.uid()!=0||m.mode()&0o022!=0||m.file_type().is_symlink()||
            (i==0&&(!m.is_file()||m.mode()&0o6000!=0||m.mode()&0o111==0))||(i>0&&!m.is_dir()){
            return Err("notification hook must be protected root-owned executable".into())
        }
    }
    Ok(())
}
fn lock(dir:&Path,name:&str)->Result<File>{
    let file=OpenOptions::new().read(true).write(true).create(true).mode(0o600)
        .custom_flags(libc::O_NOFOLLOW|libc::O_NONBLOCK).open(dir.join(name))?;
    let m=file.metadata()?;
    if !m.is_file()||m.uid()!=0||m.nlink()!=1||m.mode()&0o777!=0o600{return Err("invalid notification lock".into())}
    if unsafe{libc::flock(file.as_raw_fd(),libc::LOCK_EX|libc::LOCK_NB)}!=0{return Err("notification lock busy".into())}
    Ok(file)
}
fn read(path:&Path)->Result<Option<Vec<u8>>>{
    let f=match OpenOptions::new().read(true).custom_flags(libc::O_NOFOLLOW|libc::O_NONBLOCK).open(path){
        Ok(f)=>f,Err(e) if e.kind()==io::ErrorKind::NotFound=>return Ok(None),Err(e)=>return Err(e.into())
    };
    let m=f.metadata()?;
    if !m.is_file()||m.uid()!=0||m.nlink()!=1||m.mode()&0o777!=0o600||m.len()>MAX_EVENT_BYTES{return Err("invalid private notification record".into())}
    let mut data=Vec::new();f.take(MAX_EVENT_BYTES+1).read_to_end(&mut data)?;
    if data.len() as u64>MAX_EVENT_BYTES{return Err("notification record too large".into())}
    Ok(Some(data))
}
fn atomic(path:&Path,data:&[u8])->Result<()>{
    let dir=path.parent().ok_or("missing notification parent")?;
    let stamp=std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH)?.as_nanos();
    let tmp=dir.join(format!(".tmp-{}-{stamp}",std::process::id()));
    let mut f=OpenOptions::new().write(true).create_new(true).mode(0o600).custom_flags(libc::O_NOFOLLOW).open(&tmp)?;
    let result=(||->Result<()>{f.write_all(data)?;f.sync_all()?;fs::rename(&tmp,path)?;File::open(dir)?.sync_all()?;Ok(())})();
    if result.is_err(){let _=fs::remove_file(&tmp);}
    result
}
fn paths(dir:&Path)->Result<Vec<PathBuf>>{
    let mut paths=Vec::new();
    for entry in fs::read_dir(dir)?{
        let p=entry?.path();
        if p.extension().and_then(|x|x.to_str())==Some("json"){
            if !p.file_stem().and_then(|x|x.to_str()).is_some_and(valid_id){return Err("invalid notification filename".into())}
            paths.push(p);
            if paths.len()>MAX_EVENTS{return Err("notification queue exceeds capacity".into())}
        }
    }
    paths.sort();Ok(paths)
}
fn identifier(host:&str,kind:&str,detail:Option<&str>,expires:Option<i64>,now:i64)->String{
    let period=if kind.ends_with("-warning"){86400}else{3600};
    digest(format!("{host}\n{kind}\n{}\n{}\n{}",detail.unwrap_or(""),expires.unwrap_or(0),now.div_euclid(period)).as_bytes())
}
fn enqueue(policy:&Policy,host:&str,kind:&str,detail:Option<&str>,expires:Option<i64>)->Result<()>{
    protected_dir(&policy.directory)?;
    let now=crate::acme_policy::now()?;
    let id=identifier(host,kind,detail,expires,now);
    let _lock=lock(&policy.directory,".queue-lock")?;
    let path=policy.directory.join(format!("{id}.json"));
    if read(&path)?.is_some(){return Ok(())}
    if paths(&policy.directory)?.len()>=MAX_EVENTS{return Err("TLS notification queue full".into())}
    let event=Event{version:1,id,host:host.to_owned(),kind:kind.to_owned(),detail:detail.map(str::to_owned),expires,created:now};
    atomic(&path,&serde_json::to_vec(&event)?)
}
// Failures to notify are logged but never change the result of issuance,
// activation, or other sites. No event data goes to the journal on errors.
pub(crate) fn emit(policy:Option<&Policy>,host:&str,kind:&str,detail:Option<&str>,expires:Option<i64>){
    if let Some(p)=policy{
        if enqueue(p,host,kind,detail,expires).is_err(){eprintln!("TENSEKAI_TLS_NOTIFY_QUEUE_FAILED host={host} kind={kind}");}
    }
}
pub(crate) fn expiry(policy:Option<&Policy>,host:&str,source:&str,level:&str,leaf:&crate::acme_policy::Leaf){
    emit(policy,host,&format!("{source}-{level}"),Some(&leaf.digest),Some(leaf.end));
}
fn event_at(path:&Path)->Result<Event>{
    let data=read(path)?.ok_or("missing notification event")?;
    let e:Event=serde_json::from_slice(&data)?;
    if e.version!=1||!valid_id(&e.id)||path.file_stem().and_then(|x|x.to_str())!=Some(e.id.as_str())||
        e.created<0||!crate::handoff::valid_host(&e.host)||
        e.kind.is_empty()||e.kind.len()>64||!e.kind.bytes().all(|b|b.is_ascii_lowercase()||b==b'-')||
        e.detail.as_ref().is_some_and(|s|s.len()>128||!s.bytes().all(|b|b.is_ascii_alphanumeric()||b==b'-'))||
        identifier(&e.host,&e.kind,e.detail.as_deref(),e.expires,e.created)!=e.id{
        return Err("invalid notification event".into())
    }
    Ok(e)
}
pub(crate) fn deliver(policy:&Policy,status:bool)->Result<()>{
    protected_dir(&policy.directory)?;
    let _delivery=if status{None}else{Some(lock(&policy.directory,".delivery-lock")?)};
    let mut entries=Vec::new();
    for path in paths(&policy.directory)?{
        let e=event_at(&path)?;
        let sent=path.with_extension("sent");
        let delivered=match read(&sent)?{None=>false,Some(b) if b==b"delivered\n"=>true,Some(_)=>return Err("invalid notification delivery receipt".into())};
        entries.push((e,path,sent,delivered));
    }
    entries.sort_by_key(|(e,_,_,_)|e.created);
    let pending=entries.iter().filter(|e|!e.3).count();
    println!("TENSEKAI_TLS_NOTIFY_STATUS pending={pending} delivered={} hook_configured={}",entries.len()-pending,policy.hook.is_some());
    if status{return Ok(())}
    let now=crate::acme_policy::now()?;
    // Keep delivered IDs for 48h, longer than both dedup windows.
    {let _queue=lock(&policy.directory,".queue-lock")?;
        for (e,path,sent,delivered) in &entries{
            if *delivered&&now.saturating_sub(e.created)>172800{fs::remove_file(path)?;fs::remove_file(sent)?;}
        }
        File::open(&policy.directory)?.sync_all()?;
    }
    let Some(hook)=policy.hook.as_ref()else{return Ok(())};
    protected_hook(hook)?;
    let mut failed=0usize;let mut delivered=0usize;
    for (e,path,sent,done) in entries.into_iter().filter(|x|!x.3).take(16){
        let _=done;
        // Root-configured executable, no shell expansion, no inherited
        // environment, bounded runtime. Hook reads its only argument (JSON).
        let result=Command::new("/usr/bin/timeout").args(["--kill-after=1s","10s"]).arg(hook).arg(&path)
            .env_clear().env("PATH","/usr/bin:/bin").env("LC_ALL","C").current_dir("/")
            .stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null()).status();
        if result.is_ok_and(|s|s.success()){
            atomic(&sent,b"delivered\n")?;delivered+=1;
            println!("TENSEKAI_TLS_NOTIFY_DELIVERED id={} host={}",e.id,e.host);
        }else{failed+=1;eprintln!("TENSEKAI_TLS_NOTIFY_DELIVERY_FAILED id={} host={}",e.id,e.host);}
    }
    println!("TENSEKAI_TLS_NOTIFY_SUMMARY delivered={delivered} failed={failed}");
    if failed>0{return Err("one or more notification deliveries failed; queued for retry".into())}
    Ok(())
}
#[cfg(test)]
mod tests{
    use super::*;
    #[test]fn dedup_and_escalation(){
        let id=identifier("a.test","active-warning",Some("leaf"),Some(123),1);
        assert_eq!(id,identifier("a.test","active-warning",Some("leaf"),Some(123),86399));
        assert_ne!(id,identifier("a.test","active-warning",Some("leaf"),Some(123),86400));
        assert_ne!(id,identifier("a.test","active-critical",Some("leaf"),Some(123),1));
        assert_ne!(id,identifier("b.test","active-warning",Some("leaf"),Some(123),1));
        assert_ne!(identifier("a.test","renewal-failed",None,None,0),identifier("a.test","renewal-failed",None,None,3600));
    }
}
