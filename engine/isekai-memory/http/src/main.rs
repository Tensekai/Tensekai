//! Same-process trusted Symfony fixture; no Zend pointers cross the queue.
use axum::{body::{Body,to_bytes},extract::{Request,State},http::{HeaderMap,HeaderName,HeaderValue,StatusCode},response::Response,Router};
use std::{ffi::{CString,c_char},sync::{Arc,mpsc,atomic::{AtomicU64,Ordering}},time::{Duration,Instant},collections::BTreeMap};
use tokio::sync::{Semaphore,OwnedSemaphorePermit,oneshot};
#[path="../../../../src/shutdown.rs"]
mod shutdown;
#[path="../../../../src/fixture_readiness.rs"]
#[allow(dead_code)]
mod fixture_readiness;
#[path="../../../../src/wordpress_early_http.rs"]
mod wordpress_early_http;
const CAP:usize=128;
#[repr(C)]
#[derive(Clone,Copy)]
struct Span {ptr:*const u8,len:usize}
impl Span {fn of(x:&[u8])->Self{Self{ptr:x.as_ptr(),len:x.len()}}}
#[repr(C)]
struct Header {name:Span,value:Span}
#[repr(C)]
struct Reply {body:*mut u8,headers:*mut u8,body_cap:usize,header_cap:usize,body_len:usize,header_len:usize,status:i32}
extern "C" {
    fn tensei_global_init(ini:*const c_char)->i32;
    fn tensei_global_end();
    fn tensei_owner_init(owner:u32)->i32;
    fn tensei_owner_verified_fixture_ready()->i32;
    fn tensei_owner_end();
    fn tensei_log_rust_window(owner:u32,window:u32,metrics:*const u64);
    fn tensei_http_request(method:Span,uri:Span,body:Span,headers:*const Header,n:usize,out:*mut Reply,window:u32)->i32;
}
struct Job {method:String,uri:String,headers:HeaderMap,body:Vec<u8>,reply:oneshot::Sender<Response>,_permit:OwnedSemaphorePermit,window:u32,arrived:Instant,enqueued:Instant}
#[derive(Default)]
struct WindowIngress{accepted:AtomicU64,rejected:AtomicU64,received:AtomicU64,timeout:AtomicU64,closed:AtomicU64}
#[derive(Clone)]
struct App{tx:crossbeam_channel::Sender<Job>,admission:Arc<Semaphore>,ingress:Arc<[WindowIngress;64]>,verified_mount:Option<VerifiedMount>}
#[derive(Clone,Copy)]
enum VerifiedMount { Literal, WordPressEarly }
impl VerifiedMount {
    fn admits(self,req:&Request)->bool {
        match self{
            Self::Literal=>req.method()==axum::http::Method::POST&&req.uri().path()=="/probe/"&&req.uri().query().is_none(),
            Self::WordPressEarly=>{
                if req.uri().path()!="/__sandbox/frontend"{return false}
                let headers=req.headers();
                let needs_classic=["cookie","authorization","x-wp-nonce","range","if-none-match","if-modified-since","transfer-encoding"]
                    .iter().any(|key|headers.contains_key(*key))
                    ||headers.get_all("content-length").iter().any(|v|v.as_bytes()!=b"0");
                wordpress_early_http::eligible(req.method().as_str(),"/",req.uri().query(),needs_classic)
            },
        }
    }
}
fn plain(code:StatusCode,s:&'static str)->Response{Response::builder().status(code).body(Body::from(s)).unwrap()}
async fn route(State(app):State<App>,req:Request)->Response{
    let arrived=Instant::now();
    if req.uri().path()=="/__tensei_drain"&&req.method()==axum::http::Method::GET{
        // Laboratory control plane only. Driver stops issuing requests first.
        return match tokio::time::timeout(Duration::from_secs(30),app.admission.clone().acquire_many_owned(CAP as u32)).await{
            Ok(Ok(_all))=>plain(StatusCode::OK,"drained"),
            _=>plain(StatusCode::GATEWAY_TIMEOUT,"drain")
        };
    }
    // The strict laboratory worker owns one mounted fixture. A similarly
    // named route, alternate method or user-provided header is not evidence.
    if app.verified_mount.is_some_and(|mount|!mount.admits(&req)){
        return plain(StatusCode::NOT_FOUND,"unqualified fixture route");
    }
    let (mut parts,body)=req.into_parts();
    // CI telemetry only; never pass the marker to PHP.
    let window=match parts.headers.remove("x-tensei-window") {None=>0,Some(h)=>match h.to_str().ok().and_then(|s|s.parse::<u32>().ok()){Some(x) if x<64=>x,_=>return plain(StatusCode::BAD_REQUEST,"window")}};
    let metric=&app.ingress[window as usize];
    let permit=match app.admission.clone().try_acquire_owned(){Ok(p)=>p,Err(_)=>{metric.rejected.fetch_add(1,Ordering::Relaxed);return plain(StatusCode::SERVICE_UNAVAILABLE,"admission")}};
    let uri=parts.uri.path_and_query().map(|x|x.as_str()).unwrap_or("/").to_owned();
    if !(uri.starts_with("/probe")||uri.starts_with("/__sandbox/")||uri=="/__jit"){return plain(StatusCode::NOT_FOUND,"CI fixture only")}
    let body=match tokio::time::timeout(Duration::from_secs(5),to_bytes(body,65536)).await{
        Ok(Ok(b))=>b.to_vec(),_=>return plain(StatusCode::BAD_REQUEST,"body")};
    let (reply,rx)=oneshot::channel();
    let job=Job{method:parts.method.as_str().to_owned(),uri,headers:parts.headers,body,reply,_permit:permit,window,arrived,enqueued:Instant::now()};
    if app.tx.try_send(job).is_err(){metric.rejected.fetch_add(1,Ordering::Relaxed);return plain(StatusCode::SERVICE_UNAVAILABLE,"owner unavailable")}
    metric.accepted.fetch_add(1,Ordering::Relaxed);
    // Cancellation does not release the admitted world until restore.
    match tokio::time::timeout(Duration::from_secs(15),rx).await{
        Ok(Ok(r))=>{metric.received.fetch_add(1,Ordering::Relaxed);r},
        Ok(Err(_))=>{metric.closed.fetch_add(1,Ordering::Relaxed);plain(StatusCode::SERVICE_UNAVAILABLE,"owner stopped")},
        Err(_)=>{metric.timeout.fetch_add(1,Ordering::Relaxed);plain(StatusCode::GATEWAY_TIMEOUT,"deadline")}}
}
fn owner(rx:crossbeam_channel::Receiver<Job>,ready:mpsc::Sender<bool>,id:usize){
    assert_eq!(unsafe{tensei_owner_init(id as u32)},1);
    let mut body=vec![0u8;65536];let mut headers=vec![0u8;16384];
    let owner_header=HeaderValue::from_str(&id.to_string()).unwrap();
    ready.send(unsafe{tensei_owner_verified_fixture_ready()==1}).unwrap();drop(ready);
    let mut windows:BTreeMap<u32,[u64;6]>=BTreeMap::new();
    for job in rx.iter(){
        let begin=Instant::now();
        let m=windows.entry(job.window).or_default();m[0]+=1;
        m[1]+=(job.enqueued-job.arrived).as_nanos() as u64;
        m[2]+=(begin-job.enqueued).as_nanos() as u64;
        let hs:Vec<_>=job.headers.iter().map(|(k,v)|Header{name:Span::of(k.as_str().as_bytes()),value:Span::of(v.as_bytes())}).collect();
        let mut out=Reply{body:body.as_mut_ptr(),headers:headers.as_mut_ptr(),body_cap:body.len(),header_cap:headers.len(),body_len:0,header_len:0,status:0};
        assert_eq!(unsafe{tensei_http_request(Span::of(job.method.as_bytes()),Span::of(job.uri.as_bytes()),Span::of(&job.body),hs.as_ptr(),hs.len(),&mut out,job.window)},1);
        let php_done=Instant::now();m[3]+=(php_done-begin).as_nanos() as u64;
        assert!(out.body_len<=body.len()&&out.header_len<=headers.len());
        let mut res=Response::builder().status(StatusCode::from_u16(out.status.try_into().unwrap()).unwrap()).body(Body::from(body[..out.body_len].to_vec())).unwrap();
        let mut pos=0;
        while pos<out.header_len {
            assert!(out.header_len-pos>=4);
            let k=u16::from_be_bytes([headers[pos],headers[pos+1]]) as usize;
            let v=u16::from_be_bytes([headers[pos+2],headers[pos+3]]) as usize;pos+=4;
            assert!(k+v<=out.header_len-pos);
            let name=HeaderName::from_bytes(&headers[pos..pos+k]).unwrap();pos+=k;
            let value=HeaderValue::from_bytes(&headers[pos..pos+v]).unwrap();pos+=v;
            if !matches!(name.as_str(),"connection"|"content-length"|"transfer-encoding"){res.headers_mut().append(name,value);}
        }
        res.headers_mut().insert("x-tensei-owner",owner_header.clone());
        m[4]+=php_done.elapsed().as_nanos() as u64;
        if job.reply.send(res).is_err(){m[5]+=1;}
    }
    // Use the SAME libc stderr stream as all native owner diagnostics.
    // Rust's stderr lock alone cannot serialize against C stdio.
    for (window,m) in windows {unsafe{tensei_log_rust_window(id as u32,window,m.as_ptr())};}
    unsafe{tensei_owner_end()};
}
fn main(){
    let args:Vec<_>=std::env::args().collect();assert_eq!(args.len(),4);
    let port:u16=args[1].parse().unwrap();let ini=CString::new(args[2].as_str()).unwrap();
    let owners:usize=args[3].parse().unwrap();assert!((1..=4).contains(&owners));
    let signal=shutdown::reserve().expect("shutdown mask");
    assert_eq!(unsafe{tensei_global_init(ini.as_ptr())},1);
    let (tx,rx)=crossbeam_channel::bounded(CAP);let (started,ready)=mpsc::channel();
    let mut workers=Vec::new();
    let strict_fixture=std::env::var_os("TENSEI_REQUIRE_VERIFIED_FIXTURE").is_some();
    let mut all_verified=true;
    let rotate:usize=std::env::var("TENSEI_BOOT_ROTATE").unwrap_or("0".into()).parse().unwrap();
    assert!(rotate<owners);
    for rank in 0..owners{
        let id=(rank+rotate)%owners;
        let r=rx.clone();let s=started.clone();
        workers.push(std::thread::Builder::new().name(format!("tensei-{id}")).spawn(move||owner(r,s,id)).unwrap());
        all_verified &= ready.recv_timeout(Duration::from_secs(60)).expect("owner boot");
    }
    drop(started);drop(rx);
    let admission=Arc::new(Semaphore::new(CAP));
    let ingress=Arc::new(std::array::from_fn(|_|WindowIngress::default()));
    // Open the listener only after every strict worker attests a sealed
    // verified baseline from native owner-local state.
    assert!(!strict_fixture||all_verified,"verified fixture owner missing");
    let wordpress_http=std::env::var("TENSEI_CI_WORDPRESS_EARLY_HTTP").as_deref()==Ok("1");
    assert!(!wordpress_http||(strict_fixture&&all_verified&&owners==1),"WordPress route is fixture-only");
    let private_only=std::env::var("TENSEI_CI_PRIVATE_ONLY").as_deref()==Ok("1");
    assert!(!private_only||(strict_fixture&&all_verified&&owners==1&&
        std::env::var_os("TENSEI_FIXTURE_DATA_SOCKET").is_some()&&
        std::env::var_os("TENSEI_FIXTURE_READY_SOCKET").is_some()),"private-only requires a verified fixture launch");
    let verified_mount=strict_fixture.then_some(if wordpress_http{VerifiedMount::WordPressEarly}else{VerifiedMount::Literal});
    let app=App{tx,admission:admission.clone(),ingress:ingress.clone(),verified_mount};
    let rt=tokio::runtime::Builder::new_multi_thread().worker_threads(2).enable_all().build().unwrap();
    rt.block_on(async move{
        // SAFETY: the fixture's owned signalfd is moved into AsyncFd.
        let fd=unsafe{tokio::io::unix::AsyncFd::register(signal)}.map_err(|e|e.into_parts().1).unwrap();
        let listener=if private_only{None}else{Some(tokio::net::TcpListener::bind(("127.0.0.1",port)).await.unwrap())};
        let router=Router::new().fallback(route).with_state(app);
        let private=std::env::var_os("TENSEI_FIXTURE_DATA_SOCKET").map(|path|{
            assert!(strict_fixture&&all_verified&&owners==1,"private transport is fixture-only");
            tokio::net::UnixListener::bind(std::path::PathBuf::from(path)).expect("bind private snapshot socket")
        });
        let receipt_fds=std::env::var("TENSEI_FIXTURE_READY_FDS").ok();
        let receipt_socket=std::env::var_os("TENSEI_FIXTURE_READY_SOCKET");
        if receipt_fds.is_some()||receipt_socket.is_some(){
            assert!(strict_fixture&&all_verified&&owners==1,"receipt requires the strict sealed fixture");
            assert!(receipt_fds.is_none()||receipt_socket.is_none(),"only one receipt transport");
            let scope=fixture_readiness::digest(&std::env::var("TENSEI_FIXTURE_SCOPE").unwrap()).expect("receipt scope");
            let code=fixture_readiness::digest(&std::env::var("TENSEI_FIXTURE_CODE").unwrap()).expect("receipt code");
            let generation=std::env::var("TENSEI_FIXTURE_GENERATION").unwrap_or_else(|_|"1".into()).parse::<u64>().expect("receipt generation");
            assert!(generation>0);
            let ready=fixture_readiness::Ready{port:listener.as_ref().map_or(0,|l|l.local_addr().unwrap().port()),generation,scope,code,pid:std::process::id()};
            if let Some(path)=receipt_socket{
                // A fresh connection lets the test supervisor obtain the
                // actual child credentials, not the socketpair creator's.
                let socket=std::os::unix::net::UnixStream::connect(path).expect("connect readiness socket");
                fixture_readiness::write(socket,&ready).expect("send readiness receipt");
            }else if let Some(fds)=receipt_fds{
                let fds:Vec<_>=fds.split(',').collect();
                assert!((1..=3).contains(&fds.len())&&fds.iter().enumerate().all(|(i,fd)|!fds[..i].contains(fd)),"invalid receipt descriptor list");
                for fd in fds{
                    fixture_readiness::write(fixture_readiness::inherited(fd).expect("readiness socket"),&ready).expect("send readiness receipt");
                }
            }
        }
        println!("TENSEI_HTTP_READY owners={owners}");
        if private_only{
            axum::serve(private.expect("private-only dispatch socket"),router).with_graceful_shutdown(async move{
                shutdown::wait(fd).await.unwrap();admission.close();
            }).await.unwrap();
        }else if let Some(private)=private{
            let listener=listener.expect("verified dual fixture listener");
            let (signal_tx,mut public_rx)=tokio::sync::watch::channel(false);
            let mut private_rx=public_rx.clone();
            let stop=tokio::spawn(async move{
                shutdown::wait(fd).await.unwrap();
                admission.close();
                let _=signal_tx.send(true);
            });
            let (a,b)=tokio::join!(
                async {axum::serve(listener,router.clone()).with_graceful_shutdown(async move {let _=public_rx.changed().await;}).await},
                async {axum::serve(private,router.clone()).with_graceful_shutdown(async move {let _=private_rx.changed().await;}).await},
            );
            a.unwrap();b.unwrap();stop.await.unwrap();
        }else{
            axum::serve(listener.expect("TCP fixture listener"),router).with_graceful_shutdown(async move{
                shutdown::wait(fd).await.unwrap();admission.close();
            }).await.unwrap();
        }
    });
    drop(rt);for w in workers{w.join().unwrap()}
    for (w,m) in ingress.iter().enumerate(){
        let a=m.accepted.load(Ordering::Relaxed);let r=m.rejected.load(Ordering::Relaxed);
        if a+r>0{println!("TENSEI_INGRESS window={} accepted={} rejected={} received={} timeout={} closed={}",w,a,r,m.received.load(Ordering::Relaxed),m.timeout.load(Ordering::Relaxed),m.closed.load(Ordering::Relaxed));}
    }
    unsafe{tensei_global_end()};println!("TENSEI_HTTP_DRAINED owners={owners}");
}
