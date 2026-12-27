//! Quinn virtual UDP socket over a private master-owned Unix datagram pair.
use crate::{quic_datagram,quic_identity::{Identity,BOOT_LEN},quic_transport::{self,Limits}};
use quinn::{AsyncUdpSocket,UdpPoller,udp::{RecvMeta,Transmit}};
use std::{fmt,io::{self,IoSliceMut},net::SocketAddr,os::unix::net::UnixDatagram,pin::Pin,sync::Arc,task::{Context,Poll}};
use tokio::io::{Interest,unix::AsyncFd};
const MAX_PACKET:usize=4096;
fn bad(s:&'static str)->io::Error{io::Error::new(io::ErrorKind::InvalidData,s)}
pub fn bootstrap(socket:UnixDatagram)->io::Result<(UnixDatagram,Identity)>{
    let mut boot=[0u8;BOOT_LEN+1];let n=socket.recv(&mut boot)?;
    let id=Identity::from_boot(&boot[..n]).ok_or_else(||bad("invalid QUIC relay bootstrap"))?;
    boot.fill(0);Ok((socket,id))
}
pub fn endpoint(socket:UnixDatagram,identity:Identity,local:SocketAddr,tls:&rustls::ServerConfig,limits:&Limits)->io::Result<quinn::Endpoint>{
    if local.ip().is_unspecified()||local.port()==0{return Err(bad("invalid managed UDP endpoint"))}
    let mut config=quic_transport::server_config(tls,limits)?;
    config.token_key(identity.token_key()).retry_token_lifetime(std::time::Duration::from_secs(10));
    let mut validation=quinn_proto::ValidationTokenConfig::default();validation.sent(0);
    config.validation_token_config(validation);
    // SAFETY: the owned UnixDatagram is moved into the registration and
    // neither replaced nor closed independently during its lifetime.
    let fd=unsafe{AsyncFd::register(socket)}.map_err(|e|e.into_parts().1)?;
    let io=Arc::new(Socket{fd,local});
    quinn::Endpoint::new_with_abstract_socket(identity.endpoint_config(),Some(config),io,Arc::new(quinn::TokioRuntime))
}
struct Socket{fd:AsyncFd<UnixDatagram>,local:SocketAddr}
impl fmt::Debug for Socket{fn fmt(&self,f:&mut fmt::Formatter<'_>)->fmt::Result{f.write_str("ManagedQuicSocket")}}
#[derive(Debug)]
struct Poller(Arc<Socket>);
impl UdpPoller for Poller{
    fn poll_writable(self:Pin<&mut Self>,cx:&mut Context<'_>)->Poll<io::Result<()>>{
        match self.0.fd.poll_write_ready(cx){Poll::Ready(Ok(_))=>Poll::Ready(Ok(())),Poll::Ready(Err(e))=>Poll::Ready(Err(e)),Poll::Pending=>Poll::Pending}
    }
}
impl AsyncUdpSocket for Socket{
    fn create_io_poller(self:Arc<Self>)->Pin<Box<dyn UdpPoller>>{Box::pin(Poller(self))}
    fn local_addr(&self)->io::Result<SocketAddr>{Ok(self.local)}
    fn try_send(&self,t:&Transmit<'_>)->io::Result<()>{
        if t.contents.len()>MAX_PACKET||t.segment_size.is_some_and(|n|n<t.contents.len())||t.src_ip.is_some_and(|ip|ip!=self.local.ip()){return Err(bad("unsupported managed QUIC transmit"))}
        let mut frame=Vec::with_capacity(t.contents.len()+24);
        quic_datagram::encode(t.destination,t.contents,&mut frame).ok_or_else(||bad("invalid QUIC destination"))?;
        self.fd.try_io(Interest::WRITABLE,|sock|{let n=sock.send(&frame)?;if n==frame.len(){Ok(())}else{Err(bad("partial QUIC IPC datagram"))}})
    }
    fn poll_recv(&self,cx:&mut Context<'_>,bufs:&mut [IoSliceMut<'_>],meta:&mut [RecvMeta])->Poll<io::Result<usize>>{
        if bufs.is_empty()||meta.is_empty(){return Poll::Ready(Err(bad("missing QUIC receive buffer")))}
        let mut packet=[0u8;MAX_PACKET+25];
        for _ in 0..8{
            let mut ready=match self.fd.poll_read_ready(cx){Poll::Ready(Ok(r))=>r,Poll::Ready(Err(e))=>return Poll::Ready(Err(e)),Poll::Pending=>return Poll::Pending};
            let n=match ready.try_io(|fd|fd.get_ref().recv(&mut packet)){Ok(Ok(n))=>n,Ok(Err(e))=>return Poll::Ready(Err(e)),Err(_)=>continue};
            let Some((peer,data))=quic_datagram::decode(&packet[..n])else{continue};
            if data.len()>MAX_PACKET||data.len()>bufs[0].len(){continue}
            bufs[0][..data.len()].copy_from_slice(data);
            meta[0].addr=peer;meta[0].len=data.len();meta[0].stride=data.len();meta[0].ecn=None;meta[0].dst_ip=Some(self.local.ip());
            return Poll::Ready(Ok(1))
        }
        cx.waker().wake_by_ref();Poll::Pending
    }
    fn max_transmit_segments(&self)->usize{1}
    fn max_receive_segments(&self)->usize{1}
    fn may_fragment(&self)->bool{true}
}
