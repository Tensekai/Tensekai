//! Standalone HTTP/3 ingress candidate. Existing HTTP request pipeline is
//! shared, TLS identity comes only from the QUIC handshake.
use crate::{App,Body,Bytes,Reply,MAX_REQUEST,quic_transport::{self,Limits},connection_limit,handle_transport,plain};
use axum::http::{header,Method,StatusCode,Version,Response,HeaderValue};
use axum::{Router,middleware::{self,Next},extract::Request};
use bytes::Buf;
use http_body::Body as HttpBody;
use std::{future::poll_fn,io,net::SocketAddr,pin::Pin,sync::{Arc,atomic::{AtomicBool,Ordering}},time::Duration};
use tokio::{sync::{Semaphore,watch},task::{JoinHandle,JoinSet},time::{timeout,timeout_at,Instant}};
const HANDSHAKE:Duration=Duration::from_secs(5);
const REQUEST_BODY:Duration=Duration::from_secs(15);
const WRITE:Duration=Duration::from_secs(30);
const BODY_SLOTS:usize=8;
const REQUEST_SLOTS:usize=256;
// Test-only diagnostics are deliberately phase labels, never request paths,
// credentials, cookie values, body bytes or raw protocol error strings.
fn phase(enabled:bool,label:&'static str){if enabled{eprintln!("SERVER_HTTP3_PHASE {label}")}}
// Only the enabled TCP router acquires this layer; the ordinary router
// remains unchanged. Short lifetime bounds stale hints on restart.
#[derive(Clone)]
pub struct Advertisement{port:u16,alive:Arc<AtomicBool>,drain:watch::Receiver<bool>}
pub fn tcp_router(router:Router,advertise:Option<Advertisement>)->Router{
    let Some(advertise)=advertise else{return router};let port=advertise.port;
    let value=HeaderValue::from_str(&format!("h3=\":{port}\"; ma=60")).expect("valid Alt-Svc");
    router.layer(middleware::from_fn(move|req:Request,next:Next|{
        let value=value.clone();let advertise=advertise.clone();async move{
            let tls=req.extensions().get::<axum::extract::ConnectInfo<crate::handoff_tls::DualPeer>>().is_none_or(|p|p.0.tls);
            let mut response=next.run(req).await;
            if tls&&response.status().is_success(){
                let value=if advertise.alive.load(Ordering::Acquire)&&!*advertise.drain.borrow(){value}else{HeaderValue::from_static("clear")};
                response.headers_mut().insert(header::ALT_SVC,value);
            }
            response
        }
    }))
}
pub struct Running{endpoint:quinn::Endpoint,task:Option<JoinHandle<()>>,drain:watch::Sender<bool>,alive:Arc<AtomicBool>}
struct TaskHealth(Arc<AtomicBool>);
impl Drop for TaskHealth{fn drop(&mut self){self.0.store(false,Ordering::Release);}}
impl Running{
    pub fn advertisement(&self,port:u16)->Advertisement{Advertisement{port,alive:self.alive.clone(),drain:self.drain.subscribe()}}
    pub fn drain_signal(&self)->watch::Sender<bool>{self.drain.clone()}
    pub async fn shutdown(mut self){
        let _=self.drain.send(true);
        if let Some(mut task)=self.task.take(){if timeout(Duration::from_secs(8),&mut task).await.is_err(){task.abort();}}
        self.endpoint.close(0u32.into(),b"shutdown");
        let _=timeout(Duration::from_secs(1),self.endpoint.wait_idle()).await;
    }
}
impl Drop for Running{
    fn drop(&mut self){self.alive.store(false,Ordering::Release);self.endpoint.close(0u32.into(),b"shutdown");if let Some(task)=self.task.take(){task.abort();}}
}
pub fn start(app:Arc<App>,local:SocketAddr,tls:&rustls::ServerConfig,limits:Limits,access:Option<Arc<connection_limit::Limit>>)->io::Result<Running>{
    let endpoint=quic_transport::endpoint(quic_transport::bind_loopback(local)?,quic_transport::server_config(tls,&limits)?)?;
    start_endpoint(app,local,endpoint,limits,access,false)
}
pub fn start_endpoint(app:Arc<App>,local:SocketAddr,endpoint:quinn::Endpoint,limits:Limits,access:Option<Arc<connection_limit::Limit>>,managed:bool)->io::Result<Running>{
    let worker=endpoint.clone();
    let (drain,mut draining)=watch::channel(false);
    let diagnostics=std::env::var_os("TENSEKAI_HTTP3_TEST_TRACE").as_deref()==Some(std::ffi::OsStr::new("1"));
    let alive=Arc::new(AtomicBool::new(true));let health=TaskHealth(alive.clone());
    let task=tokio::spawn(async move{
        let _health=health;
        let slots=Arc::new(Semaphore::new(limits.max_connections));
        let bodies=Arc::new(Semaphore::new(BODY_SLOTS));
        let total_requests=Arc::new(Semaphore::new(REQUEST_SLOTS));
        let mut connections=JoinSet::new();
        loop{
            tokio::select!{
                _=connections.join_next(),if !connections.is_empty()=>{},
                _=draining.changed()=>{break;},
                incoming=worker.accept()=>{
                    let Some(incoming)=incoming else{break};
                    phase(diagnostics,"incoming");
                    let incoming=if managed{if !incoming.remote_address_validated(){incoming.refuse();continue}incoming}else{
                        let Some(incoming)=quic_transport::validate_peer(incoming)else{phase(diagnostics,"address_retry");continue};incoming
                    };
                    let Ok(permit)=slots.clone().try_acquire_owned()else{incoming.refuse();continue};
                    let peer=incoming.remote_address();
                    let ip_lease=match &access{Some(l)=>match l.acquire(peer){Some(p)=>Some(p),None=>{incoming.refuse();continue}},None=>None};
                    let (app,limits,bodies)=(app.clone(),limits.clone(),bodies.clone());
                    let mut drain_connection=draining.clone();let total_requests=total_requests.clone();
                    connections.spawn(async move{
                        let (_permit,_ip_lease)=(permit,ip_lease);
                        let Ok(Ok(conn))=timeout(HANDSHAKE,async move{incoming.await}).await else{phase(diagnostics,"handshake_failed");return};
                        phase(diagnostics,"handshake_ok");
                        let guard=ConnectionGuard(conn.clone());
                        let Some(data)=conn.handshake_data().and_then(|v|v.downcast::<quinn::crypto::rustls::HandshakeData>().ok())else{return};
                        let Some(sni)=data.server_name else{return};
                        if data.protocol.as_deref()!=Some(b"h3")||!app.hosts.iter().any(|h|h.eq_ignore_ascii_case(&sni)){phase(diagnostics,"identity_rejected");return}
                        let Ok(Ok(mut h3))=timeout(HANDSHAKE,limits.h3().build::<_,Bytes>(h3_quinn::Connection::new(conn))).await else{phase(diagnostics,"h3_setup_failed");return};
                        phase(diagnostics,"h3_setup_ok");
                        let mut requests=JoinSet::new();
                        let request_slots=Arc::new(Semaphore::new(limits.max_streams as usize));
                        let mut closing=false;
                        loop{
                            tokio::select!{
                                _=requests.join_next(),if !requests.is_empty()=>{},
                                _=drain_connection.changed(),if !closing=>{
                                    closing=true;
                                    if !matches!(timeout(HANDSHAKE,h3.shutdown(0)).await,Ok(Ok(()))){break}
                                },
                                resolved=h3.accept()=>{
                                    let Ok(Some(resolver))=resolved else{phase(diagnostics,"accept_closed");break};
                                    phase(diagnostics,"request_accepted");
                                    let Ok(slot)=request_slots.clone().try_acquire_owned()else{drop(resolver);continue};
                                    let Ok(total)=total_requests.clone().try_acquire_owned()else{drop(resolver);continue};
                                    let (app,bodies,sni)=(app.clone(),bodies.clone(),sni.clone());
                                    requests.spawn(async move{
                                        let (_slot,_total)=(slot,total);
                                        let Ok(Ok((mut req,mut stream)))=timeout(HANDSHAKE,resolver.resolve_request()).await else{phase(diagnostics,"headers_failed");return};
                                        phase(diagnostics,"headers_ok");
                                        *req.version_mut()=Version::HTTP_3;
                                        let head=req.method()==Method::HEAD;
                                        let invalid=req.uri().scheme_str()!=Some("https")||
                                            req.uri().authority().is_none_or(|a|a.as_str().contains('@')||!a.host().eq_ignore_ascii_case(&sni))||
                                            req.headers().keys().any(|n|forbidden(n.as_str()))||
                                            req.headers().get_all(header::TE).iter().any(|v|!v.as_bytes().eq_ignore_ascii_case(b"trailers"))||
                                            req.headers().get_all(header::CONTENT_LENGTH).iter().count()>1;
                                        let declared=req.headers().get(header::CONTENT_LENGTH).map(|v|v.to_str().ok().and_then(|s|s.parse::<usize>().ok()));
                                        let (mut stream,mut recv)=stream.split();
                                        let response:Reply=if invalid||declared==Some(None){
                                            recv.stop_sending(h3::error::Code::H3_MESSAGE_ERROR);
                                            plain(StatusCode::BAD_REQUEST,"Invalid HTTP/3 request")
                                        }else if req.uri().path().starts_with(crate::acme_files::PREFIX){
                                            recv.stop_sending(h3::error::Code::H3_REQUEST_CANCELLED);plain(StatusCode::NOT_FOUND,"Not found")
                                        }else if req.method()==Method::CONNECT{
                                            recv.stop_sending(h3::error::Code::H3_REQUEST_CANCELLED);
                                            plain(StatusCode::METHOD_NOT_ALLOWED,"HTTP/3 CONNECT unsupported")
                                        }else if declared.flatten().is_some_and(|n|n>MAX_REQUEST){
                                            recv.stop_sending(h3::error::Code::H3_REQUEST_CANCELLED);
                                            plain(StatusCode::PAYLOAD_TOO_LARGE,"Request too large")
                                        }else{
                                            // Read at most one data frame before dispatch; subsequent
                                            // frames are pulled only when the application consumes Body.
                                            // Empty requests retain an exact zero size hint for cache/ACL.
                                            let deadline=Instant::now()+REQUEST_BODY;
                                            match timeout_at(deadline,recv.recv_data()).await{
                                                Ok(Ok(None))=>{
                                                    let good=declared.flatten().unwrap_or(0)==0&&matches!(timeout_at(deadline,recv.recv_trailers()).await,Ok(Ok(None)));
                                                    if good{handle_transport(app,peer,local,true,req.map(|_|Body::empty())).await}
                                                    else{recv.stop_sending(h3::error::Code::H3_MESSAGE_ERROR);plain(StatusCode::BAD_REQUEST,"Invalid HTTP/3 request body")}
                                                },
                                                Ok(Ok(Some(mut first)))=>{
                                                    let first=first.copy_to_bytes(first.remaining());
                                                    if first.len()>MAX_REQUEST||declared.flatten().is_some_and(|n|first.len()>n){
                                                        recv.stop_sending(h3::error::Code::H3_MESSAGE_ERROR);plain(StatusCode::BAD_REQUEST,"Invalid HTTP/3 request body")
                                                    }else if let Ok(permit)=bodies.clone().try_acquire_owned(){
                                                        // Body stream owns the receive half and admission permit;
                                                        // cancelled consumers stop the QUIC receive stream on drop.
                                                        let upload=Upload{recv,first:Some(first),seen:0,declared:declared.flatten(),deadline,_permit:permit,done:false};
                                                        let body=Body::from_stream(futures_util::stream::unfold(upload,|mut u|async move{
                                                            if u.done{return None}
                                                            let next=if let Some(first)=u.first.take(){Ok(Some(first))}
                                                            else{match timeout_at(u.deadline,u.recv.recv_data()).await{
                                                                Ok(Ok(Some(mut data)))=>Ok(Some(data.copy_to_bytes(data.remaining()))),
                                                                Ok(Ok(None))=>Ok(None),
                                                                _=>Err(io::Error::new(io::ErrorKind::InvalidData,"HTTP/3 upload failed")),
                                                            }};
                                                            match next{
                                                                Ok(Some(bytes))=>{
                                                                    u.seen=u.seen.saturating_add(bytes.len());
                                                                    if u.seen>MAX_REQUEST||u.declared.is_some_and(|n|u.seen>n){
                                                                        u.cancel();return Some((Err(io::Error::new(io::ErrorKind::InvalidData,"HTTP/3 body limit")),u))
                                                                    }
                                                                    Some((Ok(bytes),u))
                                                                }
                                                                Ok(None)=>{
                                                                    let valid=u.declared.is_none_or(|n|n==u.seen)&&matches!(timeout_at(u.deadline,u.recv.recv_trailers()).await,Ok(Ok(None)));
                                                                    if valid{u.done=true;None}else{u.cancel();Some((Err(io::Error::new(io::ErrorKind::InvalidData,"HTTP/3 body length or trailers")),u))}
                                                                }
                                                                Err(e)=>{u.cancel();Some((Err(e),u))}
                                                            }
                                                        }));
                                                        handle_transport(app,peer,local,true,req.map(|_|body)).await
                                                    }else{recv.stop_sending(h3::error::Code::H3_REQUEST_CANCELLED);plain(StatusCode::SERVICE_UNAVAILABLE,"HTTP/3 upload admission")}
                                                },
                                                Ok(Err(_))=>plain(StatusCode::BAD_REQUEST,"Invalid HTTP/3 request body"),
                                                Err(_)=>{recv.stop_sending(h3::error::Code::H3_REQUEST_CANCELLED);plain(StatusCode::REQUEST_TIMEOUT,"Request body timeout")}
                                            }
                                        };
                                        phase(diagnostics,"response_ready");
                                        let (mut parts,mut body)=response.into_parts();
                                        for name in ["connection","transfer-encoding","keep-alive","upgrade","proxy-connection","trailer","te","proxy-authenticate","proxy-authorization"]{parts.headers.remove(name);}
                                        let no_body=head||parts.status.is_informational()||matches!(parts.status,StatusCode::NO_CONTENT|StatusCode::NOT_MODIFIED);
                                        if !matches!(timeout(WRITE,stream.send_response(Response::from_parts(parts,()))).await,Ok(Ok(()))){phase(diagnostics,"response_headers_failed");stream.stop_stream(h3::error::Code::H3_INTERNAL_ERROR);return}
                                        phase(diagnostics,"response_headers_sent");
                                        if !no_body{
                                            loop{
                                                let frame=poll_fn(|cx|Pin::new(&mut body).poll_frame(cx)).await;
                                                match frame{
                                                    Some(Ok(frame))=>match frame.into_data(){
                                                        Ok(data)=>{if !matches!(timeout(WRITE,stream.send_data(data)).await,Ok(Ok(()))){return}},
                                                        Err(_)=>return,
                                                    },
                                                    Some(Err(_))=>return,
                                                    None=>break,
                                                }
                                            }
                                        }
                                        if matches!(timeout(WRITE,stream.finish()).await,Ok(Ok(()))){phase(diagnostics,"response_finished");}
                                        else{phase(diagnostics,"finish_failed");stream.stop_stream(h3::error::Code::H3_INTERNAL_ERROR);}
                                    });
                                }
                            }
                        }
                        if closing{while requests.join_next().await.is_some(){} tokio::time::sleep(Duration::from_millis(250)).await;}
                        drop(guard);
                    });
                }
            }
        }
        // Existing connections keep their routing and finish in-flight work.
        // Refuse new handshakes while waiting; outer shutdown bounds drain.
        while !connections.is_empty(){tokio::select!{
            _=connections.join_next()=>{},
            incoming=worker.accept()=>{if let Some(incoming)=incoming{incoming.refuse();}else{break}}
        }}
    });
    println!("SERVER_HTTP3_ENDPOINT_READY {local}");
    Ok(Running{endpoint,task:Some(task),drain,alive})
}
struct Upload{
    recv:h3::server::RequestStream<h3_quinn::RecvStream,Bytes>,
    first:Option<Bytes>,seen:usize,declared:Option<usize>,deadline:Instant,
    _permit:tokio::sync::OwnedSemaphorePermit,done:bool,
}
impl Upload{fn cancel(&mut self){if !self.done{self.recv.stop_sending(h3::error::Code::H3_REQUEST_CANCELLED);self.done=true;}}}
impl Drop for Upload{fn drop(&mut self){self.cancel();}}
struct ConnectionGuard(quinn::Connection);
impl Drop for ConnectionGuard{fn drop(&mut self){self.0.close(0u32.into(),b"connection closed");}}
fn forbidden(name:&str)->bool{matches!(name,"connection"|"transfer-encoding"|"keep-alive"|"upgrade"|"proxy-connection"|"trailer"|"proxy-authenticate"|"proxy-authorization")}
#[cfg(test)]
mod tests{
    use super::*;
    #[test]fn reject_connection_specific_fields(){
        for h in ["connection","upgrade","transfer-encoding","proxy-connection"]{assert!(forbidden(h))}
        for h in ["content-length","authorization","cookie","range"]{assert!(!forbidden(h))}
    }
}
