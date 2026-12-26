//! Loopback-only virtual-host edge. No Zend, no tenant PHP in the edge.
//! Requests use a fixed administrator-configured upstream, never client URLs.
//! Buffered HTTP only; no upgrade, CONNECT or SSE compatibility claim.
use axum::{body::{Body,Bytes,to_bytes},extract::{Request,State,ConnectInfo},http::{header,HeaderMap,HeaderName,HeaderValue,Method,Response,StatusCode,Uri},Router};
use hyper_util::{client::legacy::{Client,connect::HttpConnector},rt::TokioExecutor};
use serde::Deserialize;
use std::{collections::HashMap,error::Error,net::SocketAddr,path::{Path,PathBuf},sync::{Arc,RwLock},time::Duration};
use tokio::{signal::unix::{signal,SignalKind},sync::{Semaphore,OwnedSemaphorePermit},time::timeout};
type Result<T>=std::result::Result<T,Box<dyn Error>>;
type Reply=Response<Body>;
const MAX_REQUEST:usize=8*1024*1024;
const MAX_RESPONSE:usize=16*1024*1024;
// Conservative reservation of the maximum request plus response payload.
const RESERVATION_MIB:u32=((MAX_REQUEST+MAX_RESPONSE)/(1024*1024)) as u32;
fn default_buffered_mib()->u32{512}
// Owned payloads retain admission even after the handler returns. Bytes clones
// and slices keep the owner alive while Hyper still references the payload.
// This bounds owned payloads, not all HTTP/TLS/kernel/allocator overhead.
struct Admission { _inflight:OwnedSemaphorePermit, _buffer:OwnedSemaphorePermit }
struct ReservedBytes { data:Bytes, _admission:Arc<Admission> }
impl AsRef<[u8]> for ReservedBytes {fn as_ref(&self)->&[u8]{self.data.as_ref()}}
fn reserved(data:Bytes,admission:Arc<Admission>)->Body{
    Body::from(Bytes::from_owner(ReservedBytes{data,_admission:admission}))
}
#[derive(Deserialize,PartialEq,Eq,Clone)]
#[serde(deny_unknown_fields)]
struct Tls { certificate:PathBuf,private_key:PathBuf }
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Site { hosts:Vec<String>, upstream:SocketAddr }
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct FileConfig { listen:SocketAddr, #[serde(default="default_limit")] max_inflight:usize,
    #[serde(default="default_buffered_mib")] max_buffered_mib:u32,
    #[serde(default)] tls:Option<Tls>, #[serde(default)] sites:Vec<Site> }
fn default_limit()->usize{128}
#[derive(PartialEq,Eq,Clone)]
struct Fixed { listen:SocketAddr,max_inflight:usize,max_buffered_mib:u32,tls:Option<Tls> }
fn hostname(s:&str)->Option<String>{
    if s.is_empty() || s.len()>253 || !s.split('.').all(|p|!p.is_empty() && p.len()<=63 && !p.starts_with('-') && !p.ends_with('-') && p.bytes().all(|b|b.is_ascii_alphanumeric()||b==b'-')){return None}
    Some(s.to_ascii_lowercase())
}
fn load(path:&Path)->Result<(Fixed,HashMap<String,SocketAddr>)>{
    let metadata=std::fs::metadata(path)?;
    if !metadata.is_file() || metadata.len()>1024*1024{return Err("invalid edge config file".into())}
    let raw:FileConfig=toml::from_str(&std::fs::read_to_string(path)?).map_err(|_|"invalid edge TOML")?;
    if !raw.listen.ip().is_loopback() || raw.listen.port()==0 || !(1..=4096).contains(&raw.max_inflight) || !(RESERVATION_MIB..=4096).contains(&raw.max_buffered_mib) || raw.sites.len()>256{return Err("invalid edge listener or limits".into())}
    let tls=raw.tls.map(|t|->Result<Tls>{
        let base=path.parent().ok_or("missing config directory")?;
        let certificate=std::fs::canonicalize(base.join(t.certificate))?;
        let private_key=std::fs::canonicalize(base.join(t.private_key))?;
        if !certificate.is_file() || !private_key.is_file(){return Err("invalid edge TLS files".into())}
        Ok(Tls{certificate,private_key})
    }).transpose()?;
    let mut hosts=HashMap::new();
    for site in raw.sites{
        if !site.upstream.ip().is_loopback() || site.upstream.port()==0 || site.upstream.port()==raw.listen.port() || site.hosts.is_empty() || site.hosts.len()>128{return Err("invalid site upstream or hosts".into())}
        for host in site.hosts{
            let host=hostname(&host).ok_or("invalid site hostname")?;
            if hosts.insert(host,site.upstream).is_some(){return Err("duplicate virtual host".into())}
        }
    }
    Ok((Fixed{listen:raw.listen,max_inflight:raw.max_inflight,max_buffered_mib:raw.max_buffered_mib,tls},hosts))
}
pub fn check(path:&Path)->Result<()>{load(path).map(|_|())}
struct Edge { hosts:RwLock<HashMap<String,SocketAddr>>, client:Client<HttpConnector,Body>, admission:Arc<Semaphore>,buffers:Arc<Semaphore>,tls:bool }
fn reply(status:StatusCode,msg:&'static str)->Reply{
    Response::builder().status(status).header(header::CONTENT_TYPE,"text/plain; charset=utf-8").body(Body::from(msg)).unwrap()
}
fn nominated(h:&HeaderMap)->std::result::Result<Vec<HeaderName>,()>{
    let mut names=Vec::new();
    for v in h.get_all(header::CONNECTION){
        for name in v.to_str().map_err(|_|())?.split(','){
            let name=HeaderName::from_bytes(name.trim().as_bytes()).map_err(|_|())?;
            if names.len()>=64{return Err(())}
            names.push(name);
        }
    }
    Ok(names)
}
fn strip(h:&mut HeaderMap,names:&[HeaderName]){
    for n in names{h.remove(n);}
    for n in ["connection","keep-alive","proxy-connection","proxy-authenticate","proxy-authorization","te","trailer","transfer-encoding","upgrade","expect","content-length"]{h.remove(n);}
}
async fn handle(State(edge):State<Arc<Edge>>,ConnectInfo(peer):ConnectInfo<SocketAddr>,req:Request)->Reply{
    if req.method()==Method::CONNECT || req.headers().contains_key(header::UPGRADE){return reply(StatusCode::NOT_IMPLEMENTED,"Tunnels and upgrades unsupported")}
    // No absolute-form forward proxy requests, including URI host overrides.
    if req.uri().scheme().is_some() || req.uri().authority().is_some(){return reply(StatusCode::BAD_REQUEST,"Origin-form required")}
    let mut hosts=req.headers().get_all(header::HOST).iter();
    let authority=match (hosts.next(),hosts.next()){
        (Some(v),None)=>match v.to_str().ok().and_then(|s|s.parse::<axum::http::uri::Authority>().ok()){
            Some(a)=>a,None=>return reply(StatusCode::BAD_REQUEST,"Invalid host")
        },
        _=>return reply(StatusCode::BAD_REQUEST,"Exactly one Host required")
    };
    let host=match hostname(authority.host()){Some(h)=>h,None=>return reply(StatusCode::BAD_REQUEST,"Invalid host")};
    let upstream=match edge.hosts.read(){Ok(map)=>map.get(&host).copied(),Err(_)=>return reply(StatusCode::SERVICE_UNAVAILABLE,"Routing unavailable")};
    let upstream=match upstream{Some(a)=>a,None=>return reply(StatusCode::MISDIRECTED_REQUEST,"Unknown host")};
    let names=match nominated(req.headers()){Ok(n)=>n,Err(_)=>return reply(StatusCode::BAD_REQUEST,"Invalid connection header")};
    if names.iter().any(|n|matches!(n.as_str(),"host"|"authorization"|"cookie"|"content-type"|"content-length"|"transfer-encoding")) || req.headers().get_all(header::AUTHORIZATION).iter().count()>1{
        return reply(StatusCode::BAD_REQUEST,"Ambiguous request headers")
    }
    let inflight=match edge.admission.clone().try_acquire_owned(){Ok(p)=>p,Err(_)=>return reply(StatusCode::SERVICE_UNAVAILABLE,"Edge admission limit reached")};
    let buffer=match edge.buffers.clone().try_acquire_many_owned(RESERVATION_MIB){Ok(p)=>p,Err(_)=>return reply(StatusCode::SERVICE_UNAVAILABLE,"Edge buffer budget reached")};
    let admission=Arc::new(Admission{_inflight:inflight,_buffer:buffer});
    let (mut parts,body)=req.into_parts();
    let path=parts.uri.path_and_query().map(|p|p.as_str()).unwrap_or("/");
    let uri=match format!("http://{upstream}{path}").parse::<Uri>(){Ok(u)=>u,Err(_)=>return reply(StatusCode::BAD_REQUEST,"Invalid request target")};
    let body=match timeout(Duration::from_secs(15),to_bytes(body,MAX_REQUEST)).await{
        Ok(Ok(b))=>b,Ok(Err(_))=>return reply(StatusCode::PAYLOAD_TOO_LARGE,"Invalid or oversized body"),Err(_)=>return reply(StatusCode::REQUEST_TIMEOUT,"Body timeout")
    };
    strip(&mut parts.headers,&names);
    // Remove all supplied forwarding/edge identity. Generate only observed
    // metadata, never treat a client header as trusted proxy information.
    let forwarded:Vec<_>=parts.headers.keys().filter(|n|n.as_str().starts_with("x-forwarded-")||matches!(n.as_str(),"forwarded"|"x-real-ip"|"x-original-url"|"x-rewrite-url")).cloned().collect();
    for n in forwarded{parts.headers.remove(n);}
    parts.headers.insert("x-forwarded-for",HeaderValue::from_str(&peer.ip().to_string()).unwrap());
    parts.headers.insert("x-forwarded-proto",HeaderValue::from_static(if edge.tls{"https"}else{"http"}));
    parts.headers.insert("x-forwarded-host",HeaderValue::from_str(authority.as_str()).unwrap());
    parts.headers.insert(header::HOST,HeaderValue::from_str(authority.as_str()).unwrap());
    let method=parts.method.clone();
    parts.uri=uri;
    parts.version=axum::http::Version::HTTP_11;
    // Do not retain arbitrary inbound request extensions.
    parts.extensions.clear();
    let outbound=Request::from_parts(parts,reserved(body,admission.clone()));
    match timeout(Duration::from_secs(60),async{
        let response=edge.client.request(outbound).await.map_err(|_|())?;
        let (mut parts,body)=response.into_parts();
        if parts.status==StatusCode::SWITCHING_PROTOCOLS{return Err(())}
        if parts.headers.get(header::CONTENT_TYPE).and_then(|v|v.to_str().ok()).is_some_and(|v|v.to_ascii_lowercase().starts_with("text/event-stream")){return Err(())}
        let names=nominated(&parts.headers)?;
        let length=parts.headers.get(header::CONTENT_LENGTH).cloned();
        strip(&mut parts.headers,&names);
        let data=to_bytes(Body::new(body),MAX_RESPONSE).await.map_err(|_|())?;
        if method==Method::HEAD{if let Some(v)=length{parts.headers.insert(header::CONTENT_LENGTH,v);}}
        parts.extensions.clear();
        Ok::<_,()>(Response::from_parts(parts,reserved(data,admission.clone())))
    }).await{
        Ok(Ok(r))=>r,Ok(Err(_))=>reply(StatusCode::BAD_GATEWAY,"Upstream response unavailable"),Err(_)=>reply(StatusCode::GATEWAY_TIMEOUT,"Upstream timeout")
    }
}
async fn wait_stop(){
    let mut term=signal(SignalKind::terminate()).expect("SIGTERM");
    let mut interrupt=signal(SignalKind::interrupt()).expect("SIGINT");
    tokio::select!{_=term.recv()=>{},_=interrupt.recv()=>{}}
}
pub async fn run(path:PathBuf)->Result<()>{
    let (fixed,hosts)=load(&path)?;
    let mut connector=HttpConnector::new();
    connector.set_connect_timeout(Some(Duration::from_secs(3)));
    connector.set_nodelay(true);
    let client=Client::builder(TokioExecutor::new()).pool_max_idle_per_host(16).pool_idle_timeout(Duration::from_secs(15)).retry_canceled_requests(false).build(connector);
    let edge=Arc::new(Edge{hosts:RwLock::new(hosts),client,admission:Arc::new(Semaphore::new(fixed.max_inflight)),buffers:Arc::new(Semaphore::new(fixed.max_buffered_mib as usize)),tls:fixed.tls.is_some()});
    let mut hup=signal(SignalKind::hangup())?;
    let reload_edge=edge.clone();let previous=fixed.clone();
    let reload=tokio::spawn(async move{
        while hup.recv().await.is_some(){
            let next_path=path.clone();
            match tokio::task::spawn_blocking(move||load(&next_path).map_err(|_|())).await{
                Ok(Ok((next,hosts))) if next==previous=>{
                    if let Ok(mut map)=reload_edge.hosts.write(){*map=hosts;println!("TENSEKAI_EDGE_RELOAD_OK");}
                },
                _=>eprintln!("TENSEKAI_EDGE_RELOAD_REJECTED keeping last valid routes"),
            }
        }
    });
    let router=Router::new().fallback(handle).with_state(edge).into_make_service_with_connect_info::<SocketAddr>();
    println!("PHrunner virtual host edge on {}",fixed.listen);
    let result=if let Some(tls)=fixed.tls{
        let config=axum_server::tls_rustls::RustlsConfig::from_pem_file(tls.certificate,tls.private_key).await?;
        let control=axum_server::Handle::new();let stop=control.clone();
        let shutdown=tokio::spawn(async move{wait_stop().await;stop.graceful_shutdown(Some(Duration::from_secs(30)));});
        let result=axum_server::bind_rustls(fixed.listen,config).handle(control).serve(router).await;
        shutdown.abort();result
    }else{
        let listener=tokio::net::TcpListener::bind(fixed.listen).await?;
        axum::serve(listener,router).with_graceful_shutdown(wait_stop()).await
    };
    reload.abort();result?;Ok(())
}
