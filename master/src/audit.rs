//! Optional structured master lifecycle/management events. No tenant input or raw diagnostics.
use serde::Serialize;
use std::{io,sync::{Arc,mpsc::{self,SyncSender},atomic::{AtomicU64,Ordering::Relaxed}},thread,time::{SystemTime,UNIX_EPOCH}};
#[derive(Serialize)]
struct Event{ts_unix_ms:u64,kind:&'static str,event:&'static str,site:Option<String>,pid:Option<u32>,generation:Option<u64>,success:Option<bool>,#[serde(skip_serializing_if="Option::is_none")] status:Option<u16>,#[serde(skip_serializing_if="Option::is_none")] peer_ip:Option<std::net::IpAddr>,#[serde(skip_serializing_if="Option::is_none")] duration_us:Option<u64>}
fn event(kind:&'static str,code:&'static str,site:Option<&str>,pid:Option<u32>,generation:Option<u64>,success:Option<bool>)->Event{
    Event{ts_unix_ms:SystemTime::now().duration_since(UNIX_EPOCH).map_or(0,|d|d.as_millis().min(u64::MAX as u128) as u64),
        kind,event:code,site:site.map(str::to_owned),pid,generation,success,status:None,peer_ip:None,duration_us:None}
}
// The inherited stderr may be shared with other processes, and stdout may
// be redirected to the same descriptor. Rust's stderr lock is process-local;
// writeln! can write the prefix, JSON and newline in separate syscalls.
// Assemble one bounded record and issue exactly one successful write.
const MAX_RECORD:usize=4096; // Linux PIPE_BUF
fn encode(event:&Event)->io::Result<Vec<u8>>{
    let mut line=b"TENSEKAI_AUDIT ".to_vec();
    serde_json::to_writer(&mut line,event).map_err(io::Error::other)?;
    line.push(b'\n');
    if line.len()>MAX_RECORD{return Err(io::Error::other("audit record exceeds atomic pipe write bound"))}
    Ok(line)
}
fn write_record(fd:std::os::fd::RawFd,line:&[u8])->io::Result<()>{
    if line.is_empty()||line.len()>MAX_RECORD{return Err(io::Error::other("invalid audit record length"))}
    loop{
        let n=unsafe{libc::write(fd,line.as_ptr().cast(),line.len())};
        if n==line.len() as isize{return Ok(())}
        if n<0{
            let e=io::Error::last_os_error();
            if e.kind()==io::ErrorKind::Interrupted{continue}
            return Err(e)
        }
        // Do not append a second fragment to a shared descriptor.
        return Err(io::Error::new(io::ErrorKind::WriteZero,"short audit record write"))
    }
}
fn write(event:&Event)->io::Result<()>{
    write_record(libc::STDERR_FILENO,&encode(event)?)
}
#[derive(Clone)]
pub struct Sink{tx:SyncSender<Event>,dropped:Arc<AtomicU64>}
impl Sink{
    fn enqueue(&self,e:Event){if self.tx.try_send(e).is_err(){self.dropped.fetch_add(1,Relaxed);}}
    pub fn ingress(&self,code:&'static str,site:&str,status:u16,peer:Option<std::net::IpAddr>,elapsed:std::time::Duration,success:bool){
        let mut e=event("http_policy",code,Some(site),None,None,Some(success));
        e.status=Some(status);e.peer_ip=peer;e.duration_us=Some(elapsed.as_micros().min(u64::MAX as u128) as u64);self.enqueue(e);
    }
    pub fn emit(&self,code:&'static str,site:Option<&str>,pid:Option<u32>,generation:Option<u64>,success:Option<bool>){
        self.enqueue(event("supervisor",code,site,pid,generation,success));
    }
}
pub struct Audit{sink:Option<Sink>,writer:Option<thread::JoinHandle<()>>}
impl Audit{
    pub fn start(enabled:bool)->std::io::Result<Self>{
        if !enabled{return Ok(Self{sink:None,writer:None})}
        let (tx,rx)=mpsc::sync_channel::<Event>(1024);
        let dropped=Arc::new(AtomicU64::new(0));let count=dropped.clone();
        let writer=thread::Builder::new().name("tensekai-master-audit".into()).spawn(move||{
            for e in rx{if write(&e).is_err(){count.fetch_add(1,Relaxed);}}
            let n=count.load(Relaxed);
            if n!=0{let _=write_record(libc::STDERR_FILENO,format!("TENSEKAI_AUDIT_DROPPED {n}\n").as_bytes());}
        })?;
        Ok(Self{sink:Some(Sink{tx,dropped}),writer:Some(writer)})
    }
    pub fn sink(&self)->Option<Sink>{self.sink.clone()}
}
impl Drop for Audit{fn drop(&mut self){self.sink.take();if let Some(writer)=self.writer.take(){let _=writer.join();}}}
pub fn management(code:&'static str,success:bool){
    let _=write(&event("management",code,None,Some(std::process::id()),None,Some(success)));
}

#[cfg(test)]
mod tests{
    use super::*;
    use std::{io::{BufRead,BufReader},os::fd::{AsRawFd,FromRawFd}};
    #[test]
    fn concurrent_audit_records_remain_complete(){
        let mut fds=[-1;2];
        assert_eq!(unsafe{libc::pipe2(fds.as_mut_ptr(),libc::O_CLOEXEC)},0);
        let reader=unsafe{std::fs::File::from_raw_fd(fds[0])};
        let writer=Arc::new(unsafe{std::fs::File::from_raw_fd(fds[1])});
        let collect=thread::spawn(move||{
            let mut records=std::collections::HashSet::new();
            for line in BufReader::new(reader).lines(){
                let line=line.unwrap();
                let value:serde_json::Value=serde_json::from_str(line.strip_prefix("TENSEKAI_AUDIT ").unwrap()).unwrap();
                assert_eq!(value["event"],"worker_started");
                let pid=value["pid"].as_u64().unwrap();
                let generation=value["generation"].as_u64().unwrap();
                assert!(records.insert((pid,generation)));
            }
            records
        });
        let mut tasks=Vec::new();
        for pid in 0..8u32{
            let fd=writer.clone();
            tasks.push(thread::spawn(move||{
                for generation in 0..100u64{
                    let e=event("supervisor","worker_started",Some("example.test"),Some(pid),Some(generation),Some(true));
                    write_record(fd.as_raw_fd(),&encode(&e).unwrap()).unwrap();
                }
            }));
        }
        for task in tasks{task.join().unwrap();}
        drop(writer);
        assert_eq!(collect.join().unwrap().len(),800);
    }
    #[test]
    fn reject_oversized_record(){
        let site="x".repeat(MAX_RECORD);
        assert!(encode(&event("supervisor","worker_started",Some(&site),None,None,None)).is_err());
    }
}
