//! Optional bounded per-worker request telemetry. No file I/O on HTTP threads.
use axum::{body::{Body,Bytes},extract::Request,http::{HeaderValue,Response}};
use http_body::{Body as HttpBody,Frame,SizeHint};
use serde::{Deserialize,Serialize};
use std::{collections::VecDeque,ffi::CString,fs::File,io::{self,Write},net::IpAddr,os::fd::{AsRawFd,FromRawFd},os::unix::fs::MetadataExt,path::{Path,PathBuf},pin::Pin,sync::{Arc,Mutex,atomic::{AtomicU64,Ordering::Relaxed}},task::{Context as TaskContext,Poll},thread,time::{Instant,SystemTime,UNIX_EPOCH}};
fn default_queue()->usize{4096}
fn default_mib()->u64{32}
fn default_files()->usize{4}
fn default_history()->usize{16}
fn yes()->bool{true}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config{
    directory:PathBuf,
    #[serde(default="default_queue")] queue_capacity:usize,
    #[serde(default="default_mib")] max_file_mib:u64,
    #[serde(default="default_files")] keep_files:usize,
    #[serde(default)] slow_ms:u64,
    #[serde(default)] metrics:bool,
    #[serde(default="yes")] access_log:bool,
    #[serde(default="default_history")] history_files:usize,
    #[serde(default="yes")] redact_php_diagnostics:bool,
}
pub struct Settings{directory:PathBuf,queue:usize,max_bytes:u64,keep:usize,slow_ms:u64,metrics:bool,access_log:bool,history:usize,redact_php_diagnostics:bool}
impl Config{
    pub fn compile(self,base:&Path,app:&Path)->Result<Settings,Box<dyn std::error::Error>>{
        if !(64..=65536).contains(&self.queue_capacity)||!(1..=1024).contains(&self.max_file_mib)||
            !(1..=32).contains(&self.keep_files)||self.history_files>1024||self.slow_ms>3_600_000||(!self.access_log&&!self.metrics){return Err("invalid logging limits".into())}
        let directory=std::fs::canonicalize(base.join(self.directory))?;
        let meta=std::fs::metadata(&directory)?;
        if directory.starts_with(app)||!meta.is_dir()||meta.uid()!=unsafe{libc::geteuid()}||meta.mode()&0o077!=0{
            return Err("logging directory must be private (0700), worker-owned and outside application root".into())
        }
        Ok(Settings{directory,queue:self.queue_capacity,max_bytes:self.max_file_mib*1024*1024,keep:self.keep_files,slow_ms:self.slow_ms,metrics:self.metrics,access_log:self.access_log,history:self.history_files,redact_php_diagnostics:self.redact_php_diagnostics})
    }
}
#[derive(Default)]
pub struct Counters{
    pub started:AtomicU64,pub finished:AtomicU64,pub cancelled:AtomicU64,pub body_errors:AtomicU64,
    pub bytes:AtomicU64,pub dropped:AtomicU64,pub write_errors:AtomicU64,pub active:AtomicU64,
    pub runtime_failures:AtomicU64,pub php_diagnostics:AtomicU64,pub slow:AtomicU64,pub duration_us:AtomicU64,pub duration_buckets:[AtomicU64;11],
    pub status_2xx:AtomicU64,pub status_3xx:AtomicU64,pub status_4xx:AtomicU64,pub status_5xx:AtomicU64,
}
pub struct Log{tx:Option<crossbeam_channel::Sender<Event>>,pub counters:Arc<Counters>,prefix:String,seq:AtomicU64,slow_ms:u64,redact_php_diagnostics:bool}
#[derive(Serialize)]
#[serde(untagged)]
enum Event{Access(Record),Runtime(RuntimeEvent)}
#[derive(Serialize)]
struct RuntimeEvent{ts_unix_ms:u64,kind:&'static str,event:&'static str,request_id:Option<String>,count:u64}
#[derive(Serialize)]
struct Record{
    ts_unix_ms:u64,request_id:String,method:&'static str,peer_ip:IpAddr,effective_ip:Option<IpAddr>,
    transport:&'static str,status:Option<u16>,body_bytes:u64,duration_us:u64,outcome:&'static str,slow:bool,
}
fn now_ms()->u64{SystemTime::now().duration_since(UNIX_EPOCH).map_or(0,|d|d.as_millis().min(u64::MAX as u128) as u64)}
struct DirectoryLock<'a>(&'a File);
impl Drop for DirectoryLock<'_>{fn drop(&mut self){unsafe{libc::flock(self.0.as_raw_fd(),libc::LOCK_UN);}}}
fn open_new(dir:&File,name:&str)->io::Result<File>{
    if unsafe{libc::flock(dir.as_raw_fd(),libc::LOCK_SH)}!=0{return Err(io::Error::last_os_error())}
    let _guard=DirectoryLock(dir);
    let name=CString::new(name).map_err(io::Error::other)?;
    let fd=unsafe{libc::openat(dir.as_raw_fd(),name.as_ptr(),libc::O_WRONLY|libc::O_CREAT|libc::O_EXCL|libc::O_CLOEXEC|libc::O_NOFOLLOW,0o600)};
    if fd<0{return Err(io::Error::last_os_error())}
    let file=unsafe{File::from_raw_fd(fd)};
    if unsafe{libc::flock(file.as_raw_fd(),libc::LOCK_EX|libc::LOCK_NB)}!=0{return Err(io::Error::last_os_error())}
    Ok(file)
}
fn remove(dir:&File,name:&str)->io::Result<()>{
    let name=CString::new(name).map_err(io::Error::other)?;
    if unsafe{libc::unlinkat(dir.as_raw_fd(),name.as_ptr(),0)}!=0{return Err(io::Error::last_os_error())}
    Ok(())
}
// Retention is serialized by a directory flock. Active writers hold flock
// on their current file. Only exact server-generated closed files are eligible.
fn prune(dir:&File,keep:usize)->io::Result<()>{
    if unsafe{libc::flock(dir.as_raw_fd(),libc::LOCK_EX|libc::LOCK_NB)}!=0{
        let e=io::Error::last_os_error();if e.kind()==io::ErrorKind::WouldBlock{return Ok(())}return Err(e)
    }
    let _guard=DirectoryLock(dir);
    let mut files=Vec::new();
    for (i,entry) in std::fs::read_dir(format!("/proc/self/fd/{}",dir.as_raw_fd()))?.enumerate(){
        if i>=4096{return Err(io::Error::other("logging retention scan limit"))}
        let entry=entry?;let name=entry.file_name();let Some(name)=name.to_str()else{continue};
        let Some(stem)=name.strip_prefix("access-").and_then(|v|v.strip_suffix(".jsonl"))else{continue};
        let parts:Vec<_>=stem.split('-').collect();
        if parts.len()!=3||parts[0].is_empty()||!parts[0].bytes().all(|b|b.is_ascii_digit())||parts[1].len()!=32||
            !parts[1].bytes().all(|b|b.is_ascii_digit()||matches!(b,b'a'..=b'f'))||parts[2].is_empty()||!parts[2].bytes().all(|b|b.is_ascii_digit()){continue}
        let m=match std::fs::symlink_metadata(entry.path()){Ok(m)=>m,Err(e) if e.kind()==io::ErrorKind::NotFound=>continue,Err(e)=>return Err(e)};
        if m.is_file()&&m.uid()==unsafe{libc::geteuid()}&&m.nlink()==1&&m.mode()&0o077==0{
            files.push((m.mtime(),m.mtime_nsec(),name.to_owned()));
        }
    }
    files.sort_unstable_by(|a,b|b.cmp(a));
    let mut closed=0usize;
    for (_,_,name) in files{
        let c=CString::new(name.as_str()).unwrap();
        let fd=unsafe{libc::openat(dir.as_raw_fd(),c.as_ptr(),libc::O_RDONLY|libc::O_NONBLOCK|libc::O_CLOEXEC|libc::O_NOFOLLOW)};
        if fd<0{continue}
        let file=unsafe{File::from_raw_fd(fd)};let m=file.metadata()?;
        if !m.is_file()||m.uid()!=unsafe{libc::geteuid()}||m.nlink()!=1||m.mode()&0o077!=0{continue}
        if unsafe{libc::flock(file.as_raw_fd(),libc::LOCK_EX|libc::LOCK_NB)}!=0{continue}
        closed+=1;
        if closed>keep{
            match remove(dir,&name){Ok(())=>{},Err(e) if e.kind()==io::ErrorKind::NotFound=>{},Err(e)=>return Err(e)}
        }
    }
    Ok(())
}
pub fn start(settings:Settings)->io::Result<(Arc<Log>,Option<thread::JoinHandle<()>>,Option<crate::metrics::Endpoint>)>{
    use std::os::unix::fs::OpenOptionsExt;
    let dir=std::fs::OpenOptions::new().read(true).custom_flags(libc::O_DIRECTORY|libc::O_NOFOLLOW|libc::O_CLOEXEC).open(&settings.directory)?;
    let meta=dir.metadata()?;
    if meta.uid()!=unsafe{libc::geteuid()}||meta.mode()&0o077!=0{return Err(io::Error::other("unsafe logging directory"))}
    let mut random=[0u8;16];getrandom::getrandom(&mut random).map_err(|_|io::Error::other("request ID entropy unavailable"))?;
    let prefix=random.iter().map(|b|format!("{b:02x}")).collect::<String>();
    let stem=format!("access-{}-{prefix}",std::process::id());
    let endpoint=if settings.metrics{Some(crate::metrics::Endpoint::bind(settings.directory.join(format!("m-{}-{}.sock",std::process::id(),&prefix[..12])))?)}else{None};
    let counters=Arc::new(Counters::default());let counts=counters.clone();
    if !settings.access_log{
        return Ok((Arc::new(Log{tx:None,counters,prefix,seq:AtomicU64::new(0),slow_ms:settings.slow_ms,redact_php_diagnostics:settings.redact_php_diagnostics}),None,endpoint))
    }
    let first=format!("{stem}-0.jsonl");let file=open_new(&dir,&first)?;
    prune(&dir,settings.history)?;
    let (tx,rx)=crossbeam_channel::bounded::<Event>(settings.queue);
    let log=Arc::new(Log{tx:Some(tx),counters,prefix,seq:AtomicU64::new(0),slow_ms:settings.slow_ms,redact_php_diagnostics:settings.redact_php_diagnostics});
    let writer=thread::Builder::new().name("tensekai-access-log".into()).spawn(move||{
        let mut file=file;let mut size=0u64;let mut index=0u64;let mut names=VecDeque::from([first]);
        let mut failed=false;
        for record in rx{
            if failed{counts.dropped.fetch_add(1,Relaxed);continue}
            let result=(||->io::Result<()>{
                let mut line=serde_json::to_vec(&record).map_err(io::Error::other)?;line.push(b'\n');
                if size+line.len() as u64>settings.max_bytes{
                    // Delete oldest before allocating a new file so retention
                    // stays bounded within this process generation.
                    if names.len()>=settings.keep{
                        if let Some(old)=names.pop_front(){match remove(&dir,&old){Ok(())=>{},Err(e) if e.kind()==io::ErrorKind::NotFound=>{},Err(e)=>return Err(e)}}
                    }
                    index=index.checked_add(1).ok_or_else(||io::Error::other("log rotation exhausted"))?;
                    let name=format!("{stem}-{index}.jsonl");
                    let next=open_new(&dir,&name)?;file=next;size=0;names.push_back(name);
                    prune(&dir,settings.history)?;
                }
                file.write_all(&line)?;size+=line.len() as u64;Ok(())
            })();
            if result.is_err(){
                counts.write_errors.fetch_add(1,Relaxed);counts.dropped.fetch_add(1,Relaxed);
                // Fail logging closed on persistent disk errors, not HTTP.
                failed=true;eprintln!("TENSEKAI_ACCESS_LOG_DISABLED write or rotation failed");
            }
        }
    })?;
    log.runtime("worker_started",None);
    Ok((log,Some(writer),endpoint))
}
#[derive(Clone)]
pub struct Context{pub id:Arc<str>,effective:Arc<Mutex<Option<IpAddr>>>}
impl Context{
    pub fn effective(&self,ip:IpAddr){if let Ok(mut v)=self.effective.lock(){*v=Some(ip)}}
}
struct Observation{log:Arc<Log>,context:Context,started:Instant,method:&'static str,peer:IpAddr,tls:bool,status:Option<u16>,bytes:u64,outcome:&'static str}
impl Observation{
    fn finish(&mut self,outcome:&'static str){self.outcome=outcome}
}
impl Drop for Observation{
    fn drop(&mut self){
        let c=&self.log.counters;
        c.active.fetch_sub(1,Relaxed);c.finished.fetch_add(1,Relaxed);c.bytes.fetch_add(self.bytes,Relaxed);
        if self.outcome=="cancelled"{c.cancelled.fetch_add(1,Relaxed);}
        if self.outcome=="body_error"{c.body_errors.fetch_add(1,Relaxed);}
        if let Some(status)=self.status{
            let count=match status/100{2=>Some(&c.status_2xx),3=>Some(&c.status_3xx),4=>Some(&c.status_4xx),5=>Some(&c.status_5xx),_=>None};
            if let Some(count)=count{count.fetch_add(1,Relaxed);}
        }
        let elapsed=self.started.elapsed();
        let us=elapsed.as_micros().min(u64::MAX as u128) as u64;
        c.duration_us.fetch_add(us,Relaxed);
        let bucket=crate::metrics::BUCKETS.iter().position(|b|us<=*b).unwrap_or(crate::metrics::BUCKETS.len());
        c.duration_buckets[bucket].fetch_add(1,Relaxed);
        if self.log.slow_ms!=0&&elapsed.as_millis()>=self.log.slow_ms as u128{c.slow.fetch_add(1,Relaxed);}
        if self.log.tx.is_none(){return}
        let record=Record{ts_unix_ms:now_ms(),request_id:self.context.id.to_string(),method:self.method,peer_ip:self.peer,
            effective_ip:self.context.effective.lock().ok().and_then(|v|*v),transport:if self.tls{"https"}else{"http"},
            status:self.status,body_bytes:self.bytes,duration_us:elapsed.as_micros().min(u64::MAX as u128) as u64,
            outcome:self.outcome,slow:self.log.slow_ms!=0&&elapsed.as_millis()>=self.log.slow_ms as u128};
        self.log.enqueue(Event::Access(record));
    }
}
pub struct Pending(Observation);
impl Log{
    fn enqueue(&self,event:Event){if let Some(tx)=&self.tx{if tx.try_send(event).is_err(){self.counters.dropped.fetch_add(1,Relaxed);}}}
    pub fn runtime(&self,event:&'static str,id:Option<&str>){
        if event=="php_execution_failed"||event=="persistent_generation_unavailable"{self.counters.runtime_failures.fetch_add(1,Relaxed);}
        if self.tx.is_some(){self.enqueue(Event::Runtime(RuntimeEvent{ts_unix_ms:now_ms(),kind:"runtime",event,request_id:id.map(str::to_owned),count:1}));}
    }
    pub fn diagnostic_mode(&self)->i32{if self.redact_php_diagnostics{2}else{1}}
    pub fn php_diagnostics(&self,id:&str,count:u64){
        self.counters.php_diagnostics.fetch_add(count,Relaxed);
        if self.tx.is_some(){self.enqueue(Event::Runtime(RuntimeEvent{ts_unix_ms:now_ms(),kind:"runtime",event:"php_diagnostic",request_id:Some(id.to_owned()),count}));}
    }
    pub fn begin(self:&Arc<Self>,req:&mut Request,peer:IpAddr,tls:bool)->Pending{
        let id:Arc<str>=format!("{}-{:016x}",self.prefix,self.seq.fetch_add(1,Relaxed)).into();
        let context=Context{id,effective:Arc::new(Mutex::new(None))};
        req.headers_mut().remove("x-request-id");
        req.extensions_mut().insert(context.clone());
        self.counters.started.fetch_add(1,Relaxed);self.counters.active.fetch_add(1,Relaxed);
        let method=match req.method().as_str(){"GET"=>"GET","HEAD"=>"HEAD","POST"=>"POST","PUT"=>"PUT","PATCH"=>"PATCH","DELETE"=>"DELETE","OPTIONS"=>"OPTIONS","CONNECT"=>"CONNECT","TRACE"=>"TRACE",_=>"OTHER"};
        Pending(Observation{log:self.clone(),context,started:Instant::now(),method,peer,tls,status:None,bytes:0,outcome:"cancelled"})
    }
}
impl Pending{
    pub fn response(mut self,mut response:Response<Body>)->Response<Body>{
        self.0.status=Some(response.status().as_u16());
        response.headers_mut().insert("x-request-id",HeaderValue::from_str(&self.0.context.id).expect("generated ASCII ID"));
        if self.0.method=="HEAD"||matches!(response.status().as_u16(),100..=199|204|304)||response.body().is_end_stream(){self.0.finish("complete");return response}
        let (parts,body)=response.into_parts();
        Response::from_parts(parts,Body::new(ObservedBody{inner:body,observation:Some(self.0)}))
    }
}
struct ObservedBody{inner:Body,observation:Option<Observation>}
impl HttpBody for ObservedBody{
    type Data=Bytes;type Error=axum::Error;
    fn poll_frame(self:Pin<&mut Self>,cx:&mut TaskContext<'_>)->Poll<Option<Result<Frame<Bytes>,Self::Error>>>{
        let this=self.get_mut();let result=Pin::new(&mut this.inner).poll_frame(cx);
        if let Some(obs)=&mut this.observation{
            match &result{
                Poll::Ready(Some(Ok(frame)))=>{if let Some(data)=frame.data_ref(){obs.bytes=obs.bytes.saturating_add(data.len() as u64)}if this.inner.is_end_stream(){obs.finish("complete");this.observation.take();}},
                Poll::Ready(Some(Err(_)))=>{obs.finish("body_error");this.observation.take();},
                Poll::Ready(None)=>{obs.finish("complete");this.observation.take();},
                Poll::Pending=>{}
            }
        }
        result
    }
    fn is_end_stream(&self)->bool{self.inner.is_end_stream()}
    fn size_hint(&self)->SizeHint{self.inner.size_hint()}
}

#[cfg(test)]
mod tests{
    use super::*;
    #[test]fn bounded_queue(){
        let (tx,rx)=crossbeam_channel::bounded(1);
        let log=Log{tx:Some(tx),counters:Arc::new(Counters::default()),prefix:"test".into(),seq:AtomicU64::new(0),slow_ms:0,redact_php_diagnostics:true};
        log.runtime("worker_started",None);log.runtime("worker_stopped",None);
        assert_eq!(rx.len(),1);assert_eq!(log.counters.dropped.load(Relaxed),1);
    }
    #[tokio::test]async fn completion_and_cancellation(){
        let log=Arc::new(Log{tx:None,counters:Arc::new(Counters::default()),prefix:"test".into(),seq:AtomicU64::new(0),slow_ms:0,redact_php_diagnostics:true});
        let peer="127.0.0.1".parse().unwrap();
        let mut req=Request::new(Body::empty());
        drop(log.begin(&mut req,peer,false));
        assert_eq!(log.counters.cancelled.load(Relaxed),1);
        let response=log.begin(&mut req,peer,false).response(Response::new(Body::from("hello")));
        assert_eq!(axum::body::to_bytes(response.into_body(),64).await.unwrap().as_ref(),b"hello");
        assert_eq!(log.counters.bytes.load(Relaxed),5);
        let response=log.begin(&mut req,peer,false).response(Response::new(Body::from("not sent")));
        drop(response);
        assert_eq!(log.counters.cancelled.load(Relaxed),2);
        *req.method_mut()=axum::http::Method::HEAD;
        drop(log.begin(&mut req,peer,false).response(Response::new(Body::from("not sent"))));
        assert_eq!(log.counters.cancelled.load(Relaxed),2);
        assert_eq!(log.counters.active.load(Relaxed),0);
        assert_eq!(log.counters.finished.load(Relaxed),4);
        assert_eq!(log.counters.bytes.load(Relaxed),5);
    }
    #[test]fn rotate_bounded(){
        use std::os::unix::fs::PermissionsExt;
        let path=std::env::temp_dir().join(format!("tensekai-log-unit-{}-{}",std::process::id(),now_ms()));
        std::fs::create_dir(&path).unwrap();
        std::fs::set_permissions(&path,std::fs::Permissions::from_mode(0o700)).unwrap();
        let (log,writer,_)=start(Settings{directory:path.clone(),queue:64,max_bytes:256,keep:2,slow_ms:0,metrics:false,access_log:true,history:16,redact_php_diagnostics:true}).unwrap();
        for _ in 0..12{log.runtime("php_execution_failed",Some("test-request"));}
        drop(log);writer.unwrap().join().unwrap();
        let entries=std::fs::read_dir(&path).unwrap().map(|e|e.unwrap()).collect::<Vec<_>>();
        assert_eq!(entries.len(),2);
        for e in entries{assert!(e.metadata().unwrap().len()<=256);}
        std::fs::remove_dir_all(path).unwrap();
    }
}
