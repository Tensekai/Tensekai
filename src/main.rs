mod shutdown;
#[cfg(feature="probe-owner-integration")]
mod probe_owner;
#[cfg(feature="probe-owner-integration")]
mod probe_wake;
#[cfg(feature="probe-owner-integration")]
mod app_ipc;
#[cfg(feature="probe-owner-integration")]
mod app_fleet;
mod handoff;
mod handoff_tls;
mod tls_expiry;
mod quic_transport;
#[allow(dead_code)]
mod quic_identity;
#[allow(dead_code)]
mod quic_datagram;
mod quic_socket;
mod http3_ingress;
mod acme_files;
mod edge;
mod libpq_pool;
mod libpq_dynamic;
mod config;
mod sapi_profile;
mod persistent_watch;
mod observer_scope;
mod reset;
mod deploy_control;
mod admission_watch;
mod admission_shadow;
mod managed_scope_wire;
mod managed_plan_wire;
#[allow(dead_code)]
mod deployment_scope;
#[cfg(feature="experimental-ci-snapshot-bridge")]
#[allow(dead_code)]
mod fixture_readiness;
#[cfg(feature="experimental-ci-snapshot-bridge")]
mod wordpress_early_http;
mod routing;
mod static_http;
mod access;
mod connection_limit;
mod basic_auth;
mod request_limit;
mod response_policy;
mod hotlink;
mod bandwidth;
mod http2_limit;
mod error_pages;
mod telemetry;
mod metrics;
mod reverse_proxy;
mod load_balance;
mod private_delivery;
mod download_registry;
mod ghost_delivery;
mod download_wire;
mod download_client;
mod madosho_rules;
mod http_cache;
mod madosho_rules_live;
mod streaming;
#[cfg(feature="probe-owner-integration")]
mod isekai_stream;
mod ini_portable;
mod isekai_io;
#[cfg(feature="experimental-fixed32")]
mod fixed32;
use axum::{body::{Body, Bytes, to_bytes}, extract::{Request, State, ConnectInfo}, http::{header, HeaderName, HeaderValue, Method, Response, StatusCode}, Router};
use std::{collections::HashMap, ffi::{CString, c_char, c_int}, net::SocketAddr, path::{Path, PathBuf}, sync::{Arc,atomic::{AtomicU64,Ordering}}, time::{Duration,Instant}};
use tokio::sync::{oneshot, Semaphore, OwnedSemaphorePermit};
const MAX_REQUEST: usize = 8 * 1024 * 1024;
type Reply = Response<Body>;
// Retain admission for buffered payloads until the final Bytes owner drops,
// not merely until the PHP worker/static read finishes. Hyper may clone or
// slice Bytes while writing to a slow client. This is a count limit, not RSS.
struct AdmittedBytes { data:Vec<u8>, _permit:Arc<OwnedSemaphorePermit> }
impl AsRef<[u8]> for AdmittedBytes {fn as_ref(&self)->&[u8]{&self.data}}
fn admitted_body(data:Vec<u8>,permit:Arc<OwnedSemaphorePermit>)->Body{
    if data.is_empty(){return Body::empty()}
    Body::from(Bytes::from_owner(AdmittedBytes{data,_permit:permit}))
}
// Classic's completed response uses malloc/realloc in the bridge, not
// ZendMM. Transfer only the immutable body, and retain admission for every
// Bytes slice until the actual last consumer (including a slow client) drops it.
struct ClassicNativeBody {
    ptr: std::ptr::NonNull<u8>,
    len: usize,
    _permit: Arc<OwnedSemaphorePermit>,
}
// SAFETY: exclusive malloc allocation transferred after complete PHP shutdown;
// no writer or Zend-owned pointer survives, libc free is thread-safe.
unsafe impl Send for ClassicNativeBody {}
impl AsRef<[u8]> for ClassicNativeBody {
    fn as_ref(&self)->&[u8]{unsafe{std::slice::from_raw_parts(self.ptr.as_ptr(),self.len)}}
}
impl Drop for ClassicNativeBody {
    fn drop(&mut self){unsafe{libc::free(self.ptr.as_ptr().cast())}}
}
#[repr(C)]
struct Var { name: *const c_char, value: *const c_char }
#[repr(C)]
struct NativeRequest {
    method: *const c_char, uri: *const c_char, query: *const c_char, script: *const c_char,
    content_type: *const c_char, cookie: *const c_char, authorization: *const c_char,
    body: *const u8, body_len: usize, vars: *const Var, vars_len: usize, profile:c_int, proto_num:c_int, stream:*mut std::ffi::c_void, diagnostic_mode:c_int,
}
#[repr(C)]
#[derive(Default)]
struct NativeResponse {
    body: *mut u8, headers: *mut u8, body_len: usize, body_cap: usize,
    headers_len: usize, headers_cap: usize, status: c_int, failed: c_int,
    startup_ns:u64, execute_ns:u64, shutdown_ns:u64, diagnostic_count:u64, execution_failed:u64,
}
extern "C" {
    fn pr_require_extensions(names:*const *const c_char,count:usize)->c_int;
    fn pr_php_version() -> *const c_char;
    fn pr_ini_inventory(defaults: c_int) -> c_int;
    fn pr_ini_matches(name:*const c_char,value:*const c_char)->c_int;
    fn pr_init(ini: *const c_char, binary: *const c_char, inline_persistent:c_int, extra_ini:*const c_char) -> c_int;
    fn pr_verify_managed_extension(name:*const c_char,version:*const c_char,path:*const c_char)->c_int;
    fn pr_shutdown();
    fn pr_set_ini_locks(names:*const *const c_char,count:usize)->c_int;
    fn pr_pg_pool_init()->c_int;
    fn pr_thread_init();
    fn pr_thread_shutdown();
    fn pr_execute(req: *const NativeRequest, res: *mut NativeResponse) -> c_int;
    fn pr_execute_deploy(req:*const NativeRequest,res:*mut NativeResponse,action:c_int,ready:*mut c_int)->c_int;
    fn pr_free(res: *mut NativeResponse);
    fn pr_persistent_execute(req:*const NativeRequest,res:*mut NativeResponse,bootstrap:*const c_char,generation:u64)->c_int;
    fn pr_auto_execute(req:*const NativeRequest,res:*mut NativeResponse,generation:u64,lifecycle_observed:*mut c_int)->c_int;
    fn pr_persistent_shutdown();
}
struct Job {
    cache:Option<http_cache::Ticket>,
    telemetry:Option<(Arc<telemetry::Log>,Arc<str>)>,
    method: String, uri: String, query: String, content_type: String, cookie: String,
    authorization: String, body: Bytes, vars: Vec<(std::borrow::Cow<'static,str>, String)>, proto_num:c_int, script:Arc<Script>,
    queued_at:Option<Instant>,
    reply: Option<oneshot::Sender<Reply>>,
    // Hold admission until the job completes or is discarded, even if HTTP times out.
    _admission: Arc<OwnedSemaphorePermit>,
}
struct Script { name:String, filename:String, native:CString, application_root:Option<String>, mode_path:PathBuf, db_scope_id:[u8;32] }
struct App {
    #[cfg(feature="probe-owner-integration")]
    app_fleet:Option<Arc<app_fleet::Fleet>>,
    #[cfg(feature="probe-owner-integration")]
    probe_wake:Option<Arc<probe_wake::WakeHub>>,
    #[cfg(feature="experimental-ci-snapshot-bridge")]
    ci_snapshot_bridge:Option<Arc<CiSnapshotBridge>>,
    #[cfg(feature="experimental-ci-snapshot-bridge")]
    ci_wordpress_fixture:bool,
    persistent_php:bool, cache:Arc<http_cache::Cache>,rules:madosho_rules_live::Snapshot, tx: crossbeam_channel::Sender<Job>, admission: Arc<Semaphore>, public: PathBuf, public_fd: Arc<std::fs::File>, static_policy:Arc<static_http::Policy>, access:Option<access::Policy>, requests:Option<Arc<connection_limit::Limit>>, basic_auth:Option<basic_auth::Policy>, response:Option<Arc<response_policy::Policy>>, hotlink:Option<hotlink::Policy>, bandwidth:Option<u64>, logging:Option<Arc<telemetry::Log>>, proxy:Option<reverse_proxy::Policy>, private_delivery:Option<Arc<private_delivery::Policy>>, scripts:HashMap<String,Arc<Script>>, mounts:routing::MountTable<Arc<Script>>, default_script:Option<Arc<Script>>, forward_authorization:bool, local: SocketAddr, profile:bool, tls:bool, hosts:Vec<String> }
fn plain(status: StatusCode, msg: &'static str) -> Reply {
    Response::builder().status(status).header(header::CONTENT_TYPE,"text/plain; charset=utf-8")
        .body(Body::from(msg)).unwrap()
}
fn hotlink_denial()->Reply{
    let mut r=plain(StatusCode::FORBIDDEN,"Hotlink forbidden");
    r.headers_mut().insert(header::CACHE_CONTROL,HeaderValue::from_static("no-store"));r
}
fn c(s: &str) -> CString { CString::new(s).unwrap_or_default() }
fn copy_bytes(p:*mut u8,n:usize)->Vec<u8>{
    if p.is_null() || n==0 { Vec::new() } else { unsafe { std::slice::from_raw_parts(p,n).to_vec() } }
}
// Request-scoped C strings share a worker-owned arena. Reserve the entire
// capacity before taking any pointer; the native call only borrows it.
#[derive(Default)]
struct MarshalScratch {
    bytes:Vec<u8>,
    vars:Vec<Var>,
    deploy_seen:u64,
}
fn push_c(bytes:&mut Vec<u8>, s:&str)->*const c_char{
    let offset=bytes.len();
    assert!(bytes.capacity()-offset>s.len(),"marshal arena reservation");
    // Match CString::new(...).unwrap_or_default() for embedded NUL.
    if !s.as_bytes().contains(&0){bytes.extend_from_slice(s.as_bytes());}
    bytes.push(0);
    bytes.as_ptr().wrapping_add(offset).cast()
}
fn execute(job:&Job, stream:&mut streaming::State, profile:Option<&mut sapi_profile::Profile>, persistent:Option<&Persistent>, deploy:Option<&deploy_control::OpcodeGate>, scratch:&mut MarshalScratch)->Reply {
    let admission=match deploy{
        Some(gate)=>match gate.enter(){
            Some(admission)=>Some(admission),
            None=>return plain(StatusCode::SERVICE_UNAVAILABLE,"Deployment refresh pending"),
        },
        None=>None,
    };
    let start=profile.as_ref().map(|_|Instant::now());
    let fields=[&job.method,&job.uri,&job.query,&job.content_type,&job.cookie,&job.authorization];
    let size=fields.iter().map(|s|s.len()+1).sum::<usize>()+
        job.vars.iter().map(|(k,v)|k.len()+v.len()+2).sum::<usize>();
    scratch.bytes.clear();
    scratch.vars.clear();
    scratch.bytes.reserve(size);
    scratch.vars.reserve(job.vars.len());
    let [method,uri,query,content,cookie,auth]=fields.map(|s|push_c(&mut scratch.bytes,s));
    for (k,v) in &job.vars {
        scratch.vars.push(Var{name:push_c(&mut scratch.bytes,k),value:push_c(&mut scratch.bytes,v)});
    }
    let req=NativeRequest{method,uri,query,script:job.script.native.as_ptr(),
        content_type:content,cookie,authorization:auth,
        body:job.body.as_ptr(),body_len:job.body.len(),vars:scratch.vars.as_ptr(),vars_len:scratch.vars.len(),profile:i32::from(profile.is_some()),proto_num:job.proto_num,stream:(stream as *mut streaming::State).cast(),diagnostic_mode:job.telemetry.as_ref().map_or(0,|(log,_)|log.diagnostic_mode())};
    let mut out=NativeResponse::default();
    let entered=profile.as_ref().map(|_|Instant::now());
    let admitted_epoch=admission.as_ref().and_then(|a|{
        let ticket=match a{
            deploy_control::Admission::Current(ticket,_)|deploy_control::Admission::Refresh(ticket,_)=>*ticket,
        };
        deploy.and_then(|gate|gate.observer_epoch(ticket))
    });
    let db_scope=match admitted_epoch{
        Some(epoch)=>match tensekai_runtime::db_scope::enter_at(job.script.db_scope_id,epoch){
            Some(guard)=>Some(guard),
            None=>{
                scratch.bytes.fill(0);scratch.vars.clear();
                return plain(StatusCode::SERVICE_UNAVAILABLE,"Deployment generation changed")
            }
        },
        None=>tensekai_runtime::db_scope::enter(job.script.db_scope_id),
    };
    let rc=if let Some(p)=persistent {
        let generation=match p.generation(){Ok(g)=>g,Err(_)=>{scratch.bytes.fill(0);if let Some((log,id))=&job.telemetry{log.runtime("persistent_generation_unavailable",Some(id));}return plain(StatusCode::SERVICE_UNAVAILABLE,"Persistent generation unavailable")}};
        if p.auto {
            let mut observed:c_int=0;
            let rc=unsafe{pr_auto_execute(&req,&mut out,generation,&mut observed)};
            // Consume Classic lifecycle evidence only while the exact
            // deployment generation is still current. No snapshot proof
            // is made here, and this signal never selects a runtime.
            if observed==1&&rc==0&&p.generation().ok()==Some(generation){
                let _=std::io::Write::write_all(&mut std::io::stderr().lock(),b"TENSEKAI_CLASSIC_LIFECYCLE_OBSERVED source=gateway\n");
            }
            rc
        }else{unsafe{pr_persistent_execute(&req,&mut out,p.bootstrap.as_ptr(),generation)}}
    }else{
        let (ticket,action)=match admission.as_ref(){
            Some(deploy_control::Admission::Refresh(ticket,_))=>(*ticket,2),
            Some(deploy_control::Admission::Current(ticket,_)) if *ticket!=scratch.deploy_seen=>(*ticket,1),
            _=>(0,0),
        };
        if action==0{unsafe{pr_execute(&req,&mut out)}}else{
            let mut ready=0;
            let rc=unsafe{pr_execute_deploy(&req,&mut out,action,&mut ready)};
            if ready!=1{
                scratch.bytes.fill(0);scratch.vars.clear();
                unsafe{pr_free(&mut out)};
                return plain(StatusCode::SERVICE_UNAVAILABLE,"PHP code cache refresh unavailable");
            }
            if action==2{deploy.expect("deploy gate").publish(ticket)}
            scratch.deploy_seen=ticket;
            rc
        }
    };
    drop(db_scope);
    drop(admission);
    let returned=profile.as_ref().map(|_|Instant::now());
    // No request credentials remain in the live reusable arena after FFI.
    scratch.bytes.fill(0);
    scratch.vars.clear();
    let timings=[out.startup_ns,out.execute_ns,out.shutdown_ns];
    if let Some((log,id))=&job.telemetry{
        if out.diagnostic_count!=0{log.php_diagnostics(id,out.diagnostic_count);}
        if out.execution_failed!=0&&rc==0{log.runtime("php_execution_failed",Some(id));}
    }
    let status=StatusCode::from_u16(out.status as u16).unwrap_or(StatusCode::INTERNAL_SERVER_ERROR);
    if stream.committed(){stream.finish(rc!=0);}
    if rc!=0 {
        unsafe {pr_free(&mut out)};
        if let Some((log,id))=&job.telemetry{log.runtime("php_execution_failed",Some(id));}
        if let Some(p)=profile{p.failed+=1;}
        return plain(StatusCode::INTERNAL_SERVER_ERROR,"PHP response exceeded limit");
    }
    let body_len=out.body_len;
    // Borrow the native header bytes until parsed into owned HTTP headers.
    let headers=if out.headers_len==0{&[][..]}else{unsafe{std::slice::from_raw_parts(out.headers,out.headers_len)}};
    let mut res=response_headers(status,headers,Body::empty());
    let body=if body_len==0{&[][..]}else{unsafe{std::slice::from_raw_parts(out.body,body_len)}};
    if let Some(t)=&job.cache{
        if !stream.committed()&&body_len<=1024*1024&&!t.response_denied(res.headers())&&cache_response_safe(headers){
            if let Some(ttl)=http_cache::response_ttl(t.eligibility,status,res.headers()){
                let _=t.cache.insert(t.key.clone(),t.epoch,res.headers().clone(),Arc::from(body),ttl,Instant::now());
            }
        }
    }
    *res.body_mut()=if persistent.is_none() && body_len!=0 {
        let ptr=std::ptr::NonNull::new(out.body).expect("native nonempty body");
        out.body=std::ptr::null_mut();out.body_len=0;out.body_cap=0;
        Body::from(Bytes::from_owner(ClassicNativeBody{ptr,len:body_len,_permit:job._admission.clone()}))
    }else{admitted_body(body.to_vec(),job._admission.clone())};
    unsafe {pr_free(&mut out)};
    if job.method=="HEAD" && !status.is_informational() && status!=StatusCode::NO_CONTENT && status!=StatusCode::NOT_MODIFIED {
        if let Ok(v)=HeaderValue::from_bytes(body_len.to_string().as_bytes()){res.headers_mut().insert(header::CONTENT_LENGTH,v);}
    }
    if let (Some(p),Some(start),Some(entered),Some(returned),Some(queued))=(profile,start,entered,returned,job.queued_at){
        p.record([sapi_profile::ns(start.saturating_duration_since(queued)),sapi_profile::ns(entered.duration_since(start)),timings[0],timings[1],timings[2],sapi_profile::ns(returned.duration_since(entered)),sapi_profile::ns(returned.elapsed())],job.body.len());
    }
    res
}
// Reject ambiguous native response metadata before caching the sanitized
// response. Do not let header filtering hide a cache veto.
fn cache_response_safe(raw:&[u8])->bool{
    raw.split(|b|*b==b'\n').filter(|l|!l.is_empty()).all(|line|{
        let Some(i)=line.iter().position(|b|*b==b':')else{return false};
        let Ok(n)=HeaderName::from_bytes(&line[..i])else{return false};
        !hop_by_hop(n.as_str())&&!private_delivery::is_control(n.as_str())&&HeaderValue::from_bytes(&line[i+1..]).is_ok()
    })
}
struct CachedBody{value:Arc<http_cache::Value>,_permit:OwnedSemaphorePermit}
impl AsRef<[u8]> for CachedBody{fn as_ref(&self)->&[u8]{&self.value.body}}
static SITE_CACHE:std::sync::OnceLock<Arc<http_cache::Cache>>=std::sync::OnceLock::new();
#[no_mangle]
pub extern "C" fn pr_cache_clear()->c_int{
    i32::from(std::panic::catch_unwind(||SITE_CACHE.get().is_some_and(|c|c.clear())).unwrap_or(false))
}
#[no_mangle]
pub extern "C" fn pr_cache_purge(path:*const u8,len:usize)->c_int{
    if path.is_null()||len==0||len>8192{return 0}
    i32::from(std::panic::catch_unwind(||{
        let bytes=unsafe{std::slice::from_raw_parts(path,len)};
        std::str::from_utf8(bytes).ok().is_some_and(|p|SITE_CACHE.get().is_some_and(|c|c.purge(p)))
    }).unwrap_or(false))
}
fn response_headers(status:StatusCode,headers:&[u8],body:Body)->Reply{
    let mut res=Response::new(body);
    *res.status_mut()=status;
    for line in headers.split(|b|*b==b'\n') {
        let Some(colon)=line.iter().position(|b|*b==b':') else {continue};
        let Ok(name)=HeaderName::from_bytes(&line[..colon]) else {continue};
        if name!=header::CONNECTION && hop_by_hop(name.as_str()) {continue}
        let mut val=&line[colon+1..];
        while val.first().is_some_and(|b|*b==b' '||*b==b'\t'){val=&val[1..]}
        if let Ok(value)=HeaderValue::from_bytes(val){res.headers_mut().append(name,value);}
    }
    finish_response_headers(res)
}
fn finish_response_headers(mut res:Reply)->Reply{
    // Connection-nominated response fields must never escape the origin hop.
    for name in connection_tokens(res.headers()){res.headers_mut().remove(name);}
    res.headers_mut().remove(header::CONNECTION);
    if let Some(directive)=private_delivery::take(res.headers_mut()){
        res.headers_mut().insert(header::CACHE_CONTROL,HeaderValue::from_static("private, no-store"));
        res.extensions_mut().insert(directive);
    }
    if !res.headers().contains_key(header::CONTENT_TYPE){
        res.headers_mut().insert(header::CONTENT_TYPE,HeaderValue::from_static("text/html; charset=UTF-8"));
    }
    res
}
fn hop_by_hop(name:&str)->bool{
    matches!(name,"connection"|"content-length"|"transfer-encoding"|"keep-alive"|"upgrade"|"trailer"|"te"|"proxy-connection"|"proxy-authenticate"|"proxy-authorization")
}
fn connection_tokens(headers:&axum::http::HeaderMap)->Vec<HeaderName>{
    headers.get_all(header::CONNECTION).iter().filter_map(|v|v.to_str().ok())
        .flat_map(|v|v.split(',')).filter_map(|v|HeaderName::from_bytes(v.trim().as_bytes()).ok()).collect()
}
fn protocol(version:axum::http::Version)->(&'static str,c_int){
    use axum::http::Version;
    match version{
        Version::HTTP_09=>("HTTP/0.9",9),
        Version::HTTP_10=>("HTTP/1.0",1000),
        Version::HTTP_2=>("HTTP/2.0",2000),
        Version::HTTP_3=>("HTTP/3.0",3000),
        _=>("HTTP/1.1",1001)
    }
}
fn value(req:&Request,name:&str)->String {
    req.headers().get(name).and_then(|h|h.to_str().ok()).unwrap_or("").to_owned()
}
async fn handle_handoff(State(app):State<Arc<App>>,ConnectInfo(peer):ConnectInfo<handoff::HandoffPeer>,req:Request)->Reply{
    handle(State(app),ConnectInfo(peer.0),req).await
}
async fn handle(State(app):State<Arc<App>>,ConnectInfo(peer):ConnectInfo<SocketAddr>,req:Request)->Reply{
    let local=app.local;let tls=app.tls;
    handle_transport(app,peer,local,tls,req).await
}
async fn handle_limited(State(app):State<Arc<App>>,ConnectInfo(peer):ConnectInfo<connection_limit::DirectPeer>,req:Request)->Reply{
    handle(State(app),ConnectInfo(peer.0),req).await
}
async fn handle_dual(State(app):State<Arc<App>>,ConnectInfo(peer):ConnectInfo<handoff_tls::DualPeer>,req:Request)->Reply{
    handle_transport(app,peer.peer,peer.local,peer.tls,req).await
}
async fn handle_dual_acme(State(app):State<Arc<App>>,ConnectInfo(peer):ConnectInfo<handoff_tls::DualPeer>,axum::Extension(dir):axum::Extension<Arc<PathBuf>>,mut req:Request)->Reply{
    // Dot-segment namespace is already denied by normal routing. Reserve this
    // exact prefix before any rewrite, cache lookup or PHP execution, on every
    // request of an established connection. No HTTP header determines TLS.
    if !req.uri().path().starts_with(acme_files::PREFIX){return handle_transport(app,peer.peer,peer.local,peer.tls,req).await}
    if let Some(log)=&app.logging{
        let pending=log.begin(&mut req,peer.peer.ip(),peer.tls);
        // ACME bypasses site ACL/proxy policy; use the actual peer only.
        if let Some(context)=req.extensions().get::<telemetry::Context>(){context.effective(peer.peer.ip());}
        return pending.response(handle_acme_inner(app,peer,dir,req).await)
    }
    handle_acme_inner(app,peer,dir,req).await
}
async fn handle_acme_inner(app:Arc<App>,peer:handoff_tls::DualPeer,dir:Arc<PathBuf>,req:Request)->Reply{
    let token=req.uri().path().strip_prefix(acme_files::PREFIX).expect("reserved path");
    let response=|status:StatusCode,body:Vec<u8>|Response::builder().status(status)
        .header(header::CONTENT_TYPE,"application/octet-stream").header(header::CACHE_CONTROL,"no-store")
        .body(Body::from(body)).expect("fixed ACME response");
    let mut values=req.headers().get_all(header::HOST).iter();
    let authority=values.next().and_then(|v|v.to_str().ok()).filter(|v|!v.contains('@')).and_then(|v|v.parse::<axum::http::uri::Authority>().ok());
    if values.next().is_some()||!authority.is_some_and(|a|app.hosts.iter().any(|h|h.eq_ignore_ascii_case(a.host()))){return response(StatusCode::MISDIRECTED_REQUEST,Vec::new())}
    if peer.tls{return response(StatusCode::NOT_FOUND,Vec::new())}
    use axum::body::HttpBody as _;
    if req.method()!=Method::GET||req.uri().authority().is_some()||req.uri().scheme().is_some()||req.uri().query().is_some()||
        !acme_files::token(token)||req.headers().contains_key(header::TRANSFER_ENCODING)||req.headers().contains_key(header::EXPECT)||
        req.headers().get_all(header::CONTENT_LENGTH).iter().count()>1||req.headers().get(header::CONTENT_LENGTH).is_some_and(|v|v.as_bytes()!=b"0")||
        req.body().size_hint().exact()!=Some(0){return response(StatusCode::BAD_REQUEST,Vec::new())}
    let permit=match app.admission.clone().try_acquire_owned(){Ok(p)=>p,Err(_)=>return response(StatusCode::SERVICE_UNAVAILABLE,Vec::new())};
    let token=token.to_owned();
    match tokio::task::spawn_blocking(move||{let _permit=permit;acme_files::read_token(&dir,&token)}).await{
        Ok(Ok(body))=>response(StatusCode::OK,body),_=>response(StatusCode::NOT_FOUND,Vec::new())
    }
}
async fn handle_transport(app:Arc<App>,peer:SocketAddr,local:SocketAddr,tls:bool,mut req:Request)->Reply{
    if let Some(log)=&app.logging{
        let pending=log.begin(&mut req,peer.ip(),tls);
        let response=handle_transport_inner(app,peer,local,tls,req).await;
        return pending.response(response)
    }
    handle_transport_inner(app,peer,local,tls,req).await
}
async fn handle_transport_inner(app:Arc<App>,peer:SocketAddr,local:SocketAddr,tls:bool,req:Request)->Reply{
    // Validate Host before even static dispatch. Explicit allowlists provide
    // defense in depth when several isolated backend instances share an edge.
    let mut host_values=req.headers().get_all(header::HOST).iter();
    let header_host=match host_values.next(){
        Some(v) if host_values.next().is_none()=>match v.to_str().ok().and_then(|s|s.parse::<axum::http::uri::Authority>().ok()){
            Some(a)=>Some(a),None=>return plain(StatusCode::BAD_REQUEST,"Invalid Host")
        },
        Some(_)=>return plain(StatusCode::BAD_REQUEST,"Duplicate Host"),
        None=>None,
    };
    let uri_host=req.uri().authority();
    if let (Some(a),Some(b))=(&header_host,uri_host){
        if !a.as_str().eq_ignore_ascii_case(b.as_str()){return plain(StatusCode::BAD_REQUEST,"Conflicting authority")}
    }
    if !app.hosts.is_empty(){
        let authority=header_host.as_ref().or(uri_host);
        if !authority.is_some_and(|a|app.hosts.iter().any(|h|h.eq_ignore_ascii_case(a.host()))){
            return plain(StatusCode::MISDIRECTED_REQUEST,"Unknown host")
        }
    }
    let rate=app.bandwidth;
    let head=req.method()==Method::HEAD;
    let html=req.headers().contains_key(header::ACCEPT)&&static_http::accepts_html(req.headers());
    let policy=app.response.clone();
    let path=policy.as_ref().map(|_|routing::normalize(req.uri().path()).map(|v|v.into_owned()).unwrap_or_default());
    let private=app.basic_auth.is_some();
    let hotlink=app.hotlink.is_some();
    let limited=app.requests.is_some();
    let mark_app=policy.is_some()||html;
    let delivery=app.private_delivery.as_ref().filter(|p|p.allow_php).map(|p|(p.clone(),p.prepare(req.method(),req.headers())));
    let mut reply=handle_access(app,peer,local,tls,mark_app,req).await;
    if let Some(directive)=reply.extensions_mut().remove::<private_delivery::Directive>(){
        if let Some((delivery,prepared))=delivery{
            let lease=reply.extensions_mut().remove::<request_limit::RequestLease>();
            let restricted=reply.extensions_mut().remove::<hotlink::Restricted>();
            let authorized=reply.status()==StatusCode::OK;
            drop(reply);
            reply=if authorized{Box::pin(delivery.deliver(directive,prepared)).await}else{private_delivery::reject(StatusCode::BAD_GATEWAY)};
            if let Some(lease)=lease{reply.extensions_mut().insert(lease);}
            if let Some(restricted)=restricted{reply.extensions_mut().insert(restricted);}
        }else{
            let lease=reply.extensions_mut().remove::<request_limit::RequestLease>();
            let restricted=reply.extensions_mut().remove::<hotlink::Restricted>();
            reply=private_delivery::reject(StatusCode::BAD_GATEWAY);
            if let Some(lease)=lease{reply.extensions_mut().insert(lease);}
            if let Some(restricted)=restricted{reply.extensions_mut().insert(restricted);}
        }
    }
    if let (Some(policy),Some(path))=(policy,path){policy.apply(&path,tls,head,&mut reply);}
    if reply.status().is_client_error()||reply.status().is_server_error(){error_pages::apply(&mut reply,html,head);}
    if private&&!reply.status().is_client_error()&&!reply.status().is_server_error(){reply.headers_mut().insert(header::CACHE_CONTROL,HeaderValue::from_static("private, no-store"));reply.headers_mut().remove(header::EXPIRES);}
    if hotlink&&reply.extensions_mut().remove::<hotlink::Restricted>().is_some(){
        reply.headers_mut().insert(header::CACHE_CONTROL,HeaderValue::from_static("private, no-store"));
        reply.headers_mut().remove(header::EXPIRES);
    }
    let lease=if limited{reply.extensions_mut().remove::<request_limit::RequestLease>()}else{None};
    if reply.extensions_mut().remove::<private_delivery::Protected>().is_some(){private_delivery::protect(&mut reply);}
    if let Some(rate)=rate{let (parts,body)=reply.into_parts();reply=Response::from_parts(parts,bandwidth::wrap(body,rate));}
    if let Some(lease)=lease{let (parts,body)=reply.into_parts();reply=Response::from_parts(parts,request_limit::hold(body,lease.0));}
    reply
}
async fn handle_access(app:Arc<App>,peer:SocketAddr,local:SocketAddr,tls:bool,mark_app:bool,mut req:Request)->Reply{
    // Site access applies before rewrite, static resolution, cache and PHP.
    // No IP map, clock, lock or header parse when access is disabled.
    let identity=if let Some(policy)=&app.access{
        let evaluated=if app.logging.is_some(){
            policy.evaluate_observed(peer.ip(),req.headers(),|identity|{if let Some(context)=req.extensions().get::<telemetry::Context>(){context.effective(identity.ip)}})
        }else{policy.evaluate(peer.ip(),req.headers())};
        match evaluated{
            Ok(identity)=>identity,
            Err(reason)=>{
                let mut response=plain(reason.status(),reason.message());
                response.headers_mut().insert(header::CACHE_CONTROL,HeaderValue::from_static("no-store"));
                if reason==access::Rejection::RateLimited{response.headers_mut().insert(header::RETRY_AFTER,HeaderValue::from_static("1"));}
                return response
            }
        }
    }else{access::Identity{ip:peer.ip(),forwarded:false}};
    if app.logging.is_some(){if let Some(context)=req.extensions().get::<telemetry::Context>(){context.effective(identity.ip)}}
    let effective_tls=match &app.access{
        Some(p)=>match p.scheme(identity,tls,req.headers()){
            Ok(v)=>v,Err(reason)=>return plain(reason.status(),reason.message())
        },None=>tls
    };
    let request_lease=if let Some(limit)=&app.requests{
        match limit.acquire(SocketAddr::new(identity.ip,0)){
            Some(lease)=>Some(lease),None=>{
                let mut response=plain(StatusCode::TOO_MANY_REQUESTS,"Concurrent request limit reached");
                response.headers_mut().insert(header::CACHE_CONTROL,HeaderValue::from_static("no-store"));
                response.headers_mut().insert(header::RETRY_AFTER,HeaderValue::from_static("1"));
                return response
            }
        }
    }else{None};
    if let Some(auth)=&app.basic_auth{
        if let Err(status)=auth.verify(tls,req.headers()).await{
            let mut response=plain(status,"Authentication required");
            response.headers_mut().insert(header::CACHE_CONTROL,HeaderValue::from_static("no-store"));
            if status==StatusCode::UNAUTHORIZED{response.headers_mut().insert(header::WWW_AUTHENTICATE,auth.challenge());}
            return response
        }
        req.headers_mut().remove(header::AUTHORIZATION);
    }
    let request_lease=request_lease.map(Arc::new);
    if let Some(lease)=&request_lease{
        if app.proxy.as_ref().is_some_and(|p|p.has_websocket())&&req.headers().contains_key(header::UPGRADE){
            req.extensions_mut().insert(request_limit::RequestLease(lease.clone()));
        }
    }
    let authenticated=app.basic_auth.is_some();
    let mut response=handle_routed(app,peer,local,tls,effective_tls,identity,mark_app,req).await;
    if authenticated{
        response.headers_mut().insert(header::CACHE_CONTROL,HeaderValue::from_static("private, no-store"));
        response.headers_mut().remove(header::EXPIRES);
    }
    if let Some(lease)=request_lease{
        response.extensions_mut().insert(request_limit::RequestLease(lease));
    }
    response
}
async fn handle_routed(app:Arc<App>,peer:SocketAddr,local:SocketAddr,tls:bool,effective_tls:bool,identity:access::Identity,mark_app:bool,req:Request)->Reply{
    let Some(mut path)=routing::normalize(req.uri().path()) else {return plain(StatusCode::NOT_FOUND,"Not found");};
    if app.hotlink.as_ref().is_some_and(|p|!p.permits(&path,req.headers())){return hotlink_denial()}
    // Reserved namespace: never dispatch token URLs to PHP, static files or upstreams.
    if ghost_delivery::reserved(&path){
        if req.uri().path()!=path.as_ref()||req.uri().query().is_some()||!effective_tls{return private_delivery::reject(StatusCode::NOT_FOUND)}
        let mut reply=match &app.private_delivery{
            Some(p)=>p.redeem(&path,req.method(),req.headers(),identity.ip).await,
            None=>private_delivery::reject(StatusCode::NOT_FOUND)
        };
        reply.extensions_mut().insert(private_delivery::Protected);
        if let Some(log)=&app.logging{
            let event=if reply.status().is_success(){"download_authorized"}else{"download_denied"};
            log.runtime(event,req.extensions().get::<telemetry::Context>().map(|c|c.id.as_ref()));
        }
        return reply
    }
    let mut restricted=app.hotlink.as_ref().is_some_and(|p|p.matches(&path));
    // Pin only the compiled snapshot. No lock is held during evaluation, I/O,
    // PHP execution, or a response's lifetime.
    let (policy,cache_epoch)=match app.rules.read(){
        Ok(slot)=>(slot.policy.clone(),if slot.cache_allowed&&slot.policy.as_ref().is_some_and(|p|p.cache().active()){app.cache.epoch()}else{None}),
        Err(_)=>return plain(StatusCode::SERVICE_UNAVAILABLE,"Routing unavailable")
    };
    let forward_authorization=app.forward_authorization&&policy.as_ref().is_none_or(|p|p.forward_authorization());
    let mut rewritten_query=None;
    let mut rewritten_path=false;
    if let Some(policy)=policy.as_ref(){
        let decision=if policy.needs_fs(){
            let permit=match app.admission.clone().try_acquire_owned(){
                Ok(p)=>p,Err(_)=>return plain(StatusCode::SERVICE_UNAVAILABLE,"Routing admission limit reached")
            };
            let root=app.public_fd.clone();
            let policy=policy.clone();
            let raw=req.uri().path().to_owned();
            let query=req.uri().query().map(str::to_owned);
            let method=req.method().as_str().to_owned();
            match tokio::task::spawn_blocking(move||{
                let _permit=permit;
                policy.evaluate_with(&raw,query.as_deref(),&method,Some(&root))
            }).await{
                Ok(d)=>d,Err(_)=>return plain(StatusCode::SERVICE_UNAVAILABLE,"Routing unavailable")
            }
        }else{
            policy.evaluate_with(req.uri().path(),req.uri().query(),req.method().as_str(),None)
        };
        match decision{
            madosho_rules::Decision::Pass=>{},
            madosho_rules::Decision::Deny=>return plain(StatusCode::FORBIDDEN,"Forbidden"),
            madosho_rules::Decision::Return{status}=>return Response::builder().status(StatusCode::from_u16(status).expect("validated return status")).body(Body::empty()).unwrap(),
            madosho_rules::Decision::Redirect{location,status}=>{
                let Ok(location)=HeaderValue::from_str(&location)else{return plain(StatusCode::FORBIDDEN,"Forbidden")};
                return Response::builder().status(StatusCode::from_u16(status).expect("validated redirect")).header(header::LOCATION,location).body(Body::empty()).unwrap()
            }
            madosho_rules::Decision::Rewrite{path:target,query}=>{
                path=std::borrow::Cow::Owned(target);rewritten_query=Some(query);rewritten_path=true;
            }
        }
    }
    if rewritten_path&&ghost_delivery::reserved(&path){return private_delivery::reject(StatusCode::NOT_FOUND)}
    if rewritten_path&&app.hotlink.as_ref().is_some_and(|p|!p.permits(&path,req.headers())){return hotlink_denial()}
    if rewritten_path{restricted|=app.hotlink.as_ref().is_some_and(|p|p.matches(&path));}
    #[cfg(feature="experimental-ci-snapshot-bridge")]
    if app.ci_wordpress_fixture&&path.starts_with("/__sandbox/"){
        return plain(StatusCode::NOT_FOUND,"Not found");
    }
    if let Some(proxy)=&app.proxy{
        let matched=proxy.matches(&path);
        #[cfg(feature="experimental-ci-snapshot-bridge")]
        let matched=if matched&&path.starts_with("/probe/") {
            if let Some(bridge)=&app.ci_snapshot_bridge{
                if rewritten_path||req.uri().path()!="/probe/"||
                   req.uri().query().is_some()||req.method()!=axum::http::Method::POST{
                    return plain(StatusCode::NOT_FOUND,"unqualified fixture route")
                }
                bridge.may_route()
            }else{matched}
        }else{matched};
        if matched{
            let target=if rewritten_path{
                // Rewritten paths are normalized decoded strings; only allow
                // unambiguous URI-safe bytes rather than encode twice.
                if !path.bytes().all(|b|b.is_ascii_alphanumeric()||matches!(b,b'/'|b'_'|b'-'|b'.'|b'~')){return plain(StatusCode::BAD_REQUEST,"Invalid proxy rewrite")}
                let mut target=path.to_string();
                if let Some(q)=rewritten_query.as_ref().and_then(|q|q.as_ref()){target.push('?');target.push_str(q);}
                target
            }else{req.uri().path_and_query().map(|p|p.as_str()).unwrap_or("/").to_owned()};
            let id=req.extensions().get::<telemetry::Context>().map(|c|c.id.clone());
            // A normalized path can borrow the request URI. Own it only on
            // the matched proxy branch before transferring the request body.
            let proxy_path=path.into_owned();
            let mut reply=proxy.forward(&proxy_path,&target,req,identity.ip,effective_tls,id.as_deref(),forward_authorization).await;
            if restricted{reply.extensions_mut().insert(hotlink::Restricted);}
            return reply
        }
    }
    // No optional filesystem probes on the disabled PHP route.
    let mounted=app.mounts.resolve(&path);
    let index_candidate=path.ends_with('/');
    let head=req.method()==Method::HEAD;
    let static_method=req.method()==Method::GET||head;
    let directory_redirect=app.static_policy.directory_redirect&&static_method&&!index_candidate&&!rewritten_path;
    let spa=static_method&&!rewritten_path&&mounted.is_none()&&app.default_script.is_none()&&app.static_policy.spa_matches(&path)&&static_http::accepts_html(req.headers());
    let listing=index_candidate&&app.scripts.is_empty()&&app.static_policy.directory_listing_prefixes.iter().any(|prefix|path.starts_with(prefix));
    if index_candidate||app.static_policy.mime(&path).is_some()||directory_redirect||spa{
        let permit=match app.admission.clone().try_acquire_owned(){
            Ok(p)=>p,Err(_)=>return plain(StatusCode::SERVICE_UNAVAILABLE,"Request admission limit reached")
        };
        let root=app.public_fd.clone();
        let static_policy=app.static_policy.clone();
        let request=static_http::Request::from_headers(req.headers(),head,static_method,&static_policy);
        let candidate=path.to_string();
        let rules=policy.clone();
        let method=req.method().as_str().to_owned();
        let query=match rewritten_query.as_ref(){Some(q)=>q.clone(),None=>req.uri().query().map(str::to_owned)};
        let redirect=directory_redirect.then(||{
            let mut location=format!("{}/",req.uri().path());
            if let Some(q)=req.uri().query(){location.push('?');location.push_str(q)}
            location
        });
        let result=tokio::task::spawn_blocking(move||{
            static_http::dispatch(&root,&candidate,request,&static_policy,permit,rules.as_deref(),query.as_deref(),&method,redirect.as_deref(),spa,listing)
        }).await;
        match result{
            Ok(Ok(Some(mut reply)))=>{if restricted{reply.extensions_mut().insert(hotlink::Restricted);}return reply},
            Ok(Ok(None))=>{},
            _=>return plain(StatusCode::NOT_FOUND,"Not found"),
        }
    }
    let script=if path.ends_with(".php"){
        app.scripts.get(path.as_ref()).cloned()
    }else{
        mounted.cloned().or_else(||app.default_script.clone())
    };
    let Some(script)=script else {return plain(StatusCode::NOT_FOUND,"Not found");};
    #[cfg(feature="experimental-ci-snapshot-bridge")]
    if app.ci_wordpress_fixture&&!rewritten_path&&script.name=="/index.php"{
        use axum::body::HttpBody as _;
        let h=req.headers();
        let classic=!req.body().is_end_stream()||app.basic_auth.is_some()||[
            header::COOKIE,header::AUTHORIZATION,header::PROXY_AUTHORIZATION,header::RANGE,
            header::IF_RANGE,header::IF_MATCH,header::IF_NONE_MATCH,header::IF_MODIFIED_SINCE,
            header::IF_UNMODIFIED_SINCE,header::UPGRADE,header::EXPECT,header::TRANSFER_ENCODING,
        ].iter().any(|name|h.contains_key(name));
        if wordpress_early_http::eligible(req.method().as_str(),req.uri().path(),req.uri().query(),classic){
            let target=if let Some(q)=req.uri().query(){format!("/__sandbox/frontend?{q}")}else{"/__sandbox/frontend".to_owned()};
            let id=req.extensions().get::<telemetry::Context>().map(|c|c.id.clone());
            let proxy=app.proxy.as_ref().expect("verified CI WordPress proxy");
            let mut reply=proxy.forward("/__sandbox/frontend",&target,req,identity.ip,effective_tls,id.as_deref(),false).await;
            if restricted{reply.extensions_mut().insert(hotlink::Restricted);}
            return reply;
        }
    }
    // A configured nested entrypoint is verified again before dispatch.
    // As in the existing root controller, Zend executes the approved filename
    // (OPcache/__FILE__ semantics). Trusted deploy tree required until
    // race-safe PHP execution is independently validated.
    if script.name!="/index.php"{
        let root=app.public_fd.clone();let name=script.name.clone();
        let permit=match app.admission.clone().try_acquire_owned(){
            Ok(p)=>p,Err(_)=>return plain(StatusCode::SERVICE_UNAVAILABLE,"Request admission limit reached")
        };
        if !matches!(tokio::task::spawn_blocking(move||{
            let _permit=permit;
            routing::open_regular(&root,&name)
        }).await,Ok(Ok(_))){return plain(StatusCode::NOT_FOUND,"Not found")}
    }
    let method=req.method().to_string();
    let uri=req.uri().path_and_query().map(|v|v.as_str()).unwrap_or("/").to_owned();
    let query=match rewritten_query{Some(query)=>query.unwrap_or_default(),None=>req.uri().query().unwrap_or("").to_owned()};
    let content_type=value(&req,"content-type");
    let mut auth_values=req.headers().get_all(header::AUTHORIZATION).iter();
    let authorization=match auth_values.next(){
        Some(value) if auth_values.next().is_none()=>match value.to_str(){
            Ok(v)=>if forward_authorization{v.to_owned()}else{String::new()},
            Err(_)=>return plain(StatusCode::BAD_REQUEST,"Invalid authorization header"),
        },
        Some(_)=>return plain(StatusCode::BAD_REQUEST,"Duplicate authorization header"),
        None=>String::new(),
    };
    let cookie=req.headers().get_all(header::COOKIE).iter().filter_map(|v|v.to_str().ok()).collect::<Vec<_>>().join("; ");
    let host=value(&req,"host");
    let authority=if host.is_empty(){req.uri().authority().cloned()}else{host.parse::<axum::http::uri::Authority>().ok()};
    let server_name=authority.as_ref().map(|a|a.host().to_owned()).unwrap_or_else(||local.ip().to_string());
    let (protocol,proto_num)=protocol(req.version());
    // Reject ambiguous connection-nominated core metadata rather than pass it to PHP.
    let nominated=connection_tokens(req.headers());
    if nominated.iter().any(|n|matches!(n.as_str(),"host"|"cookie"|"authorization"|"content-type"|"content-length")){
        return plain(StatusCode::BAD_REQUEST,"Invalid connection headers");
    }
    // A hit never bypasses host/path/conditional routing or approved script
    // checks. This first integration caches only complete PHP responses.
    use axum::body::HttpBody as _;
    #[cfg(feature="probe-owner-integration")]
    let app_worker=app.app_fleet.as_ref().and_then(|f|f.get(&script.name));
    #[cfg(feature="probe-owner-integration")]
    let child_route=app_worker.is_some();
    #[cfg(not(feature="probe-owner-integration"))]
    let child_route=false;
    let mut ticket=None;
    // Persistent generations are not yet integrated with response-cache
    // tickets. Bypass only PHP caching until generation fencing is proven.
    if !child_route&&!app.persistent_php&&!restricted&&app.basic_auth.is_none()&&!app.private_delivery.as_ref().is_some_and(|p|p.allow_php)&&cache_epoch.is_some()&&nominated.is_empty()&&req.body().size_hint().exact()==Some(0){
        if let (Some(p),Some(epoch),Some(authority))=(&policy,cache_epoch,authority.as_ref()){
            let mode=http_cache::request_mode(req.method(),req.headers());
            if mode!=http_cache::RequestMode::Bypass&&!p.cache().header_denied(req.headers()){
                if let Some(original)=if rewritten_path{routing::normalize(req.uri().path())}else{Some(std::borrow::Cow::Borrowed(path.as_ref()))}{
                    if let Some(eligibility)=p.cache().select(&original,&path){
                        if let Some(variant)=(!p.cache().denied(&[script.name.as_str()])).then(||http_cache::request_variant(req.headers(),protocol)).flatten(){
                            if let Some(key)=http_cache::Key::new(authority.as_str(),req.uri().path(),&path,Some(&query)).and_then(|k|k.with_request(req.uri().query(),format!("{}:{}:{}:{variant}",if tls{"https"}else{"http"},local.port(),if effective_tls{"https"}else{"http"}))){
                                let epoch=if mode==http_cache::RequestMode::Refresh{app.cache.refresh(&key,epoch)}else{Some(epoch)};
                                if let Some(epoch)=epoch{
                                    if mode==http_cache::RequestMode::Normal{
                                        if let Some(value)=app.cache.get(&key,epoch,Instant::now()){
                                            let permit=match app.admission.clone().try_acquire_owned(){
                                                Ok(p)=>p,Err(_)=>return plain(StatusCode::SERVICE_UNAVAILABLE,"Cache admission limit reached")
                                            };
                                            let mut headers=value.headers.clone();
                                            headers.insert(header::AGE,HeaderValue::from_str(&value.age(Instant::now()).to_string()).expect("numeric Age"));
                                            let mut response=Response::new(Body::from(Bytes::from_owner(CachedBody{value,_permit:permit})));
                                            *response.headers_mut()=headers;
                                            if mark_app{response.extensions_mut().insert(response_policy::ApplicationResponse);}
                                            if restricted{response.extensions_mut().insert(hotlink::Restricted);}
                                            return response
                                        }
                                    }
                                    ticket=Some(http_cache::Ticket{cache:app.cache.clone(),key,epoch,eligibility,response_veto:p.cache().response_veto()});
                                }
                            }
                        }
                    }
                }
            }
        }
    }
    let mut vars=Vec::with_capacity(24+req.headers().len().min(64));
    vars.extend([
        ("REQUEST_METHOD".into(),method.clone()),("REQUEST_URI".into(),uri.clone()),("QUERY_STRING".into(),query.clone()),
        ("SCRIPT_FILENAME".into(),script.filename.clone()),("SCRIPT_NAME".into(),script.name.clone()),
        ("PHP_SELF".into(),script.name.clone()),("DOCUMENT_ROOT".into(),app.public.to_string_lossy().into_owned()),
        ("SERVER_PROTOCOL".into(),protocol.into()),("SERVER_SOFTWARE".into(),"Tensekai/0.1".into()),
        ("SERVER_NAME".into(),server_name),("SERVER_PORT".into(),local.port().to_string()),
        ("REMOTE_ADDR".into(),identity.ip.to_string()),("REMOTE_PORT".into(),if identity.forwarded{"0".into()}else{peer.port().to_string()}),
        ("REQUEST_SCHEME".into(),if effective_tls{"https"}else{"http"}.into()),("HTTP_HOST".into(),authority.as_ref().map(|a|a.as_str().to_owned()).unwrap_or_default()),("CONTENT_TYPE".into(),content_type.clone()),
        ("HTTP_COOKIE".into(),cookie.clone()),
    ]);
    // These CGI values are generated locally, never taken from client headers.
    if let Some(root)=&script.application_root{vars.push(("TENSEKAI_APPLICATION_ROOT".into(),root.clone()));}
    vars.push(("SERVER_PRIVATE_DELIVERY".into(), String::from(if app.private_delivery.as_ref().is_some_and(|p|p.allow_php) {"1"}else{"0"})));
    vars.push(("SERVER_GHOST_DOWNLOADS".into(), String::from(if app.private_delivery.as_ref().is_some_and(|p|p.ghosts_enabled())&&effective_tls {"1"}else{"0"})));
    if effective_tls{vars.push(("HTTPS".into(),"on".into()));}
    if app.logging.is_some(){if let Some(context)=req.extensions().get::<telemetry::Context>(){vars.push(("TENSEKAI_REQUEST_ID".into(),context.id.to_string()));}}
    if forward_authorization&&!authorization.is_empty(){vars.push(("HTTP_AUTHORIZATION".into(),authorization.clone()));}
    // HeaderMap keys are unique; combine repeated field values in wire order.
    // Underscores would collide with CGI's dash-to-underscore conversion.
    // Proxy/connection fields must not become HTTP_PROXY or hop-by-hop CGI vars.
    for name in req.headers().keys(){
        let n=name.as_str();
        if n.contains('_') || hop_by_hop(n) || nominated.contains(name) || (app.access.is_some()&&access::forwarding_header(n)) ||
            matches!(n,"host"|"cookie"|"authorization"|"content-type"|"proxy" ) || private_delivery::is_control(n){continue}
        let mut values=req.headers().get_all(name).iter().filter_map(|v|v.to_str().ok());
        if let Some(first)=values.next(){
            let mut combined=first.to_owned();
            for v in values{combined.push_str(", ");combined.push_str(v);}
            let mut cgi=String::with_capacity(5+n.len());
            cgi.push_str("HTTP_");
            cgi.extend(n.bytes().map(|b|if b==b'-'{'_'}else{b.to_ascii_uppercase() as char}));
            vars.push((cgi.into(),combined));
        }
    }
    // Bound queued and executing requests before buffering their bodies.
    let permit=match app.admission.clone().try_acquire_owned(){
        Ok(p)=>p, Err(_)=>return plain(StatusCode::SERVICE_UNAVAILABLE,"PHP admission limit reached")
    };
    if req.headers().get(header::CONTENT_LENGTH).and_then(|v|v.to_str().ok()).and_then(|v|v.parse::<u64>().ok()).is_some_and(|n|n>MAX_REQUEST as u64){
        return plain(StatusCode::PAYLOAD_TOO_LARGE,"Request too large");
    }
    let telemetry=app.logging.as_ref().and_then(|log|req.extensions().get::<telemetry::Context>().map(|context|(log.clone(),context.id.clone())));
    let body=match tokio::time::timeout(Duration::from_secs(15),to_bytes(req.into_body(),MAX_REQUEST)).await{
        Ok(Ok(b))=>b,Ok(Err(_))=>return plain(StatusCode::PAYLOAD_TOO_LARGE,"Request too large"),
        Err(_)=>return plain(StatusCode::REQUEST_TIMEOUT,"Request body timeout")
    };
    vars.push(("CONTENT_LENGTH".into(),body.len().to_string()));
    let (tx,rx)=oneshot::channel();
    let job=Job{cache:if body.is_empty(){ticket}else{None},telemetry,method:method.clone(),uri,query,content_type,cookie,authorization,body,vars,proto_num,script,queued_at:app.profile.then(Instant::now),reply:Some(tx),_admission:Arc::new(permit)};
    #[cfg(feature="probe-owner-integration")]
    if let Some(worker)=app_worker{tokio::spawn(worker.dispatch(job));}else{
        if app.tx.try_send(job).is_err(){return plain(StatusCode::SERVICE_UNAVAILABLE,"PHP queue full")}
        if let Some(w)=&app.probe_wake{w.notify();}
    }
    #[cfg(not(feature="probe-owner-integration"))]
    if app.tx.try_send(job).is_err(){return plain(StatusCode::SERVICE_UNAVAILABLE,"PHP queue full")}
    match tokio::time::timeout(Duration::from_secs(60),rx).await{
        Ok(Ok(mut r))=>{
            // HTTP body suppression is enforced at the boundary even if PHP echoes.
            if r.status().is_informational() || r.status()==StatusCode::NO_CONTENT || r.status()==StatusCode::NOT_MODIFIED{
                *r.body_mut()=Body::empty();
                r.headers_mut().remove(header::CONTENT_LENGTH);
            }else if method=="HEAD"{
                *r.body_mut()=Body::empty();
            }
            if mark_app||r.status().is_client_error()||r.status().is_server_error(){r.extensions_mut().insert(response_policy::ApplicationResponse);}
            if restricted{r.extensions_mut().insert(hotlink::Restricted);}
            r
        },
        Ok(Err(_))=>plain(StatusCode::INTERNAL_SERVER_ERROR,"PHP worker stopped"),
        Err(_)=>plain(StatusCode::GATEWAY_TIMEOUT,"PHP request timed out"),
    }
}
// Experimental opt-in application callback, confined to the private root.
struct Persistent{
    bootstrap:CString,generation:Arc<AtomicU64>,auto:bool,
}
// The CI harness owns the single neutral, verified snapshot worker and
// declares its fixed loopback mount. This is not a production trust path.
#[cfg(feature="experimental-ci-snapshot-bridge")]
struct CiSnapshotBridge{
    generation:Arc<AtomicU64>,
    qualified_generation:u64,
    permit:admission_watch::RoutePermit,
    benchmark_lock_control:Option<(admission_watch::Publication,PathBuf,[u8;32])>,
}
#[cfg(feature="experimental-ci-snapshot-bridge")]
impl CiSnapshotBridge{
    fn may_route(&self)->bool{
        // The harness starts a sealed worker and attests exactly one
        // startup generation. A later deployment is never re-admitted
        // to that worker. No request can supply or trigger attestation.
        let allowed=if let Some((publisher,file,code))=&self.benchmark_lock_control{
            publisher.snapshot().is_some_and(|view|{
                view.epoch==1&&view.candidates_digest.get(file)==Some(code)
            })
        }else{self.permit.allowed()};
        allowed&&self.generation.load(Ordering::Acquire)==self.qualified_generation
    }
}
impl Persistent{
    #[inline]
    fn generation(&self)->std::io::Result<u64>{
        let epoch=self.generation.load(Ordering::Acquire);
        if epoch==0{Err(std::io::Error::other("persistent observer unavailable"))}else{Ok(epoch)}
    }
}
fn main()->Result<(),Box<dyn std::error::Error>>{
    let mut args:Vec<String>=std::env::args().collect();
    let restart_args=args.clone();
    let restart_cwd=std::env::current_dir()?;
    let restart_env:Vec<_>=std::env::vars_os().collect();
    if args.get(1).map(String::as_str)==Some("reset"){
        return Ok(reset::run(&args[2..])?)
    }
    if args.get(1).map(String::as_str)==Some("deploy"){
        return Ok(deploy_control::cli(&args[2..])?)
    }
    let php_version=unsafe{std::ffi::CStr::from_ptr(pr_php_version())}.to_str()?;
    // Validate a bounded portable subset at actual Zend module startup.
    // Input via stdin, never an arbitrary path, application or extension.
    if args.get(1).map(String::as_str)==Some("--ini-check"){
        use std::io::Read;
        if args.len()!=3||args[2]!=php_version{return Err("usage: tensekai --ini-check EXACT_PHP_VERSION (portable INI on stdin)".into())}
        if unsafe{libc::geteuid()}==0||unsafe{libc::getuid()}==0{return Err("INI check must be unprivileged".into())}
        let mut input=String::new();
        std::io::stdin().lock().take(65537).read_to_string(&mut input)?;
        if input.len()>65536{return Err("INI check input too large".into())}
        let settings=ini_portable::parse(&input)?;
        if settings.is_empty(){return Err("empty INI check".into())}
        let mut extra=String::new();
        let mut expected=Vec::new();
        for (k,v) in settings{
            if !ini_portable::portable(&k)||!ini_portable::valid(&k,&v){
                return Err("unsupported or invalid portable INI directive".into())
            }
            let v=if matches!(k.as_str(),"display_errors"|"log_errors"){
                if matches!(v.to_ascii_lowercase().as_str(),"on"|"true"|"1"){"1".to_owned()}else{"0".to_owned()}
            }else{v};
            extra.push_str(&format!("{k}={v}\n"));
            expected.push((CString::new(k)?,CString::new(v)?));
        }
        let extra=CString::new(extra)?;
        let binary=CString::new(std::env::current_exe()?.to_str().ok_or("invalid binary path")?)?;
        let ini=c("/dev/null");
        std::env::set_var("PHP_INI_SCAN_DIR","");
        std::env::set_current_dir("/")?;
        if unsafe{pr_init(ini.as_ptr(),binary.as_ptr(),0,extra.as_ptr())}!=0{return Err("INI check PHP startup failed".into())}
        let ok=expected.iter().all(|(k,v)|unsafe{pr_ini_matches(k.as_ptr(),v.as_ptr())}==0);
        unsafe{pr_shutdown()};
        if !ok{return Err("PHP startup directive mismatch".into())}
        println!("TENSEKAI_INI_CHECK_OK");
        return Ok(())
    }
    // Management-only mode: no listener, PHP workers, database pools or app code.
    if matches!(args.get(1).map(String::as_str),Some("--ini-inventory"|"--ini-defaults")){
        if args.len()!=2{return Err("usage: tensekai-runtime --ini-inventory | --ini-defaults".into())}
        if unsafe{libc::geteuid()}==0||unsafe{libc::getuid()}==0{return Err("INI inventory must be unprivileged".into())}
        let binary=CString::new(std::env::current_exe()?.to_str().ok_or("invalid binary path")?)?;
        let ini=c("/dev/null");
        std::env::set_var("PHP_INI_SCAN_DIR","");
        std::env::set_current_dir("/")?;
        if unsafe{pr_init(ini.as_ptr(),binary.as_ptr(),0,std::ptr::null())}!=0{return Err("INI inventory PHP startup failed".into())}
        let result=unsafe{pr_ini_inventory(i32::from(args[1]=="--ini-defaults"))};
        unsafe{pr_shutdown()};
        if result!=0{return Err("INI inventory generation failed".into())}
        return Ok(())
    }
    // Disposable compatibility check, never run native extension code as root.
    if matches!(args.get(1).map(String::as_str),Some("--probe-extension"|"--ini-inventory-managed"|"--ini-extension-inventory")){
        let inventory=args[1]!="--probe-extension";
        if args.len()<(if inventory{3}else{6})||args.len()>387||(args.len()-3)%3!=0{return Err("usage: tensekai --probe-extension|--ini-inventory-managed PHP_VERSION [NAME VERSION PATH ...]".into())}
        if unsafe{libc::geteuid()}==0||unsafe{libc::getuid()}==0{return Err("extension probe must be unprivileged".into())}
        if args[2]!=php_version{return Err("probe PHP version mismatch".into())}
        let mut extra=String::new();let mut modules=Vec::new();let mut seen=std::collections::HashSet::new();
        for fields in args[3..].chunks_exact(3){
            let path=&fields[2];
            if path.len()>512||!path.starts_with('/')||!path.ends_with(".so")||!path.bytes().all(|b|b.is_ascii_alphanumeric()||matches!(b,b'/'|b'_'|b'-'|b'.')){return Err("invalid probe module path".into())}
            if !seen.insert(&fields[0]){return Err("duplicate probe module".into())}
            extra.push_str(&format!("extension={path}\n"));
            modules.push((CString::new(fields[0].as_str())?,CString::new(fields[1].as_str())?,CString::new(path.as_str())?));
        }
        let extra=CString::new(extra)?;
        let binary=CString::new(std::env::current_exe()?.to_str().ok_or("invalid binary path")?)?;
        let ini=c("/dev/null");
        std::env::set_var("PHP_INI_SCAN_DIR","");
        if unsafe{pr_init(ini.as_ptr(),binary.as_ptr(),0,extra.as_ptr())}!=0{return Err("probe PHP startup failed".into())}
        let ok=modules.iter().all(|(name,version,module)|unsafe{pr_verify_managed_extension(name.as_ptr(),version.as_ptr(),module.as_ptr())}==0);
        let inventory_ok=!inventory||ok&&unsafe{pr_ini_inventory(0)}==0;
        unsafe{pr_shutdown()};
        if !ok{return Err("probe extension identity or ABI mismatch".into())}
        if !inventory_ok{return Err("managed INI inventory generation failed".into())}
        if !inventory{println!("TENSEKAI_EXTENSION_PROBE_OK");}
        return Ok(())
    }
    if args.len()==2&&args[1]=="--php-version"{println!("{php_version}");return Ok(())}
    if args.get(1).map(String::as_str)==Some("handoff-dispatch"){
        if args.len()<4{return Err("usage: tensekai-runtime handoff-dispatch LOOPBACK:PORT HOST=FD ...".into())}
        let listen=args[2].parse::<SocketAddr>()?;
        let routes=handoff::routes(&args[3..])?;
        return Ok(tokio::runtime::Builder::new_multi_thread().worker_threads(2).enable_all().build()?.block_on(handoff::dispatch(listen,routes))?)
    }
    let app_ipc_sock=if args.get(1).map(String::as_str)==Some("--app-ipc-fd"){
        if !cfg!(feature="probe-owner-integration")||args.len()!=5||args[3]!="--config"||unsafe{libc::geteuid()}==0{return Err("invalid isolated application launch".into())}
        let fd=args[2].parse::<std::os::fd::RawFd>()?;
        let sock=handoff::inherited(fd)?;
        args.drain(1..3);
        Some(sock)
    }else{None};
    let handoff_sock=if args.get(1).map(String::as_str)==Some("--handoff-fd"){
        if args.len()!=5||args[3]!="--config"{return Err("usage: tensekai-runtime --handoff-fd FD --config PATH".into())}
        let fd=args[2].parse::<std::os::fd::RawFd>()?;
        let sock=handoff::inherited(fd)?;
        args.drain(1..3);
        Some(sock)
    }else{None};
    let managed_cli_arg=std::env::var("TENSEKAI_MANAGED_CLI_FD").ok();
    let offer_arg=std::env::var("TENSEKAI_MANAGED_PLAN_OFFER_FD").ok();
    std::env::remove_var("TENSEKAI_MANAGED_CLI_FD");
    std::env::remove_var("TENSEKAI_MANAGED_PLAN_OFFER_FD");
    let managed_scope=if let Some(value)=std::env::var_os("TENSEKAI_MANAGED_SCOPE_FD"){
        std::env::remove_var("TENSEKAI_MANAGED_SCOPE_FD");
        let scope=handoff_sock.as_ref().zip(value.to_str()).and_then(|(handoff,value)|
            managed_scope_wire::consume_inherited(value,std::os::fd::AsRawFd::as_raw_fd(handoff)).ok()
        );
        if scope.is_some(){eprintln!("TENSEKAI_MANAGED_SCOPE_RECEIVED readiness=unverified");}
        else{eprintln!("TENSEKAI_MANAGED_SCOPE_REFUSED retained=classic-admission");}
        scope.map(|scope|{
            let handoff=std::os::fd::AsRawFd::as_raw_fd(handoff_sock.as_ref().expect("verified scope handoff"));
            let scope_fd=value.to_str().and_then(|s|s.parse().ok()).unwrap_or(-1);
            let cli=managed_cli_arg.as_deref().and_then(|s|admission_shadow::pinned_cli(s,&[handoff,scope_fd]).ok());
            let cli_fd=cli.as_ref().map(std::os::fd::AsRawFd::as_raw_fd).unwrap_or(-1);
            let offer=offer_arg.as_deref().and_then(|s|managed_plan_wire::inherited(s,&[handoff,scope_fd,cli_fd]).ok());
            (scope,cli,offer)
        })
    }else{None};
    let public_tls=match std::env::var_os("TENSEKAI_PUBLIC_TLS_HANDOFF"){
        None=>false,
        Some(flag) if flag=="1"&&handoff_sock.is_some()&&std::env::var("TENSEKAI_HANDOFF_READY_ACK").as_deref()==Ok("1")=>true,
        Some(_)=>return Err("public TLS requires managed handoff".into())
    };
    std::env::remove_var("TENSEKAI_PUBLIC_TLS_HANDOFF");
    let quic_relay=match std::env::var_os("TENSEKAI_QUIC_RELAY_FD"){
        None=>None,
        Some(fd) if public_tls&&handoff_sock.is_some()=>{
            let fd=fd.to_str().ok_or("invalid QUIC relay fd")?.parse::<std::os::fd::RawFd>()?;
            use std::os::fd::AsRawFd;
            if handoff_sock.as_ref().is_some_and(|s|s.as_raw_fd()==fd){return Err("duplicate QUIC relay descriptor".into())}
            Some(quic_socket::bootstrap(handoff::inherited(fd)?)?)
        },
        Some(_)=>return Err("QUIC relay requires managed public TLS handoff".into())
    };
    std::env::remove_var("TENSEKAI_QUIC_RELAY_FD");
    let public_http=match std::env::var_os("TENSEKAI_PUBLIC_HTTP_HANDOFF"){
        None=>false,
        Some(flag) if flag=="1"&&handoff_sock.is_some()&&!public_tls&&std::env::var("TENSEKAI_HANDOFF_READY_ACK").as_deref()==Ok("1")=>true,
        Some(_)=>return Err("public HTTP requires managed handoff".into())
    };
    std::env::remove_var("TENSEKAI_PUBLIC_HTTP_HANDOFF");
    let dual_http=match std::env::var_os("TENSEKAI_DUAL_HTTP_HANDOFF"){
        None=>None,
        Some(value) if public_tls&&!public_http=>Some(value.to_str().ok_or("invalid dual HTTP endpoint")?.parse::<SocketAddr>()?),
        Some(_)=>return Err("dual HTTP requires managed public TLS handoff".into())
    };
    std::env::remove_var("TENSEKAI_DUAL_HTTP_HANDOFF");
    let dual_acme=match std::env::var_os("TENSEKAI_DUAL_ACME_WEBROOT"){
        None=>None,
        Some(value) if dual_http.is_some()=>{
            let dir=acme_files::challenge_dir(&PathBuf::from(value))?;
            // Fail readiness if the isolated identity cannot traverse/read the
            // dedicated root-owned directory. Certbot writes public tokens.
            std::fs::read_dir(&dir)?;
            Some(Arc::new(dir))
        },
        Some(_)=>return Err("dual ACME requires managed dual transport".into())
    };
    std::env::remove_var("TENSEKAI_DUAL_ACME_WEBROOT");
    let pending_tls=match std::env::var_os("TENSEKAI_INITIAL_TLS_PENDING"){
        None=>false,
        Some(flag) if flag=="1"&&dual_http.is_some()&&dual_acme.is_some()=>true,
        Some(_)=>return Err("initial TLS pending requires managed dual ACME transport".into())
    };
    std::env::remove_var("TENSEKAI_INITIAL_TLS_PENDING");
    if let Some(expected)=std::env::var_os("TENSEKAI_EXPECTED_PHP_VERSION"){
        if handoff_sock.is_none()||expected.to_str()!=Some(php_version){return Err("embedded PHP version does not match registered runtime".into())}
        std::env::remove_var("TENSEKAI_EXPECTED_PHP_VERSION");
    }
    if matches!(args.get(1).map(String::as_str),Some("serve"|"check-sites")){
        if args.len()!=4 || args[2]!="--config"{return Err("usage: tensekai-runtime serve|check-sites --config PATH".into())}
        let path=std::fs::canonicalize(&args[3])?;
        if args[1]=="check-sites"{edge::check(&path)?;println!("Tensekai virtual host config OK");return Ok(())}
        return tokio::runtime::Builder::new_multi_thread().enable_all().build()?.block_on(edge::run(path));
    }
    if args.get(1).map(String::as_str)==Some("mysql-proxy") {
        if args.len()!=2 {return Err("mysql-proxy accepts configuration via environment only".into())}
        return Ok(tokio::runtime::Builder::new_multi_thread().worker_threads(2).enable_all().build()?.block_on(tensekai_runtime::mysql_wire::run_from_env())?);
    }
    if args.get(1).map(String::as_str)==Some("--check-config"){
        if args.len()!=3{return Err("usage: tensekai-runtime --check-config PATH".into())}
        let checked=config::load(&["--config".into(),args[2].clone()])?;
        if checked.persistent && checked.persistent_bootstrap.is_some(){return Err("conflicting persistent settings".into())}
        if checked.persistent || checked.persistent_bootstrap.is_some(){
            if checked.entrypoints.len()!=1 || checked.entrypoints[0].0!="/index.php"{return Err("persistent mode requires /index.php".into())}
            let marker=checked.root.join(".tensekai-generation");
            if !std::fs::symlink_metadata(marker)?.is_file(){return Err("invalid persistent generation marker".into())}
            if let Some(path)=checked.persistent_bootstrap{
                let path=std::fs::canonicalize(checked.root.join(path))?;
                if !path.is_file() || !path.starts_with(&checked.root) || path.starts_with(&checked.public) || path.extension().and_then(|s|s.to_str())!=Some("php"){return Err("invalid legacy persistent bootstrap".into())}
            }
        }
        println!("Tensekai configuration paths and schema OK (not a PHP/TLS execution test)");
        return Ok(())
    }
    if args.iter().any(|x|x=="--help"||x=="-h"){
        println!("Usage: tensekai-runtime serve --config PATH (virtual hosts)\n       tensekai-runtime check-sites --config PATH\n       tensekai-runtime --config PATH\n       tensekai-runtime deploy refresh --root ABSOLUTE_DIRECTORY --socket PRIVATE_SOCKET\n       tensekai-runtime [application directory] [port] [PHP threads] [max in-flight PHP requests]\nDefault: applications/demo 8080 available CPU threads, max(128, threads*4) in-flight");return Ok(())
    }
    let config::Config{listen:local,threads,inflight,root,observer_root,public,entrypoints,application_roots,ini,locked_ini,required_extensions,extensions,forward_authorization,persistent_bootstrap,persistent: mut inline_persistent,mut persistent_auto,isekai,restore_verify_interval,restore_verify_step,persistent_watch_exclude,tls,reject_expired,static_policy,hosts,access,connections,requests,basic_auth,response,hotlink,bandwidth,http2_max_streams,http3,logging,proxy:mut proxy,private_delivery}=config::load_mode(&args[1..],public_tls,public_http,pending_tls)?;
    if handoff_sock.is_some()&&(http3.is_some()!=quic_relay.is_some()){return Err("HTTP/3 managed configuration and inherited relay must agree".into())}
    if handoff_sock.is_some()&&hosts.is_empty(){return Err("experimental handoff requires explicit site hosts".into())}
    let deploy_socket=std::env::var_os("TENSEKAI_DEPLOY_CONTROL_SOCKET").map(PathBuf::from);
    std::env::remove_var("TENSEKAI_DEPLOY_CONTROL_SOCKET");
    if deploy_socket.is_some()&&handoff_sock.is_some(){return Err("standalone deploy control is not a managed supervisor endpoint".into())}
    let inspector_php=std::env::var_os("TENSEKAI_EXPERIMENTAL_INSPECTOR_PHP").map(PathBuf::from);
    std::env::remove_var("TENSEKAI_EXPERIMENTAL_INSPECTOR_PHP");
    if inspector_php.is_some()&&handoff_sock.is_some(){return Err("admission observer shadow is standalone only".into())}
    let public_relative=public.strip_prefix(&root)?;
    // Every approved public script gets its own nearest explicit Madosho scope.
    // A malformed/false child declaration is a boundary, never inherit past it.
    let mount_scopes:HashMap<String,(PathBuf,Option<String>)>=entrypoints.iter().map(|(name,file)|{
        let explicit=application_roots.iter().filter(|(prefix,_)|
            name.as_str()==prefix.as_str()||name.strip_prefix(prefix.as_str()).is_some_and(|tail|tail.starts_with('/')))
            .max_by_key(|(prefix,_)|prefix.len()).map(|(_,path)|path);
        let mode=if let Some(path)=explicit{
            path.strip_prefix(&root).expect("validated application root").join("Madosho")
        }else{
            let mut dir=file.parent().expect("script parent").strip_prefix(&root).expect("validated public script").to_owned();
            loop{
                let mode=dir.join("Madosho");
                match std::fs::symlink_metadata(root.join(&mode)){
                    Ok(_)=>break mode,
                    Err(e) if e.kind()==std::io::ErrorKind::NotFound=>{},
                    Err(_)=>break mode,
                }
                if dir.as_os_str().is_empty(){break PathBuf::from("Madosho")}
                dir.pop();
            }
        };
        let private=explicit.map(|path|path.to_str().expect("validated UTF-8").to_owned());
        (name.clone(),(mode,private))
    }).collect();
    // Block process-control signals before spawning the private fleet or
    // diagnostic observer. Every runtime thread must inherit this mask.
    let shutdown_fd=shutdown::reserve()?;
    if let Some((scope,cli,channel))=managed_scope{
        let approved_modes:HashMap<_,_>=entrypoints.iter().map(|(name,path)|{
            let mode=mount_scopes.get(name).map(|(mode,_)|mode.clone()).unwrap_or_else(||"Madosho".into());
            (path.strip_prefix(&root).expect("approved relative script").to_owned(),mode)
        }).collect();
        let wordpress_front = entrypoints.iter().find(|(url,_)|url=="/index.php")
            .and_then(|(_,path)|path.strip_prefix(&root).ok()).map(Path::to_owned);
        let root=root.clone();
        let version=php_version.to_owned();
        // Diagnostic only. No HTTP probes and nothing in this thread can
        // publish live routing or claim that bootstrap isolation is safe.
        if unsafe{libc::geteuid()}!=0{
            let spawned=std::thread::Builder::new().name("tensekai-managed-file-proof".into()).spawn(move||{
                let prepared=deployment_scope::Manifest::parse(&scope.manifest).ok().and_then(|manifest|{
                    if manifest.owner_profile()==deployment_scope::OwnerProfile::WordPressEarlyFrontend
                        &&wordpress_front.as_deref()!=Some(manifest.entrypoint()){
                        return None;
                    }
                    let root=std::fs::File::open(root).ok()?;
                    let mode_path=approved_modes.get(manifest.entrypoint())?;
                    let inputs=admission_watch::prepare_managed_inputs_at(&root,&manifest,mode_path)?;
                    let entry=inputs.bytes_for(manifest.entrypoint()).filter(|b|!b.is_empty())?;
                    Some((root,inputs,entry,manifest.owner_profile(),manifest.entrypoint_digest()))
                });
                if let Some((root,inputs,entry,profile,source))=prepared{
                    eprintln!("TENSEKAI_MANAGED_FILE_PINS_OK inputs=sealed readiness=unverified");
                    if let Some(token)=profile.wordpress_offer(){
                        if inputs.still_current(&root){
                            if let Some(channel)=channel{
                                let offer=managed_plan_wire::Offer{
                                    scope:scope.scope,source,plan:token,
                                };
                                if offer.send(channel).is_ok(){
                                    eprintln!("TENSEKAI_MANAGED_WORDPRESS_PROFILE_OFFERED readiness=unverified retained=classic-admission");
                                }
                            }
                        }
                        return;
                    }
                    if let Some(cli)=cli{
                        let plan=admission_shadow::bind_neutral_plan(&cli,&version,&entry,scope.scope);
                        if let Some(plan)=plan.filter(|_|inputs.still_current(&root)){
                            if let Some(channel)=channel{
                                match plan.send(channel){
                                    Ok(())=>eprintln!("TENSEKAI_MANAGED_NEUTRAL_PLAN_OK readiness=unverified"),
                                    Err(_)=>eprintln!("TENSEKAI_MANAGED_PLAN_OFFER_UNAVAILABLE retained=classic-admission"),
                                }
                            }else{
                                eprintln!("TENSEKAI_MANAGED_NEUTRAL_PLAN_OK readiness=unverified");
                            }
                        }else{eprintln!("TENSEKAI_MANAGED_NEUTRAL_PLAN_REFUSED retained=classic-admission");}
                    }
                }else{eprintln!("TENSEKAI_MANAGED_FILE_PINS_REFUSED retained=classic-admission");}
            });
            if spawned.is_err(){eprintln!("TENSEKAI_MANAGED_FILE_PINS_UNAVAILABLE retained=classic-admission");}
        }
    }
    let handoff_hosts=hosts.clone();
    let public_fd=Arc::new(std::fs::File::open(&public)?);
    if !public_fd.metadata()?.is_dir(){return Err("public root must be directory".into())}
    let scripts:HashMap<_,_>=entrypoints.into_iter().map(|(name,path)|{
        let filename=path.to_str().expect("validated UTF-8").to_owned();
        let (mode_path,application_root)=mount_scopes.get(&name).cloned()
            .unwrap_or_else(||("Madosho".into(),None));
        use sha2::{Digest,Sha256};
        let db_scope_id: [u8;32]=Sha256::digest(filename.as_bytes()).into();
        (name.clone(),Arc::new(Script{name, native:c(&filename), filename,application_root,mode_path,db_scope_id}))
    }).collect();
    let default_script=scripts.get("/index.php").cloned();
    let mounts=routing::MountTable::from_entrypoints(scripts.iter().map(|(name,script)|(name.clone(),script.clone())));
    // New snapshot admission is independent of fixture selectors. A local
    // Madosho and a real official Composer front controller are both required.
    // First production qualification is confined to one unprivileged app
    // process; mixed mounts are left on Classic until separately qualified.
    let selected_snapshot_script=if scripts.len()==1{scripts.values().next().cloned()}else{default_script.clone()};
    // Public ingress retains its qualified HTTP/TLS parent. An admitted
    // single application uses the same private child boundary as mixed
    // mounts; never relax direct snapshot transport requirements.
    let private_app_transport=public_tls||public_http||pending_tls;
    let require_k128_deploy=match std::env::var_os("TENSEKAI_REQUIRE_K128_DEPLOY"){
        None=>false,
        Some(v) if v=="1"&&handoff_sock.is_some()&&std::env::var("TENSEKAI_HANDOFF_READY_ACK").as_deref()==Ok("1")=>true,
        Some(_)=>return Err("K128 deployment requires authenticated managed startup".into())
    };
    std::env::remove_var("TENSEKAI_REQUIRE_K128_DEPLOY");
    // An immutable public generation must prove that its single private
    // snapshot child has completed all 32 prewarmed worlds per owner.
    let strict_app_fleet=require_k128_deploy&&private_app_transport;
    let mut snapshot_input=None;
    if cfg!(feature="probe-owner-integration")&&std::env::var_os("TENSEKAI_CI_PROBE_OWNER").is_none() {
        if let Some(script)=selected_snapshot_script.as_ref(){
            let root_fd=std::fs::File::open(&root)?;
            if let Some(requested)=admission_watch::snapshot_mode_requested(&root_fd,&script.mode_path){
                inline_persistent=false;persistent_auto=false;
                if requested&&scripts.len()==1&&!private_app_transport&&unsafe{libc::geteuid()}!=0{
                    use std::os::unix::fs::MetadataExt;
                    let executable=std::fs::canonicalize(std::env::current_exe()?)?;
                    let runtime_dir=executable.parent().ok_or("runtime directory")?;
                    // Installed releases and managed runtime catalogs ship php-cli.
                    // Qualification archives retain their historic php filename.
                    let packaged_cli=runtime_dir.join("php-cli");
                    let cli=match std::fs::symlink_metadata(&packaged_cli){
                        Ok(_)=>packaged_cli,
                        Err(e) if e.kind()==std::io::ErrorKind::NotFound=>runtime_dir.join("php"),
                        Err(e)=>return Err(e.into()),
                    };
                    let cli=std::fs::canonicalize(cli).ok().filter(|p|!p.starts_with(&root));
                    if let Some(cli)=cli.filter(|p|std::fs::metadata(p).is_ok_and(|meta|
                        meta.is_file()&&(meta.uid()==0||meta.uid()==unsafe{libc::geteuid()})&&meta.mode()&0o6022==0&&meta.mode()&0o111!=0)){
                        let relative=Path::new(&script.filename).strip_prefix(&root)?;
                        if let Some(declaration)=admission_watch::discover_snapshot(&root_fd,&script.mode_path,relative,&cli){
                            println!("TENSEKAI_SNAPSHOT_DECLARED adapter={} entrypoint={}",declaration.adapter,script.name);
                            inline_persistent=true;
                            snapshot_input=Some((root_fd,declaration));
                        }
                    }
                }
            }
        }
    }
    // The satellite retains its ordinary Classic owner and routes approved
    // Isekai entrypoints to private children. One-app fast path is unchanged.
    #[cfg(feature="probe-owner-integration")]
    let app_fleet=if (scripts.len()>1||private_app_transport)&&app_ipc_sock.is_none()&&std::env::var_os("TENSEKAI_CI_PROBE_OWNER").is_none()&&unsafe{libc::geteuid()}!=0{
        use std::os::unix::fs::MetadataExt;
        let executable=std::fs::canonicalize(std::env::current_exe()?)?;
        let runtime_dir=executable.parent().ok_or("runtime directory")?;
                    // Installed releases and managed runtime catalogs ship php-cli.
                    // Qualification archives retain their historic php filename.
                    let packaged_cli=runtime_dir.join("php-cli");
                    let cli=match std::fs::symlink_metadata(&packaged_cli){
                        Ok(_)=>packaged_cli,
                        Err(e) if e.kind()==std::io::ErrorKind::NotFound=>runtime_dir.join("php"),
                        Err(e)=>return Err(e.into()),
                    };
        let cli=std::fs::canonicalize(cli).ok().filter(|p|!p.starts_with(&root)&&std::fs::metadata(p).is_ok_and(|meta|
            meta.is_file()&&(meta.uid()==0||meta.uid()==unsafe{libc::geteuid()})&&meta.mode()&0o6022==0&&meta.mode()&0o111!=0));
        let root_fd=std::fs::File::open(&root)?;
        let mut specs=Vec::new();
        if let Some(cli)=cli{
            let mut ordered:Vec<_>=scripts.values().collect();ordered.sort_by(|a,b|a.name.cmp(&b.name));
            for script in ordered{
                let relative=Path::new(&script.filename).strip_prefix(&root)?;
                let Some(decl)=admission_watch::discover_snapshot(&root_fd,&script.mode_path,relative,&cli)else{continue};
                if !decl.still_current(&root_fd){return Err("isolated app admission changed".into())}
                if threads>4||ini.is_none()||http3.is_some()||private_delivery.is_some()||proxy.is_some()||
                    !extensions.is_empty()||!required_extensions.is_empty()||!locked_ini.is_empty()||deploy_socket.is_some()||
                    persistent_bootstrap.is_some()||std::env::var_os("TENSEKAI_EXPERIMENTAL_PERSISTENT_BOOTSTRAP").is_some(){
                    return Err("mixed Isekai requires qualified buffered child configuration".into())
                }
                let width=isekai.map_or(32,|v|v.count);
                if width<2||isekai.is_some_and(|v|v.prewarm_count()!=v.count){return Err("mixed Isekai requires prewarmed worlds".into())}
                if strict_app_fleet&&(width!=32||scripts.len()!=1){return Err("public K128 requires one registered application and 32 prewarmed worlds per owner".into())}
                let q=|s:&str|serde_json::to_string(s).expect("JSON string");
                let qs=|p:&Path|p.to_str().map(q).ok_or("invalid configuration path");
                let mut child=format!("[server]\nlisten=\"127.0.0.1:18080\"\nphp_threads={threads}\nmax_inflight={}\n[application]\nroot={}\npublic={}\nobserver_root={}\n[php]\nini={}\npersistent=true\nentrypoints=[{}]\nforward_authorization={}\nrestore_verify_interval={}\nrestore_verify_step={}\n",
                    threads*width,qs(&root)?,qs(public_relative)?,qs(&observer_root)?,qs(ini.as_ref().unwrap())?,q(&script.name),forward_authorization,restore_verify_interval,restore_verify_step);
                let excludes=persistent_watch_exclude.iter().map(|p|qs(p)).collect::<Result<Vec<_>,_>>()?;
                child.push_str(&format!("persistent_watch_exclude=[{}]\n",excludes.join(",")));
                child.push_str(&format!("[php.isekai]\ncount={width}\nprewarm={width}\nadaptive=false\n"));
                if let Some(path)=script.application_root.as_ref(){
                    let p=Path::new(path).strip_prefix(&root)?;
                    let (mount,_) = application_roots.iter().filter(|(key,_)|script.name.starts_with(&format!("{key}/"))).max_by_key(|(key,_)|key.len()).ok_or("missing private root mount")?;
                    child.push_str(&format!("[php.application_roots]\n{}={}\n",q(mount),qs(p)?));
                }
                println!("TENSEKAI_INTERNAL_APP_DECLARED adapter={} entrypoint={}",decl.adapter,script.name);
                specs.push(app_fleet::Spec{script:script.name.clone(),config:child});
            }
        }
        if strict_app_fleet&&specs.len()!=1{return Err("public K128 requires exactly one admitted private snapshot".into())}
        if specs.is_empty(){None}else{
            inline_persistent=false;persistent_auto=false;
            let child_env=restart_env.iter().filter(|(key,_)|key.to_str().is_some_and(app_fleet::child_env_allowed)).cloned().collect();
            Some(Arc::new(app_fleet::Fleet::start(specs,executable,child_env,strict_app_fleet)?))
        }
    }else{None};
    #[cfg(feature="probe-owner-integration")]
    let has_app_fleet=app_fleet.is_some();
    #[cfg(not(feature="probe-owner-integration"))]
    let has_app_fleet=false;
    // An admitted fleet has already consumed the configured topology in its
    // private child configuration. The ordinary public parent is not a local
    // experimental Fixed32 owner. Keep the original guard for every other
    // configuration; child startup independently checks the real topology.
    let isekai=if has_app_fleet{None}else{isekai};
    let legacy_persistent=std::env::var_os("TENSEKAI_EXPERIMENTAL_PERSISTENT_BOOTSTRAP").map(PathBuf::from);
    if persistent_bootstrap.is_some() && legacy_persistent.is_some(){
        return Err("set either php.persistent_bootstrap or the legacy environment variable, not both".into())
    }
    let legacy_path=persistent_bootstrap.or(legacy_persistent);
    let legacy_configured=legacy_path.is_some();
    if persistent_auto&&legacy_path.is_some(){
        return Err("experimental automatic registration conflicts with legacy bootstrap".into())
    }
    if inline_persistent && legacy_path.is_some(){
        return Err("php.persistent cannot be combined with a legacy separate bootstrap".into())
    }
    let persistent=if inline_persistent || legacy_path.is_some() {
        if scripts.len()!=1 || (snapshot_input.is_none()&&default_script.is_none()){return Err("persistent mode requires one admitted snapshot entrypoint or legacy /index.php".into())}
        let path=if inline_persistent {
            let script=if snapshot_input.is_some(){selected_snapshot_script.as_ref()}else{default_script.as_ref()};
            PathBuf::from(&script.ok_or("missing persistent script")?.filename)
        } else {
            let path=std::fs::canonicalize(root.join(legacy_path.unwrap()))?;
            if !path.is_file() || !path.starts_with(&root) || path.starts_with(&public) || path.extension().and_then(|x|x.to_str())!=Some("php"){return Err("legacy persistent bootstrap must be a private PHP file".into())}
            path
        };
        // Official Madosho builds use Observer-owned generations; only legacy persistent bootstraps require a deploy marker.
        if snapshot_input.is_none()&&!std::fs::symlink_metadata(root.join(".tensekai-generation"))?.is_file(){return Err("invalid persistent generation marker".into())}
        let p=Persistent{bootstrap:c(path.to_str().ok_or("invalid bootstrap path")?),generation:Arc::new(AtomicU64::new(0)),auto:false};
        println!("TENSEKAI_PERSISTENT_EXPERIMENTAL mode={}, recycle=10000",if inline_persistent{"index"}else{"legacy"});
        Some(Arc::new(p))
    }else if persistent_auto{
        for script in scripts.values(){
            let relative=Path::new(&script.filename).strip_prefix(&root)?;
            if persistent_watch_exclude.iter().any(|p|relative.starts_with(p)){return Err("automatic registration entrypoint cannot be excluded from observer".into())}
        }
        Some(Arc::new(Persistent{bootstrap:c(""),generation:Arc::new(AtomicU64::new(0)),auto:true}))
    }else{None};
    if deploy_socket.is_some()&&persistent.is_some(){return Err("standalone deploy control currently requires Classic".into())}
    let manifest=std::env::var("TENSEKAI_MANAGED_EXTENSIONS").unwrap_or_default();
    std::env::remove_var("TENSEKAI_MANAGED_EXTENSIONS");
    if manifest.len()>100*1024{return Err("managed extension manifest too large".into())}
    let mut managed=Vec::new();let mut extra_ini=String::new();let mut selected=std::collections::HashSet::new();
    for line in manifest.lines(){
        let fields:Vec<_>=line.split('\t').collect();
        if fields.len()!=3||fields[2].len()>512||!fields[2].starts_with('/')||!fields[2].ends_with(".so")||!fields[2].bytes().all(|b|b.is_ascii_alphanumeric()||matches!(b,b'/'|b'_'|b'-'|b'.')){return Err("invalid managed extension manifest".into())}
        if fields[0].is_empty()||fields[0].len()>128||!fields[0].bytes().all(|b|b.is_ascii_lowercase()||b.is_ascii_digit()||b==b'_')||!selected.insert(fields[0])||selected.len()>128{return Err("invalid or duplicate managed extension manifest name".into())}
        extra_ini.push_str(&format!("extension={}\n",fields[2]));
        managed.push((CString::new(fields[0])?,CString::new(fields[1])?,CString::new(fields[2])?));
    }
    if extensions.iter().any(|n|!selected.contains(n.as_str()))||(!managed.is_empty()&&(handoff_sock.is_none()||extensions.is_empty())){return Err("managed extensions require approved master selection".into())}
    let extra_ini=CString::new(extra_ini)?;
    let php_enabled=ini.is_some();
    // Only the qualified standalone native adapter selects the consolidated core.
    // Structural discovery remains diagnostic, not authorization to reuse a world.
    // A loopback TLS listener and the supervisor's acknowledged loopback
    // handoff use the same single-application request/owner boundary.
    // Public, pending TLS, QUIC, unacknowledged handoff are still excluded.
    let core_transport=local.ip().is_loopback()&&!public_tls&&!public_http
        &&!pending_tls&&http3.is_none()
        &&(handoff_sock.is_none()||(std::env::var("TENSEKAI_HANDOFF_READY_ACK").as_deref()==Ok("1")&&std::env::var("TENSEKAI_SNAPSHOT_RESTART").as_deref()==Ok("1")));
    let production_width=isekai.map_or(32,|v|v.count);
    let production_snapshot=snapshot_input.is_some();
    let dynamic_pg=std::env::var("TENSEKAI_EXPERIMENTAL_DYNAMIC_PG").as_deref()==Ok("1");
    let dynamic_mysql=std::env::var("TENSEKAI_EXPERIMENTAL_DYNAMIC_MYSQL").as_deref()==Ok("1");
    let dynamic_db=dynamic_pg||dynamic_mysql;
    // A root-created supervisor socketpair is the kernel-authenticated
    // boundary; arbitrary environment variables alone never admit this arm.
    let managed_db=match std::env::var_os("TENSEKAI_MANAGED_DB"){
        None=>false,
        Some(v) if v=="1"&&dynamic_db&&handoff_sock.is_some()&&app_ipc_sock.is_none()
            &&unsafe{libc::geteuid()}!=0&&std::env::var("TENSEKAI_HANDOFF_READY_ACK").as_deref()==Ok("1")
            &&!public_tls&&!public_http&&!pending_tls&&http3.is_none()=>{
            use std::os::fd::AsRawFd;
            let mut peer=libc::ucred{pid:0,uid:u32::MAX,gid:u32::MAX};
            let mut len=std::mem::size_of::<libc::ucred>() as libc::socklen_t;
            let fd=handoff_sock.as_ref().expect("managed database socket").as_raw_fd();
            if unsafe{libc::getsockopt(fd,libc::SOL_SOCKET,libc::SO_PEERCRED,(&mut peer as *mut libc::ucred).cast(),&mut len)}!=0||
                len as usize!=std::mem::size_of::<libc::ucred>()||peer.uid!=0||peer.pid<=1{
                return Err("automatic managed database pool requires root supervisor peer".into())
            }
            true
        },
        Some(_)=>return Err("automatic managed database requires isolated supervisor qualification".into()),
    };
    std::env::remove_var("TENSEKAI_MANAGED_DB");
    // Standalone CI and a single registered application under an authenticated
    // local supervisor are the only permitted snapshot pool profiles.
    // Public transports and multi-application fleets remain unqualified.
    let dynamic_snapshot=match std::env::var_os("TENSEKAI_CI_DYNAMIC_DB_ISEKAI"){
        None=>managed_db&&production_snapshot&&core_transport&&!has_app_fleet&&scripts.len()==1,
        Some(v) if v=="1"&&!managed_db&&production_snapshot&&std::env::var("GITHUB_ACTIONS").as_deref()==Ok("true")
            &&local.ip().is_loopback()&&handoff_sock.is_none()&&app_ipc_sock.is_none()
            &&!public_tls&&!public_http&&!pending_tls&&http3.is_none()
            &&(std::env::var("TENSEKAI_EXPERIMENTAL_DYNAMIC_MYSQL").as_deref()==Ok("1")||
               std::env::var("TENSEKAI_EXPERIMENTAL_DYNAMIC_PG").as_deref()==Ok("1"))=>true,
        Some(_)=>return Err("automatic Isekai qualification requires isolated registered snapshot".into()),
    };
    if app_ipc_sock.is_some()&&!production_snapshot{return Err("internal app admission no longer qualified".into())}
    if production_snapshot&&(!core_transport||!php_enabled||
        !(1..=4).contains(&threads)||!(2..=32).contains(&production_width)||
        isekai.is_some_and(|v|v.prewarm_count()!=v.count)||inflight<threads*production_width||
        !managed.is_empty()||proxy.is_some()||private_delivery.is_some()||!locked_ini.is_empty()||
        !required_extensions.is_empty()||deploy_socket.is_some()||legacy_configured){
        return Err("Snapshot profile requires the qualified isolated single-application buffered deployment".into())
    }
    if production_snapshot&&std::env::vars_os().any(|(k,_)|k.to_str().is_some_and(|k|
        (k.starts_with("TENSEI_")||k.starts_with("TENSEKAI_CI_")||k.starts_with("TENSEKAI_PROBE_")||
        k.starts_with("TENSEKAI_EXPERIMENTAL_")||k.starts_with("TENSEKAI_CORE_")||k.starts_with("TENSEKAI_HTTP_K128"))
        &&!(dynamic_snapshot&&matches!(k,"TENSEKAI_CI_DYNAMIC_DB_ISEKAI"|"TENSEKAI_EXPERIMENTAL_DYNAMIC_MYSQL"|"TENSEKAI_EXPERIMENTAL_DYNAMIC_PG")))){
        return Err("Snapshot profile rejects experimental runtime overrides".into())
    }
    let probe_owner=production_snapshot||match std::env::var_os("TENSEKAI_CI_PROBE_OWNER"){
        None=>false,
        Some(v) if v=="1"&&cfg!(feature="probe-owner-integration")
            &&std::env::var("GITHUB_ACTIONS").as_deref()==Ok("true")
            &&local.ip().is_loopback()&&handoff_sock.is_none()&&tls.is_none()
            &&!public_http&&!public_tls&&!pending_tls&&http3.is_none()
            &&inline_persistent&&php_enabled&&(1..=4).contains(&threads)&&inflight==128
            &&isekai.is_none()&&managed.is_empty()&&proxy.is_none()&&private_delivery.is_none()
            &&locked_ini.is_empty()&&required_extensions.is_empty()&&deploy_socket.is_none()
            &&matches!(std::env::var("TENSEI_RESET_MODE").as_deref(),Ok("tracked-verified"|"tracked"))
            &&std::env::var("TENSEI_TRACKED_EPOCH").as_deref()==Ok("128")
            &&!std::env::vars_os().any(|(k,_)|k.to_str().is_some_and(|k|
                k.starts_with("TENSEKAI_PROXY_")||k.starts_with("TENSEKAI_MYSQL_HANDLE_")||
                k=="TENSEKAI_EXPERIMENTAL_MYSQL_PROXY"||k=="TENSEKAI_MYSQL_OWNER_RESET_EXPERIMENT"||
                (k.starts_with("TENSEKAI_NATIVE_")&&!matches!(k,
                    "TENSEKAI_NATIVE_PHYSICAL"|"TENSEKAI_NATIVE_BATCH_RESET"|
                    "TENSEKAI_NATIVE_MYSQL_SYNC_RESET"|"TENSEKAI_NATIVE_MYSQL_POLL_READ"))||
                k.starts_with("TENSEKAI_EXPERIMENTAL_")||k.starts_with("TENSEKAI_CORE_")||
                k.starts_with("TENSEKAI_HTTP_K128")||k.starts_with("TENSEI_CI_")||
                k.starts_with("TENSEI_FIXTURE_")||k=="TENSEI_REQUIRE_VERIFIED_FIXTURE"||
                k=="TENSEI_Z2_PRIME"||k=="TENSEI_DIAG_COST"))=>true,
        Some(_)=>return Err("probe owner integration requires the restricted K128 CI fixture".into())
    };
    if !probe_owner&&!has_app_fleet&&(restore_verify_interval!=1024||restore_verify_step!=1){
        return Err("restore verification tuning requires the original owner CI benchmark".into())
    }
    let probe_mysql_scheduler=(production_snapshot||std::env::var_os("TENSEKAI_PROBE_FIBER_SLOTS").is_some())
        &&(std::env::var("TENSEKAI_MYSQL_POOL_COUNT").as_deref()==Ok("1")||
            dynamic_snapshot&&std::env::var("TENSEKAI_EXPERIMENTAL_DYNAMIC_MYSQL").as_deref()==Ok("1"));
    let multi_scheduler=match std::env::var_os("TENSEKAI_CI_MULTI_OWNER_SCHEDULER"){
        None=>false,
        Some(v) if v=="1" && std::env::var("GITHUB_ACTIONS").as_deref()==Ok("true")
            && std::env::var_os("TENSEKAI_PROBE_FIBER_SLOTS").is_some()=>true,
        Some(_)=>return Err("multi-owner scheduler is qualification only".into())
    };
    std::env::remove_var("TENSEKAI_CI_MULTI_OWNER_SCHEDULER");
    if let Some(backend)=std::env::var_os("TENSEKAI_PROBE_WAIT_BACKEND"){
        if !probe_owner||std::env::var_os("TENSEKAI_PROBE_FIBER_SLOTS").is_none()
            ||!matches!(backend.to_str(),Some("tokio"|"local"|"reactor")){
            return Err("probe readiness backend requires qualified scheduler".into());
        }
    }

    let historic_scheduler=match std::env::var_os("TENSEKAI_PROBE_HISTORIC_SCHEDULER"){
        None=>false,
        Some(v) if v=="1" && probe_owner
            && std::env::var("GITHUB_ACTIONS").as_deref()==Ok("true")
            && std::env::var_os("TENSEKAI_PROBE_FIBER_SLOTS").is_some()
            && std::env::var("TENSEI_RESET_MODE").as_deref()==Ok("tracked")=>true,
        Some(_)=>return Err("historical scheduler profile is CI qualification only".into())
    };
    if let Some(threshold)=std::env::var_os("TENSEKAI_CI_DEMAND_IO_US"){
        if !probe_owner||std::env::var("GITHUB_ACTIONS").as_deref()!=Ok("true")
            ||std::env::var_os("TENSEKAI_PROBE_FIBER_SLOTS").is_none()
            ||!matches!(std::env::var("TENSEKAI_PROBE_WAIT_BACKEND").as_deref(),Ok("local"|"reactor"))
            ||!threshold.to_str().and_then(|s|s.parse::<u64>().ok()).is_some_and(|v|(1..=10000).contains(&v)){
            return Err("demand I/O requires qualified local scheduler and bounded threshold".into());
        }
    }
    if let Some(flag)=std::env::var_os("TENSEKAI_CI_PREBORN_FIBER"){
        if flag!="1"||!probe_owner||std::env::var("GITHUB_ACTIONS").as_deref()!=Ok("true")
            ||std::env::var_os("TENSEKAI_PROBE_FIBER_SLOTS").is_none(){
            return Err("preborn Fiber requires qualified scheduler".into());
        }
    }
    if let Some(width)=std::env::var_os("TENSEKAI_PROBE_FIBER_SLOTS"){
        let pg_count=std::env::var_os("TENSEKAI_PG_POOL_COUNT");
        let mysql_count=std::env::var_os("TENSEKAI_MYSQL_POOL_COUNT");
        let pg=pg_count.as_ref().is_some_and(|v|v=="1");
        let mysql=mysql_count.as_ref().is_some_and(|v|v=="1");
        let local32=width=="32"&&std::env::var("GITHUB_ACTIONS").as_deref()==Ok("true")
            &&matches!(std::env::var("TENSEKAI_PROBE_WAIT_BACKEND").as_deref(),Ok("tokio"|"local"|"reactor"));
        let valid_topology=if multi_scheduler {threads==4&&(width.to_str()==Some("4")||local32)}
            else {threads==1&&(matches!(width.to_str(),Some("2"|"3"|"4"))||local32)};
        if !probe_owner||!valid_topology||
            std::env::var_os("TENSEI_BUFFERED_ENTRYPOINT").is_some()||
            (!historic_scheduler&&std::env::var("TENSEI_RESET_MODE").as_deref()!=Ok("tracked-verified"))||
            std::env::var("TENSEI_PHASE_TELEMETRY").as_deref()!=Ok("0")||
            !(pg||mysql)||pg_count.is_some_and(|v|v!="1")||mysql_count.is_some_and(|v|v!="1")||
            (pg&&mysql){
            return Err("probe scheduler requires a qualified CI topology, verified K128 and one indexed native database pool".into())
        }
    }
    let http_admission_limit=match std::env::var_os("TENSEKAI_CI_HTTP_ADMISSION_HEADROOM"){
        None=>inflight,
        Some(v) if v=="2"&&probe_owner&&multi_scheduler&&threads==4&&inflight==128=>512,
        Some(_)=>return Err("HTTP admission headroom requires the restricted four-owner CI probe".into())
    };
    std::env::remove_var("TENSEKAI_CI_HTTP_ADMISSION_HEADROOM");
    std::env::remove_var("TENSEKAI_CI_PROBE_OWNER");
    let core_default=cfg!(feature="core-default")&&inline_persistent&&core_transport&&!probe_owner;
    if require_k128_deploy&&!(production_snapshot&&production_width==32||core_default&&isekai.is_some_and(|v|v.count==32&&v.prewarm_count()==32)||strict_app_fleet&&has_app_fleet){
        return Err("K128 deployment requires the official core and all 32 contexts prewarmed per owner".into())
    }
    if core_default{
        for (key,value) in [("TENSEKAI_CORE_PROFILE","isekai-v1"),("TENSEKAI_HTTP_K128","1")]{
            if std::env::var_os(key).is_some_and(|v|v!=value){
                return Err(format!("default ISEKAI core conflicting setting: {key}").into())
            }
            std::env::set_var(key,value);
        }
        println!("TENSEKAI_CORE_DEFAULT_ACTIVE source=native-adapter");
    }else if !production_snapshot&&cfg!(feature="core-default")&&(inline_persistent||persistent_auto){
        eprintln!("TENSEKAI_CORE_DEFAULT_UNAVAILABLE source=unqualified-deployment-or-registration; retained existing lifecycle");
    }
    let http_k128=match std::env::var_os("TENSEKAI_HTTP_K128"){
        None=>false,
        Some(v) if v=="1"&&std::env::var("TENSEKAI_CORE_PROFILE").as_deref()==Ok("isekai-v1")=>true,
        Some(_)=>return Err("HTTP K128 candidate requires isekai-v1 and a private-heap SDK".into())
    };
    if http_k128&&std::env::var("ISEKAI_DEFERRED_CLEANUP").as_deref()==Ok("1"){
        return Err("HTTP K128 requires completed logical cleanup".into())
    }
    if let Some(profile)=std::env::var_os("TENSEKAI_CORE_PROFILE"){
        if profile!="isekai-v1"{return Err("unknown Tensekai core profile".into())}
        if !cfg!(feature="experimental-fixed32")||!inline_persistent||!php_enabled
            ||isekai.is_some_and(|v|v.count!=32)||inflight!=threads*32{
            return Err("isekai-v1 requires native persistent PHP, the patched Fixed32 build and 32 contexts per owner".into())
        }
        if std::env::var("TENSEKAI_ISEKAI_SYNC_ONLY").as_deref()==Ok("1"){
            return Err("isekai-v1 requires cooperative dispatch".into())
        }
        let mut required=vec![
            ("TENSEKAI_EXPERIMENTAL_FIXED32","1"),
            ("TENSEKAI_EXPERIMENTAL_FIXED32_ACCELERATOR","1"),
        ];
        // Only configured administrator profiles are admitted; no guessed
        // database address, credentials, pool size or transport fallback.
        if std::env::var_os("TENSEKAI_MYSQL_POOL_COUNT").is_some(){
            required.extend([
                ("TENSEKAI_EXPERIMENTAL_FIXED32_MYSQL_POOL","1"),
                ("TENSEKAI_NATIVE_PHYSICAL","1"),
                ("TENSEKAI_NATIVE_BATCH_RESET","1"),
                ("TENSEKAI_NATIVE_MYSQL_SYNC_RESET","1"),
                ("TENSEKAI_NATIVE_MYSQL_POLL_READ","1"),
                ("TENSEKAI_NATIVE_MYSQL_FIBER_WAIT","1"),
            ]);
        }
        if std::env::var_os("TENSEKAI_PG_POOL_COUNT").is_some()
            ||std::env::var_os("TENSEKAI_PG_POOL_DSN").is_some(){
            required.push(("TENSEKAI_EXPERIMENTAL_FIXED32_PG_POOL","1"));
        }
        // Reject contradictory overrides instead of silently benchmarking
        // a different profile. Workers and pool initialization are later.
        for (key,value) in required{
            if std::env::var_os(key).is_some_and(|v|v!=value){
                return Err(format!("isekai-v1 conflicting setting: {key}").into())
            }
            std::env::set_var(key,value);
        }
        println!("TENSEKAI_CORE_PROFILE isekai-v1 fixed32=true contexts_per_owner=32 mysql_fiber_wait={} thinlto=build-profile pgo=unverified k128={}",
            std::env::var("TENSEKAI_NATIVE_MYSQL_FIBER_WAIT").as_deref()==Ok("1"),
            if http_k128{"on"}else{"off"});
    }
    let experimental_fixed32=match std::env::var_os("TENSEKAI_EXPERIMENTAL_FIXED32"){
        None=>false,Some(v) if v=="1"=>true,Some(_)=>return Err("invalid Fixed32 opt-in".into())
    };
    if isekai.is_some()&&!experimental_fixed32&&!production_snapshot{
        return Err("php.isekai currently requires TENSEKAI_EXPERIMENTAL_FIXED32=1 in the experimental build".into())
    }
    let isekai_count=isekai.map_or(32,|v|v.count);
    let fixed32_accelerator=match std::env::var_os("TENSEKAI_EXPERIMENTAL_FIXED32_ACCELERATOR"){
        None=>false,Some(v) if v=="1"=>true,Some(_)=>return Err("invalid Fixed32 accelerator opt-in".into())
    };
    if fixed32_accelerator&&(!experimental_fixed32||!inline_persistent){
        return Err("Fixed32 accelerator gate requires experimental Fixed32 native Warm and immutable application code".into())
    }
    let fixed32_pg=match std::env::var_os("TENSEKAI_EXPERIMENTAL_FIXED32_PG_POOL"){
        None=>false,Some(v) if v=="1"=>true,Some(_)=>return Err("invalid Fixed32 PostgreSQL opt-in".into())
    };
    let fixed32_pg_indexed= fixed32_pg && std::env::var_os("TENSEKAI_PG_POOL_COUNT").is_some();
    if fixed32_pg&&(!experimental_fixed32||!inline_persistent||
        if fixed32_pg_indexed {
            std::env::var("TENSEKAI_PG_POOL_COUNT").as_deref()!=Ok("1")
                ||std::env::var("TENSEKAI_PG_POOL_1_KEEPALIVE_SECONDS").as_deref()!=Ok("0")
                ||std::env::var_os("TENSEKAI_PG_POOL_DSN").is_some()
                ||std::env::var_os("TENSEKAI_PG_POOL_SIZE").is_some()
        } else {
            std::env::var_os("TENSEKAI_PG_POOL_DSN").is_none()
                ||std::env::var_os("TENSEKAI_PG_POOL_SIZE").is_none()
                ||std::env::var("TENSEKAI_NATIVE_PG_KEEPALIVE_SECONDS").as_deref()!=Ok("0")
        }){
        return Err("Fixed32 PostgreSQL gate requires native Warm, one explicit libpq pool profile and disabled keepalive".into())
    }
    let fixed32_mysql=match std::env::var_os("TENSEKAI_EXPERIMENTAL_FIXED32_MYSQL_POOL"){
        None=>false,Some(v) if v=="1"=>true,Some(_)=>return Err("invalid Fixed32 MySQL opt-in".into())
    };
    if fixed32_mysql&&(!experimental_fixed32||!inline_persistent||(fixed32_pg&&!fixed32_pg_indexed)
        ||std::env::var("TENSEKAI_MYSQL_POOL_COUNT").as_deref()!=Ok("1")
        ||std::env::var("TENSEKAI_MYSQL_POOL_1_KEEPALIVE_SECONDS").as_deref()!=Ok("0")
        ||std::env::var_os("TENSEKAI_MYSQL_POOL_1_RSA_PUBLIC_KEY").is_none()
        ||std::env::var("TENSEKAI_NATIVE_PHYSICAL").as_deref()!=Ok("1")
        ||std::env::var("TENSEKAI_NATIVE_BATCH_RESET").as_deref()!=Ok("1")
        ||std::env::var("TENSEKAI_NATIVE_MYSQL_SYNC_RESET").as_deref()!=Ok("1")
        ||std::env::var("TENSEKAI_NATIVE_MYSQL_POLL_READ").as_deref()!=Ok("1")
        ||std::env::var_os("TENSEKAI_NATIVE_LEGACY_HANDSHAKE").is_some()){
        return Err("Fixed32 MySQL gate requires native Warm, one pinned-key physical MySQL profile, synchronous reset/read, keepalive disabled and no legacy PostgreSQL profile".into())
    }
    // Cooperative native waits are admitted only with the qualified physical pool.
    if let Some(value)=std::env::var_os("TENSEKAI_NATIVE_MYSQL_FIBER_WAIT"){
        if value!="0" && value!="1"{return Err("invalid MySQL Fiber wait setting".into())}
        if !fixed32_mysql{return Err("MySQL Fiber wait requires Fixed32 physical MySQL pool".into())}
        if value=="1"&&std::env::var("TENSEKAI_ISEKAI_SYNC_ONLY").as_deref()==Ok("1"){
            return Err("MySQL Fiber wait is incompatible with synchronous-only dispatch".into())
        }
    }
    if experimental_fixed32 {
        if deploy_socket.is_some(){return Err("standalone deploy control currently requires Classic".into())}
        if !cfg!(feature="experimental-fixed32"){return Err("Fixed32 requires an explicitly patched experimental build".into())}
        if !php_enabled||!(1..=4).contains(&threads)||inflight!=threads*isekai_count||!local.ip().is_loopback()||((handoff_sock.is_some()||tls.is_some())&&!(core_default&&core_transport))||(persistent.is_some()&&!inline_persistent)||!managed.is_empty()||proxy.is_some()||private_delivery.is_some()
            ||std::env::var_os("TENSEKAI_EXPERIMENTAL_ISEKAI_IO").is_some()||std::env::var_os("TENSEKAI_SAPI_PROFILE").is_some()
            ||std::env::vars_os().any(|(k,_)|k.to_str().is_some_and(|k|k.starts_with("TENSEKAI_MYSQL_HANDLE_")||(k.starts_with("TENSEKAI_NATIVE_MYSQL")&&!(fixed32_mysql&&matches!(k,"TENSEKAI_NATIVE_MYSQL_SYNC_RESET"|"TENSEKAI_NATIVE_MYSQL_POLL_READ"|"TENSEKAI_NATIVE_MYSQL_FIBER_WAIT")))||(k.starts_with("TENSEKAI_PG_POOL")&&!(fixed32_pg&&(fixed32_pg_indexed||matches!(k,"TENSEKAI_PG_POOL_DSN"|"TENSEKAI_PG_POOL_SIZE"))))||(k.starts_with("TENSEKAI_MYSQL_POOL")&&!fixed32_mysql)||(k.starts_with("TENSEKAI_DB_POOL")&&!((fixed32_mysql||fixed32_pg_indexed)&&k=="TENSEKAI_DB_POOL_MAX_TOTAL"))||k=="TENSEKAI_EXPERIMENTAL_MYSQL_PROXY")) {
            return Err("Fixed32 gate requires trusted loopback PHP, 1..4 owner threads, in-flight limit equal to Isekai count per owner, no auto/legacy persistent mode, managed extensions, proxy, private delivery, unapproved native DB or legacy I/O".into())
        }
    }
    if probe_owner {
        // The synchronous original owner must never wait for a lease held by
        // another world on the same owner. This is not yet the Fiber scheduler.
        for driver in ["MYSQL","PG"] {
            let count=format!("TENSEKAI_{driver}_POOL_COUNT");
            if std::env::var_os(&count).is_some() {
                if std::env::var(&count).as_deref()!=Ok("1")||
                    std::env::var(format!("TENSEKAI_{driver}_POOL_1_KEEPALIVE_SECONDS")).as_deref()!=Ok("0"){
                    return Err("probe DB qualification requires one indexed pool with keepalive disabled".into())
                }
            }
        }
        if std::env::var_os("TENSEKAI_PG_POOL_DSN").is_some()||std::env::var_os("TENSEKAI_PG_POOL_SIZE").is_some(){
            return Err("legacy PG profile not admitted by probe qualification".into())
        }
        if std::env::var_os("TENSEKAI_MYSQL_POOL_COUNT").is_some(){
            if std::env::var_os("TENSEKAI_MYSQL_POOL_1_RSA_PUBLIC_KEY").is_none(){
                return Err("probe MySQL requires a pinned RSA key".into())
            }
            for key in ["TENSEKAI_NATIVE_PHYSICAL","TENSEKAI_NATIVE_BATCH_RESET","TENSEKAI_NATIVE_MYSQL_SYNC_RESET","TENSEKAI_NATIVE_MYSQL_POLL_READ"]{
                if std::env::var_os(key).is_some_and(|v|v!="1"){return Err(format!("probe MySQL conflicting setting: {key}").into())}
                std::env::set_var(key,"1");
            }
            std::env::set_var("TENSEKAI_MYSQL_OWNER_RESET_EXPERIMENT","1");
            if probe_mysql_scheduler{std::env::set_var("TENSEKAI_NATIVE_MYSQL_FIBER_WAIT","1");}
        }
        if dynamic_snapshot&&std::env::var("TENSEKAI_EXPERIMENTAL_DYNAMIC_MYSQL").as_deref()==Ok("1"){
            for key in ["TENSEKAI_NATIVE_PHYSICAL","TENSEKAI_NATIVE_BATCH_RESET","TENSEKAI_NATIVE_MYSQL_SYNC_RESET","TENSEKAI_NATIVE_MYSQL_POLL_READ"]{
                if std::env::var_os(key).is_some_and(|v|v!="1"){return Err(format!("automatic Isekai MySQL conflicting setting: {key}").into())}
                std::env::set_var(key,"1");
            }
            if probe_mysql_scheduler{std::env::set_var("TENSEKAI_NATIVE_MYSQL_FIBER_WAIT","1");}
        }
        if production_snapshot{
            libpq_pool::enable_product_snapshot_fifo();
            tensekai_runtime::mysql_wire::enable_product_snapshot_fifo();
        }else{
            libpq_pool::enable_fixed32_fail_fast();
            tensekai_runtime::mysql_wire::enable_fixed32_fail_fast();
        }
    }
    if fixed32_pg{libpq_pool::enable_fixed32_fail_fast();}
    if fixed32_mysql{tensekai_runtime::mysql_wire::enable_fixed32_fail_fast();}
    if dynamic_db&&!dynamic_snapshot&&(!php_enabled||!local.ip().is_loopback()||(handoff_sock.is_some()&&!managed_db)||persistent.is_some()||inline_persistent||persistent_auto||experimental_fixed32||production_snapshot||probe_owner||has_app_fleet){
        return Err("automatic database pools require the qualified isolated runtime path".into());
    }
    tensekai_runtime::db_scope::configure_cooperative_mode(dynamic_snapshot)?;
    if php_enabled{tensekai_runtime::db_profiles::validate()?;}
    if php_enabled && unsafe{pr_pg_pool_init()}==0{return Err("invalid experimental PostgreSQL pool configuration".into())}
    let threads=if php_enabled{threads}else{0};
    let ini_c=ini.as_ref().map(|p|p.to_str().ok_or("non-UTF8 ini path").map(c)).transpose()?;
    // Opt-in managed policy readback, once per generation, before readiness.
    // The master has already validated the protected INI path. Read only a
    // bounded flat file, require every locked name to have an explicit value.
    let verify_locked=std::env::var_os("TENSEKAI_VERIFY_LOCKED_INI");
    std::env::remove_var("TENSEKAI_VERIFY_LOCKED_INI");
    let expected_locks=if let Some(flag)=verify_locked{
        if flag!="1"||handoff_sock.is_none(){return Err("locked INI readback requires managed startup".into())}
        if locked_ini.is_empty(){Vec::new()}else{
            use std::io::Read;
            let file=std::fs::File::open(ini.as_ref().ok_or("locked INI requires PHP")?)?;
            let mut input=String::new();
            file.take(1024*1024+1).read_to_string(&mut input)?;
            if input.len()>1024*1024{return Err("locked INI file too large".into())}
            let settings=ini_portable::parse(&input)?;
            let mut expected=Vec::with_capacity(locked_ini.len());
            for name in &locked_ini{
                let value=settings.get(name).ok_or("locked INI requires explicit configuration value")?;
                let normalized=ini_portable::policy_value(name,value);
                expected.push((CString::new(name.as_str())?,CString::new(normalized)?));
            }
            expected
        }
    }else{Vec::new()};
    let locked_names:Vec<CString>=locked_ini.iter().map(|name|c(name)).collect();
    let locked_ptrs:Vec<*const c_char>=locked_names.iter().map(|name|name.as_ptr()).collect();
    let binary_c=c(std::env::current_exe()?.to_str().ok_or("non-UTF8 binary path")?);
    std::env::set_var("PHP_INI_SCAN_DIR","");
    std::env::set_current_dir(&root)?;
    // Shutdown mask and signalfd were reserved before creating any fleet threads.
    // The reaper must inherit the blocked shutdown signals, like every
    // other worker thread, so SIGTERM reaches signalfd rather than killing us.
    if php_enabled{libpq_pool::start_reaper()?;}
    let cache=Arc::new(http_cache::Cache::new(32*1024*1024,1024,1024*1024));
    SITE_CACHE.set(cache.clone()).map_err(|_|"cache already initialized")?;
    download_client::install_inherited(handoff_sock.is_some())?;
    if let Some(policy)=private_delivery.as_ref().filter(|p|p.ghosts_enabled()){
        ghost_delivery::install(policy.clone())?;
    }
    let rules=madosho_rules_live::Watcher::start(&root,handoff_sock.is_some(),cache.clone())?;
    let observer_protected=scripts.values().map(|script|Path::new(&script.filename).strip_prefix(&root).map(Path::to_owned)).collect::<Result<Vec<_>,_>>()?;
    let dynamic_generation=Arc::new(AtomicU64::new(0));
    if dynamic_db{
        let generation=if dynamic_snapshot{persistent.as_ref().ok_or("automatic snapshot generation unavailable")?.generation.clone()}else{dynamic_generation.clone()};
        tensekai_runtime::db_scope::configure(generation)?;
    }
    let persistent_watcher=match (persistent.as_ref(),deploy_socket.as_ref()){
        (Some(p),_)=>Some(Arc::new(persistent_watch::Watcher::start_protected(root.clone(),observer_root.clone(),persistent_watch_exclude,observer_protected,p.generation.clone(),cache.clone(),!p.auto&&!production_snapshot)?)),
        (None,_) if dynamic_db=>Some(Arc::new(persistent_watch::Watcher::start_protected(root.clone(),observer_root.clone(),persistent_watch_exclude,observer_protected,dynamic_generation,cache.clone(),false)?)),
        (None,Some(_))=>Some(Arc::new(persistent_watch::Watcher::start_protected(root.clone(),observer_root.clone(),persistent_watch_exclude,observer_protected,Arc::new(AtomicU64::new(0)),cache.clone(),false)?)),
        (None,None)=>None,
    };
    let deploy_control=match (&deploy_socket,&persistent_watcher){
        (Some(socket),Some(watcher))=>Some(deploy_control::Control::start(socket,root.clone(),watcher.clone())?),
        _=>None,
    };
    let admission_shadow=if let Some(php)=inspector_php{
        let mut groups=std::collections::BTreeMap::<PathBuf,Vec<admission_watch::Entrypoint>>::new();
        for script in scripts.values(){
            let file=Path::new(&script.filename).strip_prefix(&root)?.to_owned();
            groups.entry(script.mode_path.clone()).or_default().push(admission_watch::Entrypoint{file,dependencies:Vec::new()});
        }
        Some(admission_shadow::Shadow::start(php,&root,groups)?)
    }else{None};
    #[cfg(feature="experimental-ci-snapshot-bridge")]
    let (ci_snapshot_bridge,ci_wordpress_fixture)=if std::env::var_os("TENSEKAI_CI_SNAPSHOT_BRIDGE").is_some()||std::env::var_os("TENSEKAI_CI_SNAPSHOT_READY_FD").is_some(){
        let flag=std::env::var("TENSEKAI_CI_SNAPSHOT_BRIDGE")?;
        let wordpress=flag=="wordpress";
        if !(flag=="1"||wordpress)||
           std::env::var("GITHUB_ACTIONS").as_deref()!=Ok("true")||
           local.ip()!=std::net::IpAddr::V4(std::net::Ipv4Addr::LOCALHOST)||
           tls.is_some()||handoff_sock.is_some()||(!wordpress&&!persistent_auto)||
           (wordpress&&(persistent.is_some()||persistent_auto||experimental_fixed32))||threads!=1||
           scripts.contains_key("/probe/index.php"){
            return Err("CI snapshot bridge requires an isolated loopback fixture".into())
        }
        let script=default_script.as_ref().ok_or("missing Classic fixture entrypoint")?;
        let desired=fixture_readiness::digest(&std::env::var("TENSEKAI_CI_SNAPSHOT_SCOPE")?).ok_or("invalid readiness scope")?;
        let ready_fd=std::env::var("TENSEKAI_CI_SNAPSHOT_READY_FD")?;
        let data_socket=PathBuf::from(std::env::var_os("TENSEKAI_CI_SNAPSHOT_SOCKET").ok_or("missing fixture data socket")?);
        for key in ["TENSEKAI_CI_SNAPSHOT_BRIDGE","TENSEKAI_CI_SNAPSHOT_SCOPE","TENSEKAI_CI_SNAPSHOT_READY_FD","TENSEKAI_CI_SNAPSHOT_SOCKET"]{std::env::remove_var(key);}
        let ready_channel=fixture_readiness::inherited(&ready_fd)?;
        let receipt=if wordpress{fixture_readiness::read_private(ready_channel)?}else{fixture_readiness::read(ready_channel)?};
        let prefix=if wordpress{"/__sandbox/"}else{"/probe/"};
        let port=proxy.as_ref().and_then(|p|p.fixture_worker_port(prefix)).ok_or("fixture requires exact loopback target")?;
        if wordpress{
            use sha2::{Digest,Sha256};
            let code:[u8;32]=Sha256::digest(std::fs::read(&script.filename)?).into();
            if !receipt.matches(0,1,&desired)||receipt.code!=code{
                return Err("WordPress fixture readiness does not match the configured front controller".into())
            }
            proxy.as_mut().ok_or("missing WordPress fixture proxy")?.bind_fixture_peer(data_socket,receipt.pid,prefix)?;
            (None,true)
        }else{
        let p=persistent.as_ref().ok_or("missing deployment generation")?;
        let qualified_generation=p.generation()?;
        if !receipt.matches(port,qualified_generation,&desired){return Err("fixture readiness scope does not match deployment or target".into())}
        proxy.as_mut().ok_or("missing snapshot proxy")?.bind_fixture_peer(data_socket,receipt.pid,prefix)?;
        let declarations=admission_shadow.as_ref().ok_or("fixture requires background declaration observer")?.publication.clone();
        let entrypoint=Path::new(&script.filename).strip_prefix(&root)?.to_owned();
        let comparator=std::env::var_os("TENSEKAI_CI_ADMISSION_LOCK_CONTROL");
        std::env::remove_var("TENSEKAI_CI_ADMISSION_LOCK_CONTROL");
        let benchmark_lock_control=match comparator.as_deref(){
            None=>None,
            Some(flag) if flag=="1"=>Some((declarations.clone(),entrypoint.clone(),receipt.code)),
            Some(_)=>return Err("invalid CI admission benchmark control".into()),
        };
        let permit=declarations.bind_startup(entrypoint,receipt.code)?;
        (Some(Arc::new(CiSnapshotBridge{generation:p.generation.clone(),qualified_generation,permit,benchmark_lock_control})),false)
        }
    }else{(None,false)};
    let deploy_gate=if dynamic_db&&!dynamic_snapshot{
        persistent_watcher.as_ref().map(|w|Arc::new(deploy_control::OpcodeGate::for_observer(w.clone())))
    }else if deploy_control.is_some(){
        persistent_watcher.as_ref().map(|w|Arc::new(deploy_control::OpcodeGate::new(w.clone())))
    }else{None};
    let rt=tokio::runtime::Builder::new_multi_thread().enable_all().build()?;
    if let Some(registry)=private_delivery.as_ref().and_then(|p|p.ghosts.clone()){
        rt.spawn(async move{
            let mut interval=tokio::time::interval(Duration::from_secs(15));
            loop{interval.tick().await;registry.cleanup(Instant::now());}
        });
    }
    // Native MySQL transport owns only Rust sockets/tasks. Initialize it before
    // installing mysqlnd hooks; PHP worker threads are still created later.
    #[cfg(feature="probe-owner-integration")]
    if probe_owner {
        if production_snapshot {
            let (fd,decl)=snapshot_input.as_ref().ok_or("missing snapshot admission")?;
            if !decl.still_current(fd){return Err("Snapshot admission changed before activation".into())}
            let p=persistent.as_ref().ok_or("missing snapshot entrypoint")?;
            std::env::set_var("TENSEKAI_RUNTIME_MODE","isekai");
            tensekai_runtime::mysql_wire::start_native_from_env()?;
            probe_owner::init_product(ini_c.as_ref().ok_or("missing snapshot ini")?,&p.bootstrap,restore_verify_interval,restore_verify_step,decl.kage,!decl.streaming_routes.is_empty())?;
        }else{
            let bootstrap=PathBuf::from(std::env::var_os("TENSEI_BOOTSTRAP").ok_or("missing probe bootstrap")?);
            if !bootstrap.is_absolute()||!bootstrap.is_file()||std::env::var_os("TENSEI_APP").as_deref()!=Some(root.as_os_str()){
                return Err("probe owner fixture path mismatch".into())
            }
            tensekai_runtime::mysql_wire::start_native_from_env()?;
            probe_owner::init(ini_c.as_ref().ok_or("missing probe ini")?,restore_verify_interval,restore_verify_step)?;
        }
    }
    if let Some(ini_c)=ini_c.as_ref().filter(|_|!probe_owner){
        tensekai_runtime::mysql_wire::start_native_from_env()?;
        // PHP module startup must precede PHP worker creation.
        if unsafe{pr_init(ini_c.as_ptr(),binary_c.as_ptr(),if persistent_auto{2}else{i32::from(inline_persistent)},if managed.is_empty(){std::ptr::null()}else{extra_ini.as_ptr()})}!=0{return Err("PHP module startup failed".into())}
        for (name,version,path) in &managed{
            if unsafe{pr_verify_managed_extension(name.as_ptr(),version.as_ptr(),path.as_ptr())}!=0{
                unsafe{pr_shutdown()};tensekai_runtime::mysql_wire::stop_native();libpq_pool::shutdown();
                return Err("managed PHP extension identity mismatch".into())
            }
        }
        let required:Vec<CString>=required_extensions.iter().map(|name|c(name)).collect();
        let required_ptrs:Vec<*const c_char>=required.iter().map(|name|name.as_ptr()).collect();
        if unsafe{pr_require_extensions(required_ptrs.as_ptr(),required_ptrs.len())}!=0{
            unsafe{pr_shutdown()};tensekai_runtime::mysql_wire::stop_native();libpq_pool::shutdown();
            return Err("required PHP extension not loaded".into())
        }
        if !expected_locks.iter().all(|(name,value)|unsafe{pr_ini_matches(name.as_ptr(),value.as_ptr())}==0){
            unsafe{pr_shutdown()};tensekai_runtime::mysql_wire::stop_native();libpq_pool::shutdown();
            return Err("locked PHP INI startup readback mismatch".into())
        }
        if unsafe{pr_set_ini_locks(locked_ptrs.as_ptr(),locked_ptrs.len())}!=0{
            unsafe{pr_shutdown()};tensekai_runtime::mysql_wire::stop_native();libpq_pool::shutdown();
            return Err("invalid PHP locked_ini policy".into())
        }
    }
    #[cfg(feature="experimental-fixed32")]
    if experimental_fixed32 && !fixed32::compatible(inline_persistent,fixed32_accelerator) {
        unsafe{pr_shutdown()};tensekai_runtime::mysql_wire::stop_native();libpq_pool::shutdown();
        return Err("Fixed32 requires disabled PHP execution/input timers and either disabled OPcache or the explicit immutable Warm accelerator policy".into())
    }
    let (tx,rx)=crossbeam_channel::bounded::<Job>(http_admission_limit);
    #[cfg(feature="probe-owner-integration")]
    let probe_wake=if probe_owner&&(production_snapshot||std::env::var("TENSEKAI_PROBE_WAIT_BACKEND").as_deref()==Ok("reactor")){Some(Arc::new(probe_wake::WakeHub::new(threads)?))}else{None};
    let admission=Arc::new(Semaphore::new(http_admission_limit));
    let profile=std::env::var("TENSEKAI_SAPI_PROFILE").as_deref()==Ok("1") || std::env::var("TENSEKAI_ISEKAI_PHASE_PROFILE").as_deref()==Ok("1");
    let mut workers=Vec::new();
    // Immutable startup opt-in; disabled by default, no scheduler change for normal requests.
    let experimental_io=std::env::var("TENSEKAI_EXPERIMENTAL_ISEKAI_IO").as_deref()==Ok("1");
    let experimental_db=if experimental_io{let _entered=rt.enter();isekai_io::DbPools::from_env()?}else{None};
    #[cfg(feature="probe-owner-integration")]
    let declared_streams=Arc::new(snapshot_input.as_ref().map_or_else(Vec::new,|(_,decl)|decl.streaming_routes.clone()));
    for i in 0..threads{
        #[cfg(feature="probe-owner-integration")]
        let owner_streams=declared_streams.clone();
        #[cfg(feature="probe-owner-integration")]
        let owner_wake=probe_wake.clone();
        let rx=rx.clone();let runtime=rt.handle().clone();let persistent=persistent.clone();let experimental_db=experimental_db.clone();let deploy_gate=deploy_gate.clone();
        #[cfg(feature="experimental-fixed32")]
        let (fixed_ready_tx,fixed_ready_rx)=std::sync::mpsc::sync_channel::<()>(1);
        workers.push(std::thread::Builder::new().name(format!("php-{i}")).spawn(move||{
            #[cfg(feature="probe-owner-integration")]
            if probe_owner {
                if production_snapshot{probe_owner::run_product(rx,fixed_ready_tx,persistent.expect("snapshot generation"),i,production_width,owner_wake,owner_streams);}
                else{probe_owner::run(rx,fixed_ready_tx,persistent.expect("probe generation"),i,owner_wake);}
                return
            }
            #[cfg(feature="experimental-fixed32")]
            if experimental_fixed32 {
                fixed32::run(rx,fixed_ready_tx,persistent,i,fixed32_accelerator,isekai);
                return
            }
            unsafe{pr_thread_init()};
            let mut stats=sapi_profile::Profile::default();
            let mut scratch=MarshalScratch::default();
            let mut requests=0u64;
            while let Ok(mut job)=rx.recv(){
                if let Some(reply)=job.reply.take(){
                    if reply.is_closed(){continue}
                    let sampled=profile&&requests%256==0;
                    requests=requests.wrapping_add(1);
                    let mut stream=streaming::State::new(reply,job._admission.clone(),runtime.clone());
                    let io_owner=if experimental_io{Some(isekai_io::RequestGuard::begin_with_db(runtime.clone(),experimental_db.clone()).expect("Isekai I/O scope"))}else{None};
                    let r=execute(&job,&mut stream,if sampled{Some(&mut stats)}else{None},persistent.as_deref(),deploy_gate.as_deref(),&mut scratch);
                    drop(io_owner);
                    if let Some(reply)=stream.reply.take(){let _=reply.send(r);}
                }
            }
            unsafe{if persistent.is_some(){pr_persistent_shutdown();}pr_thread_shutdown()};
            if profile{stats.report(i,requests);}
        })?);
        #[cfg(feature="experimental-fixed32")]
        if experimental_fixed32||probe_owner {fixed_ready_rx.recv()?;}
    }
    drop(rx);
    if let Some((fd,decl))=snapshot_input.as_ref(){
        if !decl.still_current(fd){return Err("Snapshot declaration changed during bootstrap".into())}
        println!("TENSEKAI_CORE_DEFAULT_ACTIVE source=registered-snapshot owners={} worlds={} restore_interval={} restore_step={}",threads,production_width,restore_verify_interval,restore_verify_step);
    }
    if require_k128_deploy{println!("TENSEKAI_K128_DEPLOY_BOOTSTRAP_READY owners={threads} contexts={}",threads*32);}
    let (logging,log_writer,metrics_endpoint)=match logging{Some(settings)=>{let (log,writer,endpoint)=telemetry::start(settings)?;(Some(log),writer,endpoint)},None=>(None,None,None)};
    if private_delivery.as_ref().is_some_and(|p|p.ghosts_enabled()){if let Some(log)=&logging{ghost_delivery::install_audit(log.clone());}}
    let shutdown_log=logging.clone();
    let app=Arc::new(App{
        #[cfg(feature="probe-owner-integration")]
        app_fleet,
        #[cfg(feature="probe-owner-integration")]
        probe_wake,
        #[cfg(feature="experimental-ci-snapshot-bridge")]
        ci_snapshot_bridge,
        #[cfg(feature="experimental-ci-snapshot-bridge")]
        ci_wordpress_fixture,
        persistent_php:persistent.is_some()||persistent_auto||experimental_fixed32,cache,rules:rules.snapshot.clone(),tx:tx.clone(),admission,public_fd,public,static_policy:Arc::new(static_policy),access,requests,basic_auth,response,hotlink,bandwidth,logging,proxy,private_delivery,scripts,mounts,default_script,forward_authorization,local,profile,tls:tls.is_some(),hosts});
    let reload_requested=Arc::new(std::sync::atomic::AtomicBool::new(false));
    let reload_state=reload_requested.clone();
    let reload_notify=Arc::new(tokio::sync::Notify::new());
    let managed_snapshot=production_snapshot&&(handoff_sock.is_some()||app_ipc_sock.is_some());
    let reload_generation=if production_snapshot{
        let p=persistent.as_ref().ok_or("snapshot observer missing")?.clone();
        Some((p.generation()?,p))
    }else{None};
    let result=rt.block_on(async move{
        if let Some((initial,p))=reload_generation{
            let notice=reload_notify.clone();
            tokio::spawn(async move{
                let mut tick=tokio::time::interval(Duration::from_millis(100));
                loop{
                    tick.tick().await;
                    if let Ok(next)=p.generation(){if next!=0&&next!=initial{
                        println!("TENSEKAI_SNAPSHOT_GENERATION_RETIRED old={} new={}",initial,next);
                        notice.notify_one();break
                    }}
                }
            });
        }
        if let Some(proxy)=&app.proxy{proxy.start_reaper();}
        if let (Some(endpoint),Some(log))=(metrics_endpoint,app.logging.as_ref()){
            tokio::spawn(endpoint.serve(log.counters.clone(),app.admission.clone(),inflight));
        }
        let shutdown_fd=unsafe{tokio::io::unix::AsyncFd::register(shutdown_fd)}.map_err(|e|e.into_parts().1)?;
        let mut http3_guard:Option<http3_ingress::Running>=None;
        // Preserve the ordinary Axum serving path when no per-connection cap is configured.
        macro_rules! serve_worker {
            ($listener:expr,$router:expr,$peer:ty,$identity:expr) => {{
                let listener=$listener;
                let router:Router=$router;
                let h3_drain=http3_guard.as_ref().map(|g|g.drain_signal());
                let stop=async move{
                    tokio::select!{
                        biased;
                        signal=shutdown::wait(shutdown_fd)=>match signal{
                            Ok(signal)=>println!("Tensekai graceful shutdown requested signal={signal}"),
                            Err(_)=>std::process::abort()
                        },
                        _=reload_notify.notified()=>{
                            reload_state.store(true,Ordering::Release);
                            println!("TENSEKAI_SNAPSHOT_APP_DRAIN_FOR_RELOAD");
                        }
                    }
                    if let Some(d)=h3_drain{let _=d.send(true);}
                };
                let result=if let Some(n)=http2_max_streams{
                    http2_limit::serve(listener,router,$identity,n,stop).await
                }else{
                    axum::serve(listener,router.into_make_service_with_connect_info::<$peer>()).with_graceful_shutdown(stop).await
                };
                if let Some(g)=http3_guard.take(){g.shutdown().await;}
                result
            }};
        }
        #[cfg(feature="probe-owner-integration")]
        if let Some(sock)=app_ipc_sock{
            let stop=async move{
                tokio::select!{
                    biased;
                    signal=shutdown::wait(shutdown_fd)=>match signal{
                        Ok(signal)=>println!("TENSEKAI_INTERNAL_APP_STOP signal={signal}"),
                        Err(_)=>std::process::abort()
                    },
                    _=reload_notify.notified()=>{
                        reload_state.store(true,Ordering::Release);
                        println!("TENSEKAI_INTERNAL_APP_DRAIN");
                    }
                }
            };
            return app_fleet::serve(sock,app,stop).await
        }
        if let Some(sock)=handoff_sock{
            if pending_tls{
                let http=dual_http.ok_or_else(||std::io::Error::new(std::io::ErrorKind::InvalidInput,"missing initial HTTP endpoint"))?;
                let dir=dual_acme.ok_or_else(||std::io::Error::new(std::io::ErrorKind::InvalidInput,"missing initial ACME webroot"))?;
                let inner=handoff::HandoffListener::new_pending_tls(sock,local,http)?;
                let listener=handoff_tls::DualHandoffListener::pending(connection_limit::LimitedListener::new(inner,connections.clone()),http);
                println!("TENSEKAI_INITIAL_TLS_PENDING_LOG {local} {http}");
                return serve_worker!(listener,Router::new().fallback(handle_dual_acme).layer(axum::Extension(dir)).with_state(app),handoff_tls::DualPeer,|p|p)
            }
            if let Some((certificate,key))=tls{
                let config=tls_expiry::load(&certificate,&key,reject_expired).await?;
                let mut config=(*config.get_inner()).clone();
                config.alpn_protocols=vec![b"h2".to_vec(),b"http/1.1".to_vec()];
                config.max_early_data_size=0;
                if let (Some(limits),Some((socket,identity)))=(http3,quic_relay){
                    let endpoint=quic_socket::endpoint(socket,identity,local,&config,&limits)?;
                    http3_guard=Some(http3_ingress::start_endpoint(app.clone(),local,endpoint,limits,connections.clone(),true)?);
                }
                // Readiness acknowledgement follows successful TLS config load.
                if let Some(http)=dual_http{
                    let inner=handoff::HandoffListener::new_dual(sock,local,http,dual_acme.is_some())?;
                    let listener=handoff_tls::DualHandoffListener::new(connection_limit::LimitedListener::new(inner,connections.clone()),Arc::new(config),handoff_hosts,http);
                    println!("TENSEKAI_DUAL_HANDOFF_WORKER_READY {local} {http}");
                    let router=if let Some(dir)=dual_acme{Router::new().fallback(handle_dual_acme).layer(axum::Extension(dir))}else{Router::new().fallback(handle_dual)};
                    return serve_worker!(listener,http3_ingress::tcp_router(router.with_state(app),http3_guard.as_ref().map(|g|g.advertisement(local.port()))),handoff_tls::DualPeer,|p|p)
                }
                let inner=handoff::HandoffListener::new_mode(sock,local,public_tls)?;
                let listener=handoff_tls::TlsHandoffListener::new(connection_limit::LimitedListener::new(inner,connections.clone()),Arc::new(config),handoff_hosts);
                println!("TENSEKAI_HANDOFF_TLS_WORKER_READY {local}");
                return serve_worker!(listener,http3_ingress::tcp_router(Router::new().fallback(handle_handoff).with_state(app),http3_guard.as_ref().map(|g|g.advertisement(local.port()))),handoff::HandoffPeer,handoff::HandoffPeer)
            }
            let listener=handoff::HandoffListener::new_public_mode(sock,local,false,public_http)?;
            let listener=connection_limit::LimitedListener::new(listener,connections.clone());
            println!("TENSEKAI_HANDOFF_WORKER_READY {local}");
            return serve_worker!(listener,Router::new().fallback(handle_handoff).with_state(app),handoff::HandoffPeer,handoff::HandoffPeer)
        }
        if let Some((certificate,key))=tls{
            let config=tls_expiry::load(&certificate,&key,reject_expired).await?;
            http3_guard=if let Some(limits)=http3{
                Some(http3_ingress::start(app.clone(),local,config.get_inner().as_ref(),limits,connections.clone())?)
            }else{None};
            if connections.is_some()||http2_max_streams.is_some(){
                let mut rustls=(*config.get_inner()).clone();
                rustls.alpn_protocols=vec![b"h2".to_vec(),b"http/1.1".to_vec()];rustls.max_early_data_size=0;
                let listener=connection_limit::DirectTlsListener::new(tokio::net::TcpListener::bind(local).await?,connections.clone(),Arc::new(rustls));
                println!("Tensekai listening on https://{local} (TCP admission enabled)");
                return serve_worker!(listener,http3_ingress::tcp_router(Router::new().fallback(handle_limited).with_state(app),http3_guard.as_ref().map(|g|g.advertisement(local.port()))),connection_limit::DirectPeer,connection_limit::DirectPeer)
            }
            let control=axum_server::Handle::new();
            let stop=control.clone();
            let h3_drain=http3_guard.as_ref().map(|g|g.drain_signal());
            let signal_task=tokio::spawn(async move{
                tokio::select!{
                    biased;
                    signal=shutdown::wait(shutdown_fd)=>match signal{
                        Ok(signal)=>println!("Tensekai TLS shutdown requested signal={signal}"),
                        Err(e)=>{eprintln!("Tensekai shutdown signal receiver failed: {e}");std::process::abort();}
                    },
                    _=reload_notify.notified()=>{
                        reload_state.store(true,Ordering::Release);
                        println!("TENSEKAI_SNAPSHOT_APP_DRAIN_FOR_RELOAD");
                    }
                }
                if let Some(d)=h3_drain{let _=d.send(true);}
                stop.graceful_shutdown(Some(Duration::from_secs(30)));
            });
            println!("Tensekai listening on https://{local} ({threads} PHP ZTS threads, {inflight} max in-flight PHP requests)");
            let result=axum_server::bind_rustls(local,config).handle(control)
                .serve(http3_ingress::tcp_router(Router::new().fallback(handle).with_state(app),http3_guard.as_ref().map(|g|g.advertisement(local.port()))).into_make_service_with_connect_info::<SocketAddr>()).await;
            signal_task.abort();
            if let Some(g)=http3_guard.take(){g.shutdown().await;}
            return result;
        }
        // Small streamed HTTP responses must not wait for a delayed TCP ACK.
        use axum::serve::ListenerExt;
        let listener=tokio::net::TcpListener::bind(local).await?.tap_io(|socket| {
            if let Err(error)=socket.set_nodelay(true) {
                eprintln!("Tensekai: TCP_NODELAY failed: {error}");
            }
        });
        println!("Tensekai listening on http://{local} ({threads} PHP ZTS threads, {inflight} max in-flight PHP requests)");
        if connections.is_some(){
            let listener=connection_limit::LimitedListener::new(listener,connections);
            return serve_worker!(listener,Router::new().fallback(handle_limited).with_state(app),connection_limit::DirectPeer,connection_limit::DirectPeer)
        }
        serve_worker!(listener,Router::new().fallback(handle).with_state(app),SocketAddr,|p|p)
    });
    drop(rules);drop(rt);drop(tx);
    for w in workers { if w.join().is_err()&&(experimental_fixed32||probe_owner){std::process::abort();} }
    drop(admission_shadow);drop(deploy_control);drop(persistent_watcher);
    if let Some(log)=shutdown_log{log.runtime("worker_stopped",None);drop(log);}
    if let Some(writer)=log_writer{let _=writer.join();}
    #[cfg(feature="probe-owner-integration")]
    if probe_owner {probe_owner::shutdown(threads);}
    if php_enabled{if !probe_owner{unsafe{pr_shutdown()};}tensekai_runtime::mysql_wire::stop_native();libpq_pool::shutdown();}
    result?;
    if reload_requested.load(Ordering::Acquire){
        if managed_snapshot{
            // The authenticated supervisor restarts this one application
            // worker; unrelated managed sites/processes are not affected.
            println!("TENSEKAI_SNAPSHOT_APP_DRAINED_SUPERVISOR_RESTART");
        }else{
            // Standalone single-app profile: reload the executable only
            // after PHP owners, observer, native DB and HTTP have drained.
            // Restore the original launch environment, never request-mutated
            // process variables. A normal SIGTERM still exits normally.
            use std::os::unix::process::CommandExt;
            println!("TENSEKAI_SNAPSHOT_APP_DRAINED_REEXEC");
            let executable=std::env::current_exe()?;
            let error=std::process::Command::new(executable).args(&restart_args[1..])
                .current_dir(restart_cwd).env_clear().envs(restart_env).exec();
            return Err(error.into())
        }
    }
    Ok(())
}

#[cfg(test)]
mod marshal_tests {
    use super::*;
    #[test]
    fn reserved_arena_keeps_previous_pointers_and_nul_contract() {
        let mut bytes=Vec::with_capacity(128);
        let a=push_c(&mut bytes,"Authorization");
        let b=push_c(&mut bytes,"Bearer sample");
        let c=push_c(&mut bytes,"bad\0value");
        let d=push_c(&mut bytes,"");
        unsafe {
            assert_eq!(std::ffi::CStr::from_ptr(a).to_bytes(),b"Authorization");
            assert_eq!(std::ffi::CStr::from_ptr(b).to_bytes(),b"Bearer sample");
            assert_eq!(std::ffi::CStr::from_ptr(c).to_bytes(),b"");
            assert_eq!(std::ffi::CStr::from_ptr(d).to_bytes(),b"");
        }
    }
}

