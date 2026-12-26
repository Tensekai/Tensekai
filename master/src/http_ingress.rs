//! HTTP ingress arbitration for dual-listener hosting. Application sockets
//! remain untouched. Only TLS-site policy requests are consumed by the master.
use crate::{audit::Sink,acme_http01::{self,Target},handoff::{self,LiveRoutes}};
use std::{collections::HashMap,io,net::SocketAddr,os::fd::AsRawFd,path::PathBuf,sync::Arc,time::{Duration,Instant}};
use tokio::{io::{AsyncReadExt,AsyncWriteExt},net::{TcpListener,TcpStream},sync::Semaphore,time::{sleep,timeout}};
pub(crate) struct Policy{pub redirect:bool,pub challenge_dir:Option<PathBuf>}
type Policies=HashMap<String,Policy>;
const HEADER_LIMIT:usize=16384;
fn bad(s:&'static str)->io::Error{io::Error::new(io::ErrorKind::InvalidData,s)}
fn redirect_location(host:&str,https_port:u16,path:&str)->String{
    if https_port==443{format!("Location: https://{host}{path}\r\n")}
    else{format!("Location: https://{host}:{https_port}{path}\r\n")}
}
async fn response(stream:&mut TcpStream,status:&str,location:&str,body:&[u8])->io::Result<()>{
    let head=format!("HTTP/1.1 {status}\r\n{location}Content-Type: application/octet-stream\r\nContent-Length: {}\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n",body.len());
    stream.write_all(head.as_bytes()).await?;
    stream.write_all(body).await?;
    stream.shutdown().await
}
async fn route(mut stream:TcpStream,routes:Arc<LiveRoutes>,policies:Arc<Policies>,https_port:u16,audit:Option<Sink>)->io::Result<()>{
    let started=audit.as_ref().map(|_|Instant::now());
    let peer=if audit.is_some(){stream.peer_addr().ok().map(|p|p.ip())}else{None};
    let mut buf=[0u8;HEADER_LIMIT];
    let (n,host)=loop{
        let n=stream.peek(&mut buf).await?;
        if n==0{return Ok(())}
        if let Some(host)=handoff::classify(&buf[..n])?{break(n,host)}
        if n==buf.len(){return Err(bad("HTTP header limit"))}
        sleep(Duration::from_millis(1)).await;
    };
    // TLS policy hosts and HTTP application hosts are disjoint. Application
    // requests (including bodies and keep-alive) are never consumed here.
    if routes.contains_key(&host){
        return handoff::transfer(&routes,&host,stream.as_raw_fd())
    }
    let Some(policy)=policies.get(&host)else{return Err(bad("unknown HTTP host"))};
    // Policy requests are terminal, bodyless and cannot be pipelined. Validate
    // the entire peeked request before reading only those exact bytes.
    let (parsed_host,target)=match acme_http01::parse_request(&buf[..n],policy.redirect){
        Ok(v)=>v,
        Err(_)=>{let result=response(&mut stream,"400 Bad Request","",b"").await;
            if let (Some(a),Some(t))=(&audit,started){a.ingress("invalid_policy_request",&host,400,peer,t.elapsed(),result.is_ok());}return result}
    };
    if parsed_host!=host{return Err(bad("inconsistent HTTP host"))}
    let mut consumed=vec![0u8;n];stream.read_exact(&mut consumed).await?;
    if consumed!=buf[..n]{return Err(bad("HTTP request changed"))}
    let (code,status,result)=match target{
        Target::Challenge(token)=>{
            // File I/O only on explicit, protected ACME webroots, never on
            // application paths. Directory and token verification are shared
            // with the standalone responder. No application fallback.
            let body=policy.challenge_dir.as_ref().and_then(|dir|acme_http01::read_token(dir,token).ok());
            match body{
                Some(body)=>("acme_challenge",200,response(&mut stream,"200 OK","",&body).await),
                None=>("acme_challenge",404,response(&mut stream,"404 Not Found","",b"").await)
            }
        }
        Target::Redirect(path)=>{
            let location=redirect_location(&host,https_port,path);
            ("https_redirect",308,response(&mut stream,"308 Permanent Redirect",&location,b"").await)
        }
    };
    if let (Some(a),Some(t))=(&audit,started){a.ingress(code,&host,status,peer,t.elapsed(),result.is_ok());}
    result
}
pub(crate) async fn dispatch(listener:TcpListener,listen:SocketAddr,routes:LiveRoutes,policies:Policies,https_port:u16,audit:Option<Sink>)->io::Result<()>{
    if policies.is_empty(){return handoff::dispatch_bound(listener,listen,routes,false).await}
    if listener.local_addr()?!=listen||routes.len()+policies.len()>256||https_port==0||
        policies.keys().any(|h|routes.contains_key(h)){return Err(bad("invalid HTTP policy routing"))}
    let routes=Arc::new(routes);let policies=Arc::new(policies);
    let slots=Arc::new(Semaphore::new(128));
    let mut term=tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())?;
    let mut intr=tokio::signal::unix::signal(tokio::signal::unix::SignalKind::interrupt())?;
    println!("TENSEKAI_HANDOFF_READY {listen}");
    loop{
        tokio::select!{
            _=term.recv()=>break,
            _=intr.recv()=>break,
            accepted=listener.accept()=>{
                let (stream,_)=accepted?;
                let mut peek=[0u8;HEADER_LIMIT];
                let n=unsafe{libc::recv(stream.as_raw_fd(),peek.as_mut_ptr().cast(),peek.len(),libc::MSG_PEEK|libc::MSG_DONTWAIT)};
                if n>0{
                    match handoff::classify(&peek[..n as usize]){
                        Ok(Some(host)) if routes.contains_key(&host)=>{
                            let _=handoff::transfer(&routes,&host,stream.as_raw_fd());continue
                        }
                        Err(_)=>continue,
                        _=>{}
                    }
                }else if n==0{continue}
                let Ok(permit)=slots.clone().try_acquire_owned()else{continue};
                let routes=routes.clone();let policies=policies.clone();let audit=audit.clone();
                tokio::spawn(async move{
                    let _permit=permit;
                    let _=timeout(Duration::from_secs(3),route(stream,routes,policies,https_port,audit)).await;
                });
            }
        }
    }
    Ok(())
}

#[cfg(test)]
mod tests{
    use super::*;
    #[test]
    fn redirect_keeps_host_for_audit(){
        let host=String::from("example.test");
        assert_eq!(redirect_location(&host,443,"/shop?q=1"),"Location: https://example.test/shop?q=1\r\n");
        assert_eq!(redirect_location(&host,8443,"/shop?q=1"),"Location: https://example.test:8443/shop?q=1\r\n");
        assert_eq!(host,"example.test");
    }
}
