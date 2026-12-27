//! Per-application children inside one satellite. One existing runtime
//! process per admitted Isekai entrypoint, not a request process or pool.
use crate::{app_ipc,admitted_body,plain,App,Job,Reply,MAX_REQUEST};
use axum::{body::{to_bytes,Body,Bytes},http::{header,HeaderName,HeaderValue,Response,StatusCode}};
use std::{borrow::Cow,collections::HashMap,ffi::OsString,fs,io,os::{fd::AsRawFd,unix::{fs::{DirBuilderExt,OpenOptionsExt},net::UnixDatagram,process::CommandExt}},path::{Path,PathBuf},process::{Child,Command,Stdio},sync::{Arc,Mutex,RwLock,atomic::{AtomicBool,Ordering}},thread,time::{Duration,Instant}};
use futures_util::StreamExt;
use tokio::{io::AsyncReadExt,sync::{oneshot,Semaphore},task::JoinSet,time::timeout};
const READY:&[u8]=b"TENSEKAI-APP-IPC/2 READY";
const START_LIMIT:Duration=Duration::from_secs(90);
const REQUEST_LIMIT:Duration=Duration::from_secs(60);
const MAX_CHILDREN:usize=32;
// A child receives the actual application configuration and its own private
// IPC descriptor, not the parent's Kami/TLS readiness or broker descriptors.
// The parent already authenticates its runtime version and public transport;
// child startup still independently admits the official Composer snapshot.
pub(crate) fn child_env_allowed(k:&str)->bool{
    !["TENSEKAI_PUBLIC_","TENSEKAI_HANDOFF_","TENSEKAI_SNAPSHOT_","TENSEKAI_MANAGED_",
       "TENSEKAI_DEPLOY_","TENSEKAI_CI_","TENSEI_","TENSEKAI_PROBE_","TENSEKAI_EXPERIMENTAL_",
       "TENSEKAI_CORE_","TENSEKAI_HTTP_K128","TENSEKAI_DUAL_"].iter().any(|prefix|k.starts_with(*prefix))
    &&!matches!(k,"TENSEKAI_RUNTIME_MODE"|"TENSEKAI_REQUIRE_K128_DEPLOY"|"TENSEKAI_EXPECTED_PHP_VERSION"|
        "TENSEKAI_VERIFY_LOCKED_INI"|"TENSEKAI_INITIAL_TLS_PENDING"|"TENSEKAI_QUIC_RELAY_FD"|
        "TENSEKAI_DOWNLOAD_BROKER_FD"|"TENSEKAI_MADOSHO_RULES_STATE_FD")
}
#[cfg(test)]
mod child_environment_tests{
    #[test]
    fn parent_authority_is_not_inherited(){
        for k in ["TENSEKAI_EXPECTED_PHP_VERSION","TENSEKAI_VERIFY_LOCKED_INI","TENSEKAI_DUAL_HTTP_HANDOFF",
            "TENSEKAI_REQUIRE_K128_DEPLOY","TENSEKAI_HANDOFF_READY_ACK","TENSEKAI_MANAGED_CLI_FD",
            "TENSEKAI_INITIAL_TLS_PENDING","TENSEKAI_QUIC_RELAY_FD","TENSEKAI_DOWNLOAD_BROKER_FD",
            "TENSEKAI_MADOSHO_RULES_STATE_FD"]{
            assert!(!super::child_env_allowed(k),"{k}");
        }
        for k in ["TENSEKAI_MYSQL_POOL_1_USER","TENSEKAI_PG_POOL_1_DSN","APP_ENV"]{
            assert!(super::child_env_allowed(k),"{k}");
        }
    }
}
fn invalid(message:&'static str)->io::Error{io::Error::new(io::ErrorKind::InvalidData,message)}
pub(crate) struct Spec{pub script:String,pub config:String}
struct Directory(PathBuf);
impl Drop for Directory{fn drop(&mut self){let _=fs::remove_dir_all(&self.0);}}
fn directory()->io::Result<Directory>{
    let mut rng=[0u8;16];getrandom::getrandom(&mut rng).map_err(|_|invalid("app fleet randomness"))?;
    let name=rng.iter().map(|b|format!("{b:02x}")).collect::<String>();
    let path=Path::new("/tmp").join(format!("tensekai-apps-{name}"));
    fs::DirBuilder::new().mode(0o700).create(&path)?;
    Ok(Directory(path))
}
fn terminate(child:&mut Child){
    if matches!(child.try_wait(),Ok(None)){
        unsafe{libc::kill(child.id() as i32,libc::SIGTERM);}
        let deadline=Instant::now()+Duration::from_secs(15);
        while matches!(child.try_wait(),Ok(None))&&Instant::now()<deadline{thread::sleep(Duration::from_millis(25))}
        if matches!(child.try_wait(),Ok(None)){let _=child.kill();let _=child.wait();}
    }
}
pub(crate) struct Worker{
    script:String,config:PathBuf,exe:PathBuf,env:Vec<(OsString,OsString)>,
    channel:RwLock<Option<Arc<UnixDatagram>>>,
    child:Mutex<Option<Child>>,
    stop:AtomicBool,
}
impl Worker{
    fn launch(&self)->io::Result<()>{
        let (control,inherited)=UnixDatagram::pair()?;
        control.set_read_timeout(Some(Duration::from_millis(250)))?;
        let fd=inherited.as_raw_fd();let parent=std::process::id() as i32;
        let mut cmd=Command::new(&self.exe);
        cmd.arg("--app-ipc-fd").arg(fd.to_string()).arg("--config").arg(&self.config)
            .env_clear().envs(self.env.iter().map(|(k,v)|(k,v)))
            .stdin(Stdio::null()).stdout(Stdio::inherit()).stderr(Stdio::inherit());
        unsafe{cmd.pre_exec(move||{
            if libc::fcntl(fd,libc::F_SETFD,0)<0{return Err(io::Error::last_os_error())}
            if libc::prctl(libc::PR_SET_PDEATHSIG,libc::SIGTERM,0,0,0)!=0{return Err(io::Error::last_os_error())}
            if libc::getppid()!=parent{return Err(io::Error::from_raw_os_error(libc::ESRCH))}
            Ok(())
        });}
        let mut child=cmd.spawn()?;drop(inherited);
        let deadline=Instant::now()+START_LIMIT;let mut ack=[0u8;64];
        let ready=loop{
            if self.stop.load(Ordering::Acquire)||Instant::now()>deadline{break false}
            match child.try_wait(){Ok(None)=>{},_=>break false}
            match control.recv(&mut ack){
                Ok(n)=>break &ack[..n]==READY,
                Err(e)if matches!(e.kind(),io::ErrorKind::WouldBlock|io::ErrorKind::TimedOut|io::ErrorKind::Interrupted)=>{},
                Err(_)=>break false,
            }
        };
        if !ready{terminate(&mut child);return Err(invalid("isolated app did not become ready"))}
        if let Err(e)=control.set_read_timeout(None).and_then(|_|control.set_nonblocking(true)){terminate(&mut child);return Err(e)}
        let pid=child.id();
        *self.child.lock().map_err(|_|invalid("app process lock poisoned"))?=Some(child);
        *self.channel.write().map_err(|_|invalid("app channel lock poisoned"))?=Some(Arc::new(control));
        println!("TENSEKAI_INTERNAL_APP_READY entrypoint={} pid={}",self.script,pid);
        Ok(())
    }
    fn monitor(&self){
        let mut attempts=0usize;let mut since=Instant::now();
        while !self.stop.load(Ordering::Acquire){
            thread::sleep(Duration::from_millis(100));
            let exited=match self.child.lock(){
                Ok(mut slot)=>match slot.as_mut(){
                    Some(c)=>match c.try_wait(){Ok(None)=>{if since.elapsed()>Duration::from_secs(30){attempts=0}false},_=>{slot.take();true}},
                    None=>true,
                },
                Err(_)=>break,
            };
            if !exited{continue}
            if let Ok(mut ch)=self.channel.write(){*ch=None;}else{break}
            if attempts>=5{continue}
            attempts+=1;
            if self.stop.load(Ordering::Acquire){break}
            match self.launch(){
                Ok(())=>{since=Instant::now();println!("TENSEKAI_INTERNAL_APP_RESTART entrypoint={} attempt={}",self.script,attempts)},
                Err(_)=>eprintln!("TENSEKAI_INTERNAL_APP_RESTART_FAILED entrypoint={} attempt={}",self.script,attempts),
            }
        }
    }
    async fn execute(&self,job:&Job)->io::Result<Reply>{
        let control=self.channel.read().map_err(|_|invalid("app channel lock poisoned"))?.clone()
            .ok_or_else(||io::Error::new(io::ErrorKind::NotConnected,"isolated app not ready"))?;
        // No retry here: after frame publication the application may have
        // executed user code, even if it disconnects before a response.
        let mut stream=app_ipc::connect(&control)?;
        let meta=app_ipc::RequestMeta{script:job.script.name.clone(),method:job.method.clone(),
            uri:job.uri.clone(),query:job.query.clone(),content_type:job.content_type.clone(),
            cookie:job.cookie.clone(),authorization:job.authorization.clone(),
            vars:job.vars.iter().map(|(k,v)|(k.to_string(),v.clone())).collect(),proto_num:job.proto_num};
        app_ipc::send_request(&mut stream,&meta,&job.body).await?;
        let (meta,body)=timeout(REQUEST_LIMIT,app_ipc::receive_response(&mut stream)).await.map_err(|_|io::Error::new(io::ErrorKind::TimedOut,"isolated app timed out"))??;
        let body=if meta.streaming{
            let permit=job._admission.clone();
            let stream=futures_util::stream::unfold((stream,permit,0usize,Instant::now(),false),|(mut stream,permit,total,start,done)|async move{
                if done{return None}
                let result=if start.elapsed()>Duration::from_secs(120){Err(invalid("stream duration exceeded"))}else{match timeout(REQUEST_LIMIT,app_ipc::read_stream_chunk(&mut stream)).await{Ok(r)=>r,Err(_)=>Err(invalid("stream timeout"))}};
                match result{
                    Ok(Some(b)) if total.checked_add(b.len()).is_some_and(|n|n<=crate::isekai_stream::MAX_TOTAL)=>{
                        let n=total+b.len();let data=crate::isekai_stream::admitted_bytes(b,permit.clone());Some((Ok::<_,io::Error>(data),(stream,permit,n,start,false)))
                    },
                    Ok(None)=>None,
                    _=>Some((Err(invalid("isolated app stream interrupted")),(stream,permit,total,start,true))),
                }
            });Body::from_stream(stream)
        }else{admitted_body(body,job._admission.clone())};
        let mut res=Response::new(body);
        *res.status_mut()=StatusCode::from_u16(meta.status).map_err(io::Error::other)?;
        for (name,value) in meta.headers{
            let name=HeaderName::from_bytes(name.as_bytes()).map_err(io::Error::other)?;
            if crate::hop_by_hop(name.as_str()){continue}
            res.headers_mut().append(name,HeaderValue::from_bytes(&value).map_err(io::Error::other)?);
        }
        Ok(crate::finish_response_headers(res))
    }
    pub(crate) async fn dispatch(self:Arc<Self>,mut job:Job){
        let Some(mut response)=job.reply.take()else{return};
        let result=tokio::select!{
            _=response.closed()=>return,
            r=self.execute(&job)=>r,
        };
        let reply=match result{
            Ok(r)=>r,
            Err(e) if e.kind()==io::ErrorKind::NotConnected=>plain(StatusCode::SERVICE_UNAVAILABLE,"Isolated application reloading"),
            Err(e) if e.kind()==io::ErrorKind::TimedOut=>plain(StatusCode::GATEWAY_TIMEOUT,"Isolated application timed out"),
            Err(_)=>plain(StatusCode::BAD_GATEWAY,"Isolated application stopped"),
        };
        let _=response.send(reply);
    }
}
impl Drop for Worker{
    fn drop(&mut self){
        self.stop.store(true,Ordering::Release);
        if let Ok(child)=self.child.get_mut(){if let Some(c)=child.as_mut(){terminate(c);}}
    }
}
pub(crate) struct Fleet{
    workers:HashMap<String,Arc<Worker>>,
    monitors:Vec<thread::JoinHandle<()>>,
    _dir:Directory,
}
impl Fleet{
    pub(crate) fn start(specs:Vec<Spec>,exe:PathBuf,env:Vec<(OsString,OsString)>,strict:bool)->io::Result<Self>{
        if specs.is_empty()||specs.len()>MAX_CHILDREN||strict&&specs.len()!=1{return Err(invalid("invalid isolated app count"))}
        let mut seen=std::collections::HashSet::new();if specs.iter().any(|s|!seen.insert(s.script.as_str())){return Err(invalid("duplicate isolated app script"))}
        let dir=directory()?;
        let mut fleet=Self{workers:HashMap::new(),monitors:vec![],_dir:dir};
        for (i,spec) in specs.into_iter().enumerate(){
            let config=fleet._dir.0.join(format!("app-{i}.toml"));
            use std::io::Write;
            fs::OpenOptions::new().write(true).create_new(true).mode(0o600).open(&config)?.write_all(spec.config.as_bytes())?;
            let worker=Arc::new(Worker{script:spec.script.clone(),config,exe:exe.clone(),env:env.clone(),
                channel:RwLock::new(None),child:Mutex::new(None),stop:AtomicBool::new(false)});
            if let Err(e)=worker.launch(){
                eprintln!("TENSEKAI_INTERNAL_APP_INITIAL_FAILED entrypoint={} {e}",worker.script);
                if strict{return Err(e)}
            }
            let monitor=worker.clone();
            fleet.monitors.push(thread::Builder::new().name("tensekai-app-supervisor".into()).spawn(move||monitor.monitor())?);
            if fleet.workers.insert(spec.script,worker).is_some(){return Err(invalid("duplicate isolated app script"))}
        }
        Ok(fleet)
    }
    pub(crate) fn get(&self,script:&str)->Option<Arc<Worker>>{self.workers.get(script).cloned()}
}
impl Drop for Fleet{
    fn drop(&mut self){
        for worker in self.workers.values(){worker.stop.store(true,Ordering::Release);}
        for monitor in self.monitors.drain(..){let _=monitor.join();}
        for worker in self.workers.values(){
            if let Ok(mut channel)=worker.channel.write(){*channel=None}
            if let Ok(mut child)=worker.child.lock(){if let Some(c)=child.as_mut(){terminate(c)}child.take();}
        }
    }
}
async fn send_plain(stream:&mut tokio::net::UnixStream,status:u16,body:&'static [u8]){
    let _=app_ipc::send_response(stream,&app_ipc::ResponseMeta{status,headers:vec![],streaming:false},body).await;
}
async fn serve_job(mut stream:tokio::net::UnixStream,app:Arc<App>){
    let Some(script)=app.scripts.values().next().cloned()else{return};
    let Ok((meta,body))=app_ipc::receive_request(&mut stream,&script.name).await else{return};
    let Ok(permit)=app.admission.clone().try_acquire_owned()else{send_plain(&mut stream,503,b"App admission limit reached").await;return};
    let (tx,rx)=oneshot::channel();
    let job=Job{cache:None,telemetry:None,method:meta.method,uri:meta.uri,query:meta.query,content_type:meta.content_type,
        cookie:meta.cookie,authorization:meta.authorization,body:Bytes::from(body),
        vars:meta.vars.into_iter().map(|(k,v)|(Cow::Owned(k),v)).collect(),proto_num:meta.proto_num,
        script,queued_at:app.profile.then(Instant::now),reply:Some(tx),_admission:Arc::new(permit)};
    if app.tx.try_send(job).is_err(){send_plain(&mut stream,503,b"App PHP queue full").await;return}
    if let Some(w)=&app.probe_wake{w.notify();}
    let result=tokio::select!{
        _=stream.read_u8()=>return, // peer hung up or tried to send another request
        reply=timeout(REQUEST_LIMIT,rx)=>reply,
    };
    let Ok(Ok(reply))=result else{send_plain(&mut stream,502,b"App request stopped").await;return};
    let status=reply.status().as_u16();
    let headers=reply.headers().iter().map(|(k,v)|(k.as_str().to_owned(),v.as_bytes().to_vec())).collect();
    if reply.extensions().get::<crate::isekai_stream::LiveStream>().is_some(){
        if !matches!(timeout(Duration::from_secs(5),app_ipc::send_response(&mut stream,&app_ipc::ResponseMeta{status,headers,streaming:true},&[])).await,Ok(Ok(()))){return}
        let mut body=reply.into_body().into_data_stream();
        let started=Instant::now();let mut total=0usize;
        loop{
            if started.elapsed()>Duration::from_secs(120){return}
            let item=tokio::select!{_=stream.read_u8()=>return,item=timeout(REQUEST_LIMIT,body.next())=>item};
            match item{
                Ok(Some(Ok(data)))=>{
                    let Some(n)=total.checked_add(data.len()).filter(|n|*n<=crate::isekai_stream::MAX_TOTAL)else{return};total=n;
                    for chunk in data.chunks(crate::isekai_stream::CHUNK){
                        if !matches!(timeout(Duration::from_secs(5),app_ipc::write_stream_chunk(&mut stream,chunk)).await,Ok(Ok(()))){return}
                    }
                },
                Ok(None)=>{let _=timeout(Duration::from_secs(5),app_ipc::write_stream_chunk(&mut stream,&[])).await;return},
                _=>return,
            }
        }
    }
    let Ok(body)=to_bytes(reply.into_body(),MAX_REQUEST).await else{send_plain(&mut stream,502,b"App response too large").await;return};
    let _=app_ipc::send_response(&mut stream,&app_ipc::ResponseMeta{status,headers,streaming:false},&body).await;
}
pub(crate) async fn serve(control:UnixDatagram,app:Arc<App>,stop:impl std::future::Future<Output=()>)->io::Result<()>{
    if app.scripts.len()!=1{return Err(invalid("internal owner requires exactly one approved script"))}
    let ack=control.try_clone()?;
    let incoming=app_ipc::Incoming::new(control)?;
    if ack.send(READY)?!=READY.len(){return Err(invalid("short app readiness acknowledgement"))}
    drop(ack);
    let slots=Arc::new(Semaphore::new(app.admission.available_permits()));
    let mut tasks=JoinSet::new();tokio::pin!(stop);
    loop{
        tokio::select!{
            biased;
            _=&mut stop=>break,
            _=tasks.join_next(),if !tasks.is_empty()=>{},
            accepted=incoming.accept()=>{
                let stream=accepted?;
                if let Ok(permit)=slots.clone().try_acquire_owned(){
                    let app=app.clone();tasks.spawn(async move{let _permit=permit;serve_job(stream,app).await;});
                }
            }
        }
    }
    if timeout(REQUEST_LIMIT,async{while tasks.join_next().await.is_some(){}}).await.is_err(){tasks.abort_all();while tasks.join_next().await.is_some(){}}
    Ok(())
}
