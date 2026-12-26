//! Experimental Linux HTTP/1.1 connection handoff, loopback only.
//! The trusted launcher creates private inherited Unix datagram socket pairs.
//! No public bind, TLS, automatic supervisor or cross-UID deployment yet.
use axum::{http::{header::HeaderName,uri::Authority},serve::Listener};
use std::{collections::HashMap,io,net::SocketAddr,os::{fd::{AsRawFd,FromRawFd,OwnedFd,RawFd},unix::net::UnixDatagram},sync::{Arc,RwLock},time::Duration};
use tokio::{io::unix::AsyncFd,net::{TcpListener,TcpStream},sync::Semaphore,time::{timeout,sleep}};
const HEADER_LIMIT:usize=16384;
const CLIENT_HELLO_LIMIT:usize=65536;
const CLASSIFY_TIMEOUT:Duration=Duration::from_secs(2);
const MAX_CLASSIFY:usize=128;
fn invalid(msg:&'static str)->io::Error{io::Error::new(io::ErrorKind::InvalidData,msg)}
pub(crate) fn valid_host(s:&str)->bool{!s.is_empty()&&s.len()<=253&&s.split('.').all(|p|!p.is_empty()&&p.len()<=63&&!p.starts_with('-')&&!p.ends_with('-')&&p.bytes().all(|b|b.is_ascii_alphanumeric()||b==b'-'))}
// Only a private launcher-supplied, connected Unix datagram descriptor is accepted.
// Ownership is transferred once from the launcher, never taken from HTTP input.
pub fn inherited(raw:RawFd)->io::Result<UnixDatagram>{
    if raw<3{return Err(invalid("invalid inherited descriptor"))}
    let mut kind=0i32;let mut len=std::mem::size_of::<i32>() as libc::socklen_t;
    if unsafe{libc::getsockopt(raw,libc::SOL_SOCKET,libc::SO_TYPE,(&mut kind as *mut i32).cast(),&mut len)}!=0||kind!=libc::SOCK_DGRAM{return Err(invalid("expected Unix datagram"))}
    let sock=unsafe{UnixDatagram::from_raw_fd(raw)};
    sock.peer_addr()?;sock.local_addr()?;
    sock.set_nonblocking(true)?;
    if unsafe{libc::fcntl(raw,libc::F_SETFD,libc::FD_CLOEXEC)}<0{return Err(io::Error::last_os_error())}
    Ok(sock)
}
// Protected deployment authorization must come from a supervising root
// process, not from a worker-supplied environment value or request metadata.
pub(crate) fn protected_parent(sock:&UnixDatagram)->bool{
    let mut peer:libc::ucred=unsafe{std::mem::zeroed()};
    let mut len=std::mem::size_of::<libc::ucred>() as libc::socklen_t;
    unsafe{libc::geteuid()!=0&&
        libc::getsockopt(sock.as_raw_fd(),libc::SOL_SOCKET,libc::SO_PEERCRED,
                        (&mut peer as *mut libc::ucred).cast(),&mut len)==0&&
        len as usize==std::mem::size_of::<libc::ucred>()&&peer.uid==0&&peer.pid==libc::getppid()}
}
fn send_fd(sock:&UnixDatagram,fd:RawFd)->io::Result<()>{
    let mut tag=[1u8];
    let mut iov=libc::iovec{iov_base:tag.as_mut_ptr().cast(),iov_len:1};
    let mut control=[0usize;8];
    let mut msg:libc::msghdr=unsafe{std::mem::zeroed()};
    msg.msg_iov=&mut iov;msg.msg_iovlen=1;
    msg.msg_control=control.as_mut_ptr().cast();
    unsafe{
        msg.msg_controllen=libc::CMSG_SPACE(std::mem::size_of::<RawFd>() as u32) as usize;
        let c=libc::CMSG_FIRSTHDR(&msg);
        (*c).cmsg_level=libc::SOL_SOCKET;(*c).cmsg_type=libc::SCM_RIGHTS;
        (*c).cmsg_len=libc::CMSG_LEN(std::mem::size_of::<RawFd>() as u32) as usize;
        std::ptr::write_unaligned(libc::CMSG_DATA(c).cast::<RawFd>(),fd);
        let n=libc::sendmsg(sock.as_raw_fd(),&msg,libc::MSG_NOSIGNAL|libc::MSG_DONTWAIT);
        if n<0{return Err(io::Error::last_os_error())}
        if n!=1{return Err(invalid("short descriptor datagram"))}
    }
    Ok(())
}
fn recv_fd(sock:&UnixDatagram)->io::Result<OwnedFd>{
    let mut tag=[0u8];let mut iov=libc::iovec{iov_base:tag.as_mut_ptr().cast(),iov_len:1};
    let mut control=[0usize;16];let mut msg:libc::msghdr=unsafe{std::mem::zeroed()};
    msg.msg_iov=&mut iov;msg.msg_iovlen=1;msg.msg_control=control.as_mut_ptr().cast();msg.msg_controllen=std::mem::size_of_val(&control);
    let mut received:Option<OwnedFd>=None;let mut bad=false;
    unsafe{
        let n=libc::recvmsg(sock.as_raw_fd(),&mut msg,libc::MSG_CMSG_CLOEXEC|libc::MSG_DONTWAIT);
        if n<0{return Err(io::Error::last_os_error())}
        if n!=1||tag[0]!=1||msg.msg_flags&(libc::MSG_TRUNC|libc::MSG_CTRUNC)!=0{bad=true;}
        let mut c=libc::CMSG_FIRSTHDR(&msg);
        while !c.is_null(){
            let h=&*c;let base=libc::CMSG_LEN(0) as usize;
            if h.cmsg_len<base{bad=true;break}
            if h.cmsg_level==libc::SOL_SOCKET&&h.cmsg_type==libc::SCM_RIGHTS{
                let size=h.cmsg_len-base;
                if size%std::mem::size_of::<RawFd>()!=0{bad=true;}
                for i in 0..size/std::mem::size_of::<RawFd>(){
                    let fd=std::ptr::read_unaligned(libc::CMSG_DATA(c).cast::<RawFd>().add(i));
                    let owned=OwnedFd::from_raw_fd(fd);
                    if received.is_some(){bad=true;drop(owned)}else{received=Some(owned)}
                }
            }else{bad=true;}
            c=libc::CMSG_NXTHDR(&msg,c);
        }
    }
    if bad{return Err(invalid("invalid descriptor datagram"))}
    received.ok_or_else(||invalid("missing descriptor"))
}
// Non-consuming strict routing subset. Hyper still parses actual HTTP and
// the worker enforces its own host allowlist on every request.
pub(crate) fn classify(buf:&[u8])->io::Result<Option<String>>{
    let Some(end)=buf.windows(4).position(|x|x==b"\r\n\r\n")else{return Ok(None)};
    let head=&buf[..end];let mut lines=head.split(|&b|b==b'\n');
    let first=lines.next().unwrap_or_default().strip_suffix(b"\r").unwrap_or_default();
    let mut parts=first.split(|&b|b==b' ');
    let method=parts.next().unwrap_or_default();let target=parts.next().unwrap_or_default();let version=parts.next().unwrap_or_default();
    if method.is_empty()||method==b"CONNECT"||!target.starts_with(b"/")||target.starts_with(b"//")||version!=b"HTTP/1.1"||parts.next().is_some(){return Err(invalid("unsupported request line"))}
    let mut host=None;
    for raw in lines{
        let line=raw.strip_suffix(b"\r").unwrap_or(raw);
        let Some(colon)=line.iter().position(|&b|b==b':')else{return Err(invalid("invalid header"))};
        let name=HeaderName::from_bytes(&line[..colon]).map_err(|_|invalid("invalid header name"))?;
        let v=&line[colon+1..];if v.iter().any(|&b|b<32&&b!=9||b==127){return Err(invalid("invalid header value"))}
        if name==axum::http::header::HOST{
            if host.is_some(){return Err(invalid("duplicate host"))}
            let v=std::str::from_utf8(v).map_err(|_|invalid("invalid host"))?.trim_matches([' ','\t']);
            if v.contains('@'){return Err(invalid("host userinfo not allowed"))}
            let a=v.parse::<Authority>().map_err(|_|invalid("invalid host"))?;
            if !valid_host(a.host()){return Err(invalid("invalid hostname"))}
            host=Some(a.host().to_ascii_lowercase());
        }
    }
    host.map(Some).ok_or_else(||invalid("missing host"))
}
// The accept loop tries a single nonblocking peek before allocating/spawning a task.
 // An incomplete initial header always follows the same bounded asynchronous path.
// Stable host slots: a generation is published only after readiness.
pub type RouteSlot=Arc<RwLock<Option<Arc<UnixDatagram>>>>;
pub type LiveRoutes=HashMap<String,Vec<RouteSlot>>;
static ROUTE_SEQUENCE:std::sync::atomic::AtomicUsize=std::sync::atomic::AtomicUsize::new(0);
pub(crate) fn transfer(routes:&LiveRoutes,host:&str,fd:RawFd)->io::Result<()>{
    let slots=routes.get(host).ok_or_else(||invalid("unknown host"))?;
    if slots.is_empty(){return Err(invalid("worker unavailable"))}
    let start=ROUTE_SEQUENCE.fetch_add(1,std::sync::atomic::Ordering::Relaxed)%slots.len();
    for offset in 0..slots.len(){
        let guard=slots[(start+offset)%slots.len()].read().map_err(|_|invalid("route state poisoned"))?;
        let Some(sock)=guard.as_ref() else{continue};
        match send_fd(sock,fd){
            Ok(())=>return Ok(()),
            // Datagram send failed before any FD was transferred. A
            // successful send is never retried on any other worker.
            Err(e) if matches!(e.kind(),io::ErrorKind::WouldBlock|io::ErrorKind::ConnectionRefused|io::ErrorKind::NotConnected)=>continue,
            Err(e)=>return Err(e)
        }
    }
    Err(invalid("all workers unavailable"))
}
fn try_route_now(stream:&TcpStream,routes:&LiveRoutes)->io::Result<bool>{
    let mut buf=[0u8;HEADER_LIMIT];
    let n=unsafe{libc::recv(stream.as_raw_fd(),buf.as_mut_ptr().cast(),buf.len(),libc::MSG_PEEK|libc::MSG_DONTWAIT)};
    if n<0{
        let e=io::Error::last_os_error();
        return if matches!(e.kind(),io::ErrorKind::WouldBlock|io::ErrorKind::Interrupted){Ok(false)}else{Err(e)}
    }
    if n==0{return Err(invalid("closed before header"))}
    let Some(host)=classify(&buf[..n as usize])?else{
        return if n as usize==HEADER_LIMIT{Err(invalid("header limit"))}else{Ok(false)}
    };
    transfer(routes,&host,stream.as_raw_fd())?;
    Ok(true)
}
// Rustls parses only the public ClientHello copied from MSG_PEEK; the
// original bytes stay in the TCP socket and all key/handshake work stays in worker.
fn classify_tls(buf:&[u8])->io::Result<Option<String>>{
    let mut acceptor=rustls::server::Acceptor::default();
    let mut input=io::Cursor::new(buf);
    while (input.position() as usize)<buf.len(){
        if acceptor.read_tls(&mut input)?==0{break}
        if let Some(hello)=acceptor.accept().map_err(|_|invalid("invalid TLS ClientHello"))?{
            let info=hello.client_hello();
            let host=info.server_name().ok_or_else(||invalid("TLS SNI required"))?;
            if !valid_host(host){return Err(invalid("invalid TLS server name"))}
            return Ok(Some(host.to_ascii_lowercase()))
        }
    }
    Ok(None)
}
async fn route(stream:TcpStream,routes:Arc<LiveRoutes>,tls:bool)->io::Result<()>{
    let host=timeout(CLASSIFY_TIMEOUT,async{
        let limit=if tls{CLIENT_HELLO_LIMIT}else{HEADER_LIMIT};
        let mut buf=vec![0u8;limit];
        loop{
            let n=stream.peek(&mut buf).await?;
            if n==0{return Err(invalid("closed before header"))}
            if let Some(host)=if tls{classify_tls(&buf[..n])?}else{classify(&buf[..n])?}{return Ok(host)}
            if n==limit{return Err(invalid("header limit"))}
            // Existing unread bytes remain readable; avoid a busy-spin on fragmentation.
            sleep(Duration::from_millis(1)).await;
        }
    }).await.map_err(|_|invalid("classification timeout"))??;
    // One successful transfer only. No retry, no second HTTP connection.
    transfer(&routes,&host,stream.as_raw_fd())?;
    Ok(())
}
pub async fn dispatch(listen:SocketAddr,routes:HashMap<String,Arc<UnixDatagram>>)->io::Result<()>{dispatch_mode(listen,routes,false).await}
pub async fn dispatch_mode(listen:SocketAddr,routes:HashMap<String,Arc<UnixDatagram>>,tls:bool)->io::Result<()>{
    let routes=routes.into_iter().map(|(host,sock)|(host,vec![Arc::new(RwLock::new(Some(sock)))])).collect();
    dispatch_live(listen,routes,tls).await
}
pub async fn dispatch_live(listen:SocketAddr,routes:LiveRoutes,tls:bool)->io::Result<()>{
    dispatch_live_mode(listen,routes,tls,false).await
}
// Only the isolated supervisor can explicitly select this mode. Keep the
// existing dispatcher entry points loopback-only.
pub async fn dispatch_live_mode(listen:SocketAddr,routes:LiveRoutes,tls:bool,public:bool)->io::Result<()>{
    let standard_port=if tls{443}else{80};
    if listen.port()==0||routes.is_empty()||routes.len()>256||
        (!public&&!listen.ip().is_loopback())||(public&&listen.port()<1024&&listen.port()!=standard_port){
        return Err(invalid("loopback or explicitly enabled public handoff required"))
    }
    let listener=TcpListener::bind(listen).await?;
    dispatch_bound(listener,listen,routes,tls).await
}
// Supervisor may bind both listeners before either announces readiness.
pub async fn dispatch_bound(listener:TcpListener,listen:SocketAddr,routes:LiveRoutes,tls:bool)->io::Result<()>{
    if routes.is_empty()||routes.len()>256||listener.local_addr()?!=listen{return Err(invalid("invalid bound dispatcher"))}
    let routes=Arc::new(routes);let slots=Arc::new(Semaphore::new(MAX_CLASSIFY));
    let fast=!tls&&std::env::var("PHRUNNER_HANDOFF_FAST").as_deref()!=Ok("0");
    println!("PHRUNNER_HANDOFF_READY {listen}");
    let mut term=tokio::signal::unix::signal(tokio::signal::unix::SignalKind::terminate())?;
    let mut intr=tokio::signal::unix::signal(tokio::signal::unix::SignalKind::interrupt())?;
    loop{
        tokio::select!{
            _=term.recv()=>break,
            _=intr.recv()=>break,
            result=listener.accept()=>{
                let (stream,_)=result?;
                if fast{match try_route_now(&stream,&routes){Ok(false)=>{},Ok(true)|Err(_)=>continue}}
                let Ok(permit)=slots.clone().try_acquire_owned()else{continue};
                let routes=routes.clone();
                tokio::spawn(async move{let _permit=permit;let _=route(stream,routes,tls).await;});
            }
        }
    }
    Ok(())
}
#[derive(Clone,Copy,Debug)]
pub struct HandoffPeer(pub SocketAddr);
impl axum::extract::connect_info::Connected<axum::serve::IncomingStream<'_,HandoffListener>> for HandoffPeer {
    fn connect_info(stream:axum::serve::IncomingStream<'_,HandoffListener>)->Self{
        Self(*stream.remote_addr())
    }
}
pub struct HandoffListener{sock:AsyncFd<UnixDatagram>,local:SocketAddr,secondary:Option<SocketAddr>,public_tls:bool}
impl HandoffListener{
    pub fn new(sock:UnixDatagram,local:SocketAddr)->io::Result<Self>{
        Self::new_mode(sock,local,false)
    }
    pub fn new_mode(sock:UnixDatagram,local:SocketAddr,public_tls:bool)->io::Result<Self>{
        Self::new_public_mode(sock,local,public_tls,false)
    }
    pub fn new_public_mode(sock:UnixDatagram,local:SocketAddr,public_tls:bool,public_http:bool)->io::Result<Self>{
        if public_tls&&public_http{return Err(invalid("conflicting public handoff modes"))}
        Self::new_inner(sock,local,None,public_tls,public_http,false,false,false)
    }
    pub fn new_dual(sock:UnixDatagram,local:SocketAddr,http:SocketAddr,acme:bool)->io::Result<Self>{
        if local.port()==http.port()||http.port()==0||(http.port()<1024&&http.port()!=80){return Err(invalid("invalid secondary HTTP endpoint"))}
        Self::new_inner(sock,local,Some(http),true,false,acme,false,false)
    }
    pub fn new_pending_tls(sock:UnixDatagram,local:SocketAddr,http:SocketAddr)->io::Result<Self>{
        if local.port()==http.port()||http.port()==0||(http.port()<1024&&http.port()!=80){return Err(invalid("invalid initial HTTP endpoint"))}
        // Accept only the actual HTTP endpoint; descriptors from the reserved
        // HTTPS port are dropped, never interpreted as plaintext.
        Self::new_inner(sock,http,None,false,true,true,true,false)
    }
    pub(crate) fn new_probe_deploy(sock:UnixDatagram,local:SocketAddr)->io::Result<Self>{
        if !local.ip().is_loopback()||!protected_parent(&sock){return Err(invalid("invalid protected probe handoff"))}
        Self::new_inner(sock,local,None,false,false,false,false,true)
    }
    fn new_inner(sock:UnixDatagram,local:SocketAddr,secondary:Option<SocketAddr>,public_tls:bool,public_http:bool,acme:bool,pending:bool,probe_deploy:bool)->io::Result<Self>{
        let listener=Self{sock:AsyncFd::new(sock)?,local,secondary,public_tls:public_tls||public_http};
        if std::env::var("PHRUNNER_HANDOFF_READY_ACK").as_deref()==Ok("1"){
            let ack:&[u8]=if probe_deploy{b"TENSEKAI-PROBE-HANDOFF/1 READY"}else if pending{b"SAKER-HANDOFF/5 INITIAL TLS PENDING"}else if acme{b"SAKER-HANDOFF/4 DUAL ACME READY"}else if secondary.is_some(){b"SAKER-HANDOFF/3 DUAL READY"}else if public_tls{b"SAKER-HANDOFF/2 PUBLIC TLS READY"}else if public_http{b"SAKER-HANDOFF/2 PUBLIC HTTP READY"}else{b"PHRUNNER-HANDOFF/1 READY"};
            let n=listener.sock.get_ref().send(ack)?;
            if n!=ack.len(){return Err(invalid("short worker readiness message"))}
        }
        Ok(listener)
    }
}
impl Listener for HandoffListener{
    type Io=TcpStream;type Addr=SocketAddr;
    async fn accept(&mut self)->(Self::Io,Self::Addr){
        loop{
            let mut ready=self.sock.readable().await.expect("handoff control socket");
            let fd=match ready.try_io(|inner|recv_fd(inner.get_ref())){
                Ok(Ok(fd))=>fd,Ok(Err(e)) if e.kind()==io::ErrorKind::InvalidData=>continue,
                Ok(Err(e))=>{eprintln!("handoff receive failed: {e}");std::process::abort()},Err(_)=>continue,
            };
            let mut kind=0i32;let mut len=std::mem::size_of::<i32>() as libc::socklen_t;
            if unsafe{libc::getsockopt(fd.as_raw_fd(),libc::SOL_SOCKET,libc::SO_TYPE,(&mut kind as *mut i32).cast(),&mut len)}!=0||kind!=libc::SOCK_STREAM{continue}
            let stream=std::net::TcpStream::from(fd);
            let Ok(local)=stream.local_addr()else{continue};
            let matches=|expected:SocketAddr|local==expected||(self.public_tls&&expected.ip().is_unspecified()&&
                local.port()==expected.port()&&local.is_ipv4()==expected.is_ipv4());
            if !matches(self.local)&&!self.secondary.is_some_and(matches){continue}
            let Ok(peer)=stream.peer_addr()else{continue};
            if (!self.public_tls&&!peer.ip().is_loopback())||stream.set_nonblocking(true).is_err()||stream.set_nodelay(true).is_err(){continue}
            if let Ok(stream)=TcpStream::from_std(stream){return (stream,peer)}
        }
    }
    fn local_addr(&self)->io::Result<Self::Addr>{Ok(self.local)}
}
pub fn routes(args:&[String])->io::Result<HashMap<String,Arc<UnixDatagram>>>{
    let mut sockets=HashMap::new();let mut out=HashMap::new();
    for item in args{
        let (host,fd)=item.split_once('=').ok_or_else(||invalid("expected host=fd"))?;
        if !valid_host(host){return Err(invalid("invalid route host"))}
        let raw=fd.parse::<RawFd>().map_err(|_|invalid("invalid route descriptor"))?;
        let socket=match sockets.get(&raw){Some(s)=>Arc::clone(s),None=>{let s=Arc::new(inherited(raw)?);sockets.insert(raw,s.clone());s}};
        if out.insert(host.to_ascii_lowercase(),socket).is_some(){return Err(invalid("duplicate route"))}
    }
    Ok(out)
}
#[cfg(test)]
mod tests{
    use super::*;
    #[test]fn strict_host(){
        assert_eq!(classify(b"GET / HTTP/1.1\r\nHost: A.test:123\r\n\r\n").unwrap(),Some("a.test".into()));
        assert!(classify(b"GET / HTTP/1.1\r\nHost: a\r\nHost: b\r\n\r\n").is_err());
        assert!(classify(b"GET http://a/ HTTP/1.1\r\nHost: a\r\n\r\n").is_err());
        assert_eq!(classify(b"GET / HTTP/1.1\r\nHost: a").unwrap(),None);
    }
    #[test]fn actual_descriptor_transfer(){
        let (a,b)=UnixDatagram::pair().unwrap();let (x,_y)=std::os::unix::net::UnixStream::pair().unwrap();
        send_fd(&a,x.as_raw_fd()).unwrap();let received=recv_fd(&b).unwrap();
        assert_ne!(x.as_raw_fd(),received.as_raw_fd());
        assert_ne!(unsafe{libc::fcntl(received.as_raw_fd(),libc::F_GETFD)}&libc::FD_CLOEXEC,0);
    }
}
