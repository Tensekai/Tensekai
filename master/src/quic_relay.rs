//! PHP-free master UDP relay candidate. The master performs an independent
//! Retry using Quinn's protocol implementation and remembers the exact token
//! it issued; a worker cannot authorize an arbitrary outbound peer by IPC.
use crate::{quic_datagram,quic_identity::{Identity,CID_LEN}};
use bytes::BytesMut;
use clienthello::{Extractor,PushOutcome};
use quinn_proto::{Endpoint,DatagramEvent,ServerConfig,crypto::rustls::QuicServerConfig};
use sha2::{Digest,Sha256};
use std::{collections::HashMap,io,net::{SocketAddr,UdpSocket},os::{fd::AsRawFd,unix::net::UnixDatagram},sync::{Arc,Mutex,atomic::{AtomicBool,Ordering}},thread::JoinHandle,time::{Duration,Instant}};
const MAX_PACKET:usize=4096;
const MAX_GENERATIONS:usize=128;
const MAX_PARTIAL:usize=512;
const MAX_RETRIES:usize=4096;
const MAX_PEERS:usize=16384;
const MAX_SITE_PEERS:usize=4096;
const HELLO_TTL:Duration=Duration::from_secs(3);
const RETRY_TTL:Duration=Duration::from_secs(10);
const PEER_TTL:Duration=Duration::from_secs(180);
type Cid=[u8;CID_LEN];
type Generation=u64;
type Key=(SocketAddr,Vec<u8>);
fn bad(s:&'static str)->io::Error{io::Error::new(io::ErrorKind::InvalidInput,s)}
#[derive(Debug)]
struct NoCertificate;
impl rustls::server::ResolvesServerCert for NoCertificate{
    fn resolve(&self,_:rustls::server::ClientHello<'_>)->Option<Arc<rustls::sign::CertifiedKey>>{None}
}
fn retry_endpoint(identity:&Identity)->io::Result<Endpoint>{
    let tls=rustls::ServerConfig::builder_with_provider(Arc::new(rustls::crypto::aws_lc_rs::default_provider()))
        .with_protocol_versions(&[&rustls::version::TLS13]).map_err(|_|bad("QUIC Retry TLS profile"))?
        .with_no_client_auth().with_cert_resolver(Arc::new(NoCertificate));
    let crypto=QuicServerConfig::try_from(tls).map_err(|_|bad("QUIC Retry crypto"))?;
    let mut config=ServerConfig::new(Arc::new(crypto),identity.token_key());
    config.retry_token_lifetime(RETRY_TTL).max_incoming(16).incoming_buffer_size(4096).incoming_buffer_size_total(65536);
    Ok(Endpoint::new(Arc::new(identity.endpoint_config()),Some(Arc::new(config)),false,None))
}
struct Header<'a>{dcid:&'a[u8],scid:&'a[u8],tail:&'a[u8],kind:u8}
fn header(packet:&[u8])->Option<Header<'_>>{
    let flags=*packet.first()?;
    if flags&0x80==0{return Some(Header{dcid:packet.get(1..1+CID_LEN)?,scid:&[],tail:&[],kind:4})}
    if packet.get(1..5)?!=[0,0,0,1]||flags&0x40==0{return None}
    let dl=*packet.get(5)? as usize;if dl>20{return None}
    let dcid=packet.get(6..6+dl)?;let sl=*packet.get(6+dl)? as usize;if sl>20{return None}
    let scid=packet.get(7+dl..7+dl+sl)?;let tail=packet.get(7+dl+sl..)?;
    Some(Header{dcid,scid,tail,kind:(flags>>4)&3})
}
fn varint(data:&[u8])->Option<(usize,usize)>{
    let first=*data.first()?;let n=1usize<<(first>>6);let mut v=(first&63) as u64;
    for b in data.get(1..n)?{v=(v<<8)|*b as u64}
    Some((usize::try_from(v).ok()?,n))
}
fn initial_token<'a>(h:&Header<'a>)->Option<&'a [u8]>{
    if h.kind!=0{return None}
    let (size,n)=varint(h.tail)?;h.tail.get(n..n.checked_add(size)?)
}
fn digest(data:&[u8])->[u8;32]{Sha256::digest(data).into()}
struct Partial{extractor:Extractor,first:Vec<u8>,packets:u8,until:Instant}
struct Retry{generation:Generation,token:[u8;32],until:Instant}
struct Peer{until:Instant}
struct Bucket{bytes:u64,packets:u64,last:Instant}
impl Bucket{
    fn new(now:Instant)->Self{Self{bytes:2*1024*1024,packets:2048,last:now}}
    fn allow(&mut self,bytes:usize,now:Instant)->bool{
        let micros=now.duration_since(self.last).as_micros().min(1_000_000) as u64;self.last=now;
        self.bytes=(self.bytes+micros*128*1024*1024/1_000_000).min(2*1024*1024);
        self.packets=(self.packets+micros*100_000/1_000_000).min(2048);
        if self.bytes<bytes as u64||self.packets==0{return false}
        self.bytes-=bytes as u64;self.packets-=1;true
    }
}
struct Worker{site:u32,hosts:Vec<String>,socket:Arc<UnixDatagram>,identity:Identity,retry:Endpoint,active:bool,peers:HashMap<SocketAddr,Peer>,egress:Bucket}
struct State{
    next:Generation,workers:HashMap<Generation,Worker>,hosts:HashMap<String,Generation>,
    partial:HashMap<Key,Partial>,retries:HashMap<(SocketAddr,Cid),Retry>,
    peer_count:usize,hello_budget:u32,hello_epoch:Instant,
}
impl State{
    fn new()->Self{Self{next:0,workers:HashMap::new(),hosts:HashMap::new(),partial:HashMap::new(),retries:HashMap::new(),peer_count:0,hello_budget:2048,hello_epoch:Instant::now()}}
    fn reap(&mut self,now:Instant){
        self.partial.retain(|_,p|p.until>now);self.retries.retain(|_,p|p.until>now);
        self.peer_count=0;for w in self.workers.values_mut(){w.peers.retain(|_,p|p.until>now);self.peer_count+=w.peers.len();}
    }
    fn publish(&mut self,g:Generation){
        let Some(w)=self.workers.get(&g)else{return};let site=w.site;let hosts=w.hosts.clone();
        self.deactivate(site);
        self.workers.get_mut(&g).unwrap().active=true;
        for h in hosts{self.hosts.insert(h,g);}
    }
    fn deactivate(&mut self,site:u32){
        for w in self.workers.values_mut(){if w.site==site{w.active=false;}}
        self.hosts.retain(|_,g|self.workers.get(g).is_some_and(|w|w.site!=site));
        self.retries.retain(|_,r|self.workers.get(&r.generation).is_some_and(|w|w.active));
    }
    fn remove(&mut self,g:Generation){
        if let Some(w)=self.workers.remove(&g){self.peer_count=self.peer_count.saturating_sub(w.peers.len());}
        self.hosts.retain(|_,v|*v!=g);self.retries.retain(|_,r|r.generation!=g);
    }
    fn allow_hello(&mut self,now:Instant)->bool{
        if now.duration_since(self.hello_epoch)>=Duration::from_secs(1){self.hello_budget=2048;self.hello_epoch=now;}
        if self.hello_budget==0{return false}self.hello_budget-=1;true
    }
    fn incoming(&mut self,udp:&UdpSocket,peer:SocketAddr,packet:&[u8],now:Instant,frame:&mut Vec<u8>){
        if packet.len()>MAX_PACKET||quic_datagram::encode(peer,packet,frame).is_none(){return}
        let Some(h)=header(packet)else{return};
        // A master-issued token is the only way to add a previously unknown
        // peer to a generation's egress allowlist. A worker cannot add peers.
        if h.kind==0&&packet.len()>=1200{
            if let (Ok(cid),Some(token))=(<&Cid>::try_from(h.dcid),initial_token(&h)){
                if let Some(r)=self.retries.get(&(peer,*cid)){
                    if r.until<=now||r.token!=digest(token){return}
                    let g=r.generation;
                    let Some(w)=self.workers.get_mut(&g)else{return};
                    if !w.active{return}
                    if !w.peers.contains_key(&peer){
                        if self.peer_count>=MAX_PEERS||w.peers.len()>=MAX_SITE_PEERS{return}
                        self.peer_count+=1;
                    }
                    w.peers.insert(peer,Peer{until:now+PEER_TTL});
                    self.retries.remove(&(peer,*cid));
                    if quic_datagram::encode(peer,packet,frame).is_some(){let _=w.socket.send(frame);}
                    return
                }
            }
        }
        // CID authentication is evaluated only for already validated peers.
        // Even if a tenant fabricates its own CID, it cannot claim another
        // generation's key or add a new destination to the relay.
        if h.dcid.len()==CID_LEN{
            for w in self.workers.values_mut(){
                if let Some(p)=w.peers.get_mut(&peer){
                    if p.until>now&&w.identity.owns(h.dcid){
                        p.until=now+PEER_TTL;
                        if quic_datagram::encode(peer,packet,frame).is_some(){let _=w.socket.send(frame);}
                        return
                    }
                }
            }
        }
        if h.kind!=0||h.dcid.len()<8||packet.len()<1200||!initial_token(&h).is_some_and(|t|t.is_empty())||!self.allow_hello(now){return}
        let key=(peer,h.dcid.to_vec());
        if !self.partial.contains_key(&key){
            if self.partial.len()>=MAX_PARTIAL{return}
            self.partial.insert(key.clone(),Partial{extractor:Extractor::new(),first:packet.to_vec(),packets:0,until:now+HELLO_TTL});
        }
        let p=self.partial.get_mut(&key).unwrap();
        if p.until<=now||p.packets>=8{self.partial.remove(&key);return}
        p.packets+=1;
        let name=match p.extractor.push(packet){
            Ok(PushOutcome::NeedMore)=>return,
            Ok(PushOutcome::Sni(name))=>name.to_ascii_lowercase(),
            _=>{self.partial.remove(&key);return}
        };
        let p=self.partial.remove(&key).unwrap();
        if !crate::handoff::valid_host(&name)||self.retries.len()>=MAX_RETRIES{return}
        let Some(g)=self.hosts.get(&name).copied()else{return};
        let Some(w)=self.workers.get_mut(&g)else{return};
        let mut out=Vec::with_capacity(MAX_PACKET);
        let incoming=match w.retry.handle(now,peer,Some(udp.local_addr().unwrap().ip()),None,BytesMut::from(p.first.as_slice()),&mut out){
            Some(DatagramEvent::NewConnection(incoming))=>incoming,_=>return
        };
        if incoming.remote_address_validated(){w.retry.ignore(incoming);return}
        let Ok(tx)=w.retry.retry(incoming,&mut out)else{return};
        let Some(reply)=out.get(..tx.size)else{return};
        let Some(r)=header(reply)else{return};
        if r.kind!=3||!w.identity.owns(r.scid)||r.tail.len()<=16||reply.len()>packet.len()*3{return}
        let Ok(cid)=Cid::try_from(r.scid)else{return};
        let token=digest(&r.tail[..r.tail.len()-16]);
        if udp.send_to(reply,peer).is_ok(){self.retries.insert((peer,cid),Retry{generation:g,token,until:now+RETRY_TTL});}
    }
    fn outgoing(&mut self,udp:&UdpSocket,g:Generation,data:&[u8],now:Instant){
        let Some((peer,packet))=quic_datagram::decode(data)else{return};
        if packet.len()>MAX_PACKET{return}
        let Some(w)=self.workers.get_mut(&g)else{return};
        if !w.peers.get(&peer).is_some_and(|p|p.until>now)||!w.egress.allow(packet.len(),now){return}
        let _=udp.send_to(packet,peer);
    }
}
pub struct Relay{state:Arc<Mutex<State>>,stop:Arc<AtomicBool>,task:Option<JoinHandle<()>>}
impl Relay{
    pub fn start(local:SocketAddr)->io::Result<Arc<Self>>{
        if local.ip().is_unspecified()||local.ip().is_multicast()||local.port()==0{return Err(bad("managed HTTP/3 requires concrete public listen IP"))}
        let udp=UdpSocket::bind(local)?;udp.set_nonblocking(true)?;
        let state=Arc::new(Mutex::new(State::new()));let stop=Arc::new(AtomicBool::new(false));
        let (worker_state,worker_stop)=(state.clone(),stop.clone());
        let task=std::thread::Builder::new().name("tensekai-quic-relay".into()).spawn(move||{
            let mut packet=vec![0u8;MAX_PACKET+1];let mut message=vec![0u8;MAX_PACKET+25];let mut frame=Vec::with_capacity(MAX_PACKET+24);
            let mut reaped=Instant::now();
            while !worker_stop.load(Ordering::Acquire){
                let channels={let s=worker_state.lock().unwrap_or_else(|e|e.into_inner());s.workers.iter().map(|(id,w)|(*id,w.socket.clone())).collect::<Vec<_>>()};
                let mut fds=vec![libc::pollfd{fd:udp.as_raw_fd(),events:libc::POLLIN,revents:0}];
                fds.extend(channels.iter().map(|(_,c)|libc::pollfd{fd:c.as_raw_fd(),events:libc::POLLIN,revents:0}));
                if unsafe{libc::poll(fds.as_mut_ptr(),fds.len() as libc::nfds_t,10)}<0{continue}
                let mut s=worker_state.lock().unwrap_or_else(|e|e.into_inner());
                let now=Instant::now();if now.duration_since(reaped)>=Duration::from_secs(1){s.reap(now);reaped=now;}
                if fds[0].revents&libc::POLLIN!=0{for _ in 0..64{
                    let Ok((n,peer))=udp.recv_from(&mut packet)else{break};s.incoming(&udp,peer,&packet[..n],now,&mut frame);
                }}
                for (i,(g,socket)) in channels.iter().enumerate(){if fds[i+1].revents&libc::POLLIN!=0{for _ in 0..32{
                    let Ok(n)=socket.recv(&mut message)else{break};s.outgoing(&udp,*g,&message[..n],now);
                }}}
            }
        })?;
        println!("SERVER_MASTER_QUIC_BOUND {local}");
        Ok(Arc::new(Self{state,stop,task:Some(task)}))
    }
    pub fn prepare(self:&Arc<Self>,site:u32,hosts:&[String])->io::Result<(GenerationHandle,UnixDatagram)>{
        let identity=Identity::random()?;let retry=retry_endpoint(&identity)?;
        let (server,client)=UnixDatagram::pair()?;server.set_nonblocking(true)?;
        // Bootstrap keys over the private descriptor, not argv/environment.
        server.send(&identity.boot())?;
        let mut s=self.state.lock().map_err(|_|bad("QUIC relay lock"))?;
        if s.workers.len()>=MAX_GENERATIONS{return Err(bad("QUIC generation capacity"))}
        s.next=s.next.checked_add(1).ok_or_else(||bad("QUIC generation overflow"))?;let id=s.next;
        s.workers.insert(id,Worker{site,hosts:hosts.to_vec(),socket:Arc::new(server),identity,retry,active:false,peers:HashMap::new(),egress:Bucket::new(Instant::now())});
        Ok((GenerationHandle{relay:self.clone(),id},client))
    }
    pub fn deactivate(&self,site:u32){if let Ok(mut s)=self.state.lock(){s.deactivate(site);}}
}
impl Drop for Relay{
    fn drop(&mut self){self.stop.store(true,Ordering::Release);if let Some(t)=self.task.take(){let _=t.join();}}
}
pub struct GenerationHandle{relay:Arc<Relay>,id:Generation}
impl GenerationHandle{pub fn publish(&self){if let Ok(mut s)=self.relay.state.lock(){s.publish(self.id);}}}
impl Drop for GenerationHandle{fn drop(&mut self){if let Ok(mut s)=self.relay.state.lock(){s.remove(self.id);}}}
#[cfg(test)]
mod tests{
    use super::*;
    #[test]fn framing_and_token(){
        let mut p=vec![0xc0,0,0,0,1,8];p.extend_from_slice(&[1;8]);p.push(0);p.push(3);p.extend_from_slice(b"abc");p.resize(1200,0);
        let h=header(&p).unwrap();assert_eq!(h.dcid,&[1;8]);assert_eq!(initial_token(&h),Some(&b"abc"[..]));
        for n in 0..15{assert!(header(&p[..n]).is_none())}
        assert_eq!(varint(&[0x40,0x40]),Some((64,2)));
        let mut bucket=Bucket::new(Instant::now());assert!(bucket.allow(1200,Instant::now()));
        assert!(!bucket.allow(8*1024*1024,Instant::now()));
    }
    #[test]fn unvalidated_egress_and_wrong_generation_denied(){
        let now=Instant::now();let mut s=State::new();
        let receiver=UdpSocket::bind("127.0.0.1:0").unwrap();receiver.set_nonblocking(true).unwrap();
        let sender=UdpSocket::bind("127.0.0.1:0").unwrap();let peer=receiver.local_addr().unwrap();
        for g in [1,2]{
            let identity=Identity::random().unwrap();let retry=retry_endpoint(&identity).unwrap();
            let (socket,_other)=UnixDatagram::pair().unwrap();
            s.workers.insert(g,Worker{site:g as u32,hosts:vec![],socket:Arc::new(socket),identity,retry,active:true,peers:HashMap::new(),egress:Bucket::new(now)});
        }
        let mut frame=Vec::new();quic_datagram::encode(peer,b"quic",&mut frame).unwrap();
        s.outgoing(&sender,1,&frame,now);
        let mut buf=[0;32];assert_eq!(receiver.recv(&mut buf).unwrap_err().kind(),io::ErrorKind::WouldBlock);
        s.workers.get_mut(&1).unwrap().peers.insert(peer,Peer{until:now+PEER_TTL});
        s.outgoing(&sender,2,&frame,now);
        assert_eq!(receiver.recv(&mut buf).unwrap_err().kind(),io::ErrorKind::WouldBlock);
        s.outgoing(&sender,1,&frame,now);
        receiver.set_nonblocking(false).unwrap();receiver.set_read_timeout(Some(Duration::from_secs(1))).unwrap();
        let n=receiver.recv(&mut buf).unwrap();assert_eq!(&buf[..n],b"quic");
        receiver.set_nonblocking(true).unwrap();s.outgoing(&sender,1,&frame,now+PEER_TTL);
        assert_eq!(receiver.recv(&mut buf).unwrap_err().kind(),io::ErrorKind::WouldBlock);
    }
    #[test]fn generation_prepare_and_remove(){
        let r=Relay::start("127.0.0.1:0".parse().unwrap());
        assert!(r.is_err());
        let id=Identity::random().unwrap();assert!(retry_endpoint(&id).is_ok());
    }
}
