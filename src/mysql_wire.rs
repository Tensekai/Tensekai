//! Experimental MySQL 8.4 wire-level session pool. No SQL rewriting.
//! Deliberately restricted to trusted local test deployments. Not a general
//! MySQL server or production security boundary. Unsupported protocol closes
//! the session and destroys its backend socket rather than guessing framing.
use sha2::{Digest,Sha256};
use subtle::ConstantTimeEq;
use zeroize::Zeroize;
use rsa::{PublicKey,pkcs8::DecodePublicKey,pkcs1::DecodeRsaPublicKey,traits::PublicKeyParts};
use std::{io,net::SocketAddr,os::fd::AsRawFd,sync::{Arc,Mutex,RwLock,atomic::{AtomicBool,AtomicU32,AtomicU64,Ordering}},time::{Duration,Instant}};
use tokio::{io::{AsyncRead,AsyncWrite,AsyncReadExt,AsyncWriteExt,BufReader,ReadBuf},net::{TcpListener,TcpStream},sync::{Semaphore,OwnedSemaphorePermit},task::JoinSet,time::timeout};

#[path="mysql_direct.rs"]
mod direct;
#[path="mysql_framing.rs"]
mod framing;
use framing::{Phase,command_phase,next_phase};
type Result<T>=io::Result<T>;
const MAX_PACKET:usize=8*1024*1024;
const MAX_COLUMNS:u64=4096;
const LONG_PASSWORD:u32=1;
const LONG_FLAG:u32=4;
const WITH_DB:u32=8;
const PROTOCOL_41:u32=0x200;
const TRANSACTIONS:u32=0x2000;
const SECURE:u32=0x8000;
const MULTI_RESULTS:u32=0x20000;
const PLUGIN_AUTH:u32=0x80000;
const AUTH_LENENC:u32=0x200000;
const BASE:u32=LONG_PASSWORD|LONG_FLAG|WITH_DB|PROTOCOL_41|TRANSACTIONS|SECURE|MULTI_RESULTS|PLUGIN_AUTH;
const FRONT:u32=BASE|AUTH_LENENC;
// PHP mysqlnd's default capabilities omit CLIENT_PS_MULTI_RESULTS.
// Do not advertise or require that optional capability. Both legs use
// legacy EOF framing and support ordinary text multi-results.
const REQUIRED:u32=PROTOCOL_41|SECURE|PLUGIN_AUTH|MULTI_RESULTS;
const PLUGIN:&[u8]=b"caching_sha2_password";
const MORE:u16=8;
fn invalid()->io::Error{io::Error::new(io::ErrorKind::InvalidData,"unsupported or invalid MySQL protocol")}
fn config_error()->io::Error{io::Error::new(io::ErrorKind::InvalidInput,"invalid experimental MySQL proxy configuration")}
fn timed_out()->io::Error{io::Error::new(io::ErrorKind::TimedOut,"MySQL proxy operation timed out")}
fn auth_error()->io::Error{io::Error::new(io::ErrorKind::PermissionDenied,"MySQL proxy authentication failed")}
fn take<'a>(b:&mut &'a[u8],n:usize)->Result<&'a[u8]>{if b.len()<n{return Err(invalid())}let(v,rest)=b.split_at(n);*b=rest;Ok(v)}
fn nul<'a>(b:&mut &'a[u8])->Result<&'a[u8]>{let n=b.iter().position(|x|*x==0).ok_or_else(invalid)?;let v=take(b,n+1)?;Ok(&v[..n])}
fn u16le(b:&[u8])->Result<u16>{Ok(u16::from_le_bytes(b.get(..2).ok_or_else(invalid)?.try_into().unwrap()))}
fn u32le(b:&[u8])->Result<u32>{Ok(u32::from_le_bytes(b.get(..4).ok_or_else(invalid)?.try_into().unwrap()))}
fn lenenc(b:&mut &[u8])->Result<u64>{
    let n=take(b,1)?[0];let size=match n{0..=250=>return Ok(n as u64),252=>2,253=>3,254=>8,_=>return Err(invalid())};
    let mut v=[0u8;8];v[..size].copy_from_slice(take(b,size)?);Ok(u64::from_le_bytes(v))
}
fn scramble(password:&[u8],nonce:&[u8])->[u8;32]{
    let a=Sha256::digest(password);let b=Sha256::digest(a);
    let mut h=Sha256::new();h.update(b);h.update(nonce);let c=h.finalize();
    let mut out=[0u8;32];for i in 0..32{out[i]=a[i]^c[i]}out
}
fn challenge()->Result<[u8;20]>{
    let mut n=[0;20];getrandom::getrandom(&mut n).map_err(|_|io::Error::other("random generator unavailable"))?;
    for x in &mut n{while *x==0{getrandom::getrandom(std::slice::from_mut(x)).map_err(|_|io::Error::other("random generator unavailable"))?;}}
    Ok(n)
}
// Retain read-ahead bytes on the physical lease, including through reset.
#[derive(Clone,Copy)]
#[repr(C)]
pub struct BackendMeta {
    thread_id:u32,
    status:u16,
    version:[u8;128],
}
struct Backend{io:BufReader<TcpStream>,meta:BackendMeta,last_probe:Option<Instant>,birth:Instant,physical_budget:Option<OwnedSemaphorePermit>}
impl Backend {
    // A reset idle MySQL session has no legitimate unsolicited bytes.
    // Never consume pending data or send a network probe on PHP checkout.
    // EOF/error/readable data all require discarding the physical session.
    fn idle_healthy(&self)->bool{
        if !self.io.buffer().is_empty(){return false}
        let mut fd=libc::pollfd{fd:self.io.get_ref().as_raw_fd(),events:libc::POLLIN,revents:0};
        unsafe{libc::poll(&mut fd,1,0)==0}
    }
}
impl AsyncRead for Backend{
    fn poll_read(mut self:std::pin::Pin<&mut Self>,cx:&mut std::task::Context<'_>,buf:&mut ReadBuf<'_>)->std::task::Poll<Result<()>>{
        std::pin::Pin::new(&mut self.io).poll_read(cx,buf)
    }
}
impl AsyncWrite for Backend{
    fn poll_write(mut self:std::pin::Pin<&mut Self>,cx:&mut std::task::Context<'_>,buf:&[u8])->std::task::Poll<Result<usize>>{
        std::pin::Pin::new(&mut self.io).poll_write(cx,buf)
    }
    fn poll_flush(mut self:std::pin::Pin<&mut Self>,cx:&mut std::task::Context<'_>)->std::task::Poll<Result<()>>{
        std::pin::Pin::new(&mut self.io).poll_flush(cx)
    }
    fn poll_shutdown(mut self:std::pin::Pin<&mut Self>,cx:&mut std::task::Context<'_>)->std::task::Poll<Result<()>>{
        std::pin::Pin::new(&mut self.io).poll_shutdown(cx)
    }
}
struct Packet(Vec<u8>);
impl Packet{fn body(&self)->&[u8]{&self.0[4..]}}
async fn read_into(s:&mut (impl AsyncRead+Unpin),seq:&mut u8,p:&mut Packet)->Result<()>{
    let mut h=[0u8;4];s.read_exact(&mut h).await?;
    let n=h[0]as usize|((h[1]as usize)<<8)|((h[2]as usize)<<16);
    if n==0||n>MAX_PACKET||h[3]!=*seq{return Err(invalid())}
    *seq=seq.wrapping_add(1);
    p.0.resize(4+n,0);p.0[..4].copy_from_slice(&h);s.read_exact(&mut p.0[4..]).await?;Ok(())
}
async fn read(s:&mut (impl AsyncRead+Unpin),seq:&mut u8)->Result<Packet>{
    let mut p=Packet(Vec::new());read_into(s,seq,&mut p).await?;Ok(p)
}
async fn send(s:&mut (impl AsyncWrite+Unpin),seq:&mut u8,b:&[u8])->Result<()>{
    let n=b.len();if n==0||n>MAX_PACKET{return Err(invalid())}
    let mut p=Vec::with_capacity(n+4);p.extend([n as u8,(n>>8)as u8,(n>>16)as u8,*seq]);p.extend_from_slice(b);
    *seq=seq.wrapping_add(1);s.write_all(&p).await
}
fn ok_status(p:&[u8])->Result<u16>{if p.first()!=Some(&0){return Err(invalid())}let mut b=&p[1..];lenenc(&mut b)?;lenenc(&mut b)?;let status=u16le(take(&mut b,2)?)?;take(&mut b,2)?;Ok(status)}
fn eof_status(p:&[u8])->Result<u16>{if p.len()!=5||p[0]!=0xfe{return Err(invalid())}u16le(&p[3..])}
fn error_packet()->&'static[u8]{b"\xff\x15\x04#28000Access denied"}
fn generic_ok()->&'static[u8]{b"\x00\x00\x00\x02\x00\x00\x00"}
fn greeting(id:u32,nonce:&[u8;20])->Vec<u8>{
    let mut b=vec![10];b.extend_from_slice(b"8.4.0-Tensekai-experimental\0");b.extend(id.to_le_bytes());b.extend(&nonce[..8]);b.push(0);
    b.extend((FRONT as u16).to_le_bytes());b.push(45);b.extend(2u16.to_le_bytes());b.extend(((FRONT>>16)as u16).to_le_bytes());
    b.push(21);b.extend([0;10]);b.extend(&nonce[8..]);b.push(0);b.extend(PLUGIN);b.push(0);b
}
struct Settings{listen:SocketAddr,upstream:SocketAddr,user:Vec<u8>,db:Vec<u8>,password:Vec<u8>,upstream_password:Vec<u8>,max:usize,rsa_key:Option<PublicKey>}
impl Drop for Settings{fn drop(&mut self){self.password.zeroize();self.upstream_password.zeroize();}}
impl Settings{
    fn from_env(native:bool)->Result<Self>{
        if !native && std::env::var("TENSEKAI_EXPERIMENTAL_MYSQL_PROXY").as_deref()!=Ok("1"){return Err(config_error())}
        fn var(k:&str)->Result<String>{std::env::var(k).map_err(|_|config_error())}
        let listen:SocketAddr=var(if native {"TENSEKAI_PROXY_UPSTREAM"} else {"TENSEKAI_PROXY_LISTEN"})?.parse().map_err(|_|config_error())?;
        let upstream:SocketAddr=var("TENSEKAI_PROXY_UPSTREAM")?.parse().map_err(|_|config_error())?;
        let user=var("TENSEKAI_PROXY_USER")?.into_bytes();let db=var("TENSEKAI_PROXY_DB")?.into_bytes();
        let password=var("TENSEKAI_PROXY_PASSWORD")?.into_bytes();let upstream_password=var("TENSEKAI_PROXY_UPSTREAM_PASSWORD")?.into_bytes();
        let max:usize=var("TENSEKAI_PROXY_MAX")?.parse().map_err(|_|config_error())?;
        if !listen.ip().is_loopback()||!upstream.ip().is_loopback()||listen.port()==0||upstream.port()==0||(!native&&listen==upstream)||
            !(1..=64).contains(&max)||user.is_empty()||user.len()>64||db.is_empty()||db.len()>64||
            user.contains(&0)||db.contains(&0)||password.is_empty()||password.len()>1024||upstream_password.is_empty()||upstream_password.len()>1024{return Err(config_error())}
        Ok(Self{listen,upstream,user,db,password,upstream_password,max,rsa_key:None})
    }
}
fn verify_front(p:&[u8],s:&Settings,nonce:&[u8;20])->Result<()>{
    let mut b=p;let flags=u32le(take(&mut b,4)?)?;
    if flags&REQUIRED!=REQUIRED{return Err(invalid())}
    // Only the explicitly supported utf8mb4 collation is negotiated.
    take(&mut b,4)?;if take(&mut b,1)?[0]!=45{return Err(invalid())}take(&mut b,23)?;
    let user=nul(&mut b)?;
    let n=if flags&AUTH_LENENC!=0{lenenc(&mut b)?}else{take(&mut b,1)?[0]as u64};
    if n!=32{return Err(auth_error())}
    let proof=take(&mut b,32)?;
    let db=if flags&WITH_DB!=0{nul(&mut b)?}else{&[][..]};
    let plugin=nul(&mut b)?;
    // mysqlnd may include connection attributes even if not advertised;
    // ignore neither capabilities affecting framing nor trailing payloads.
    if !b.is_empty(){return Err(invalid())}
    if user!=s.user.as_slice()||db!=s.db.as_slice()||plugin!=PLUGIN||!bool::from(proof.ct_eq(&scramble(&s.password,nonce))){return Err(auth_error())}
    Ok(())
}
async fn backend_connect(s:&Settings)->Result<Backend>{
    let tcp=TcpStream::connect(s.upstream).await?;tcp.set_nodelay(true)?;
    let mut back=BufReader::with_capacity(16*1024,tcp);
    let mut seq=0;let p=read(&mut back,&mut seq).await?;let mut b=p.body();
    if take(&mut b,1)?[0]!=10{return Err(invalid())}
    let version=nul(&mut b)?;
    if version.is_empty()||version.len()>=128||!version.iter().all(|x|x.is_ascii_graphic()){return Err(invalid())}
    let mut meta=BackendMeta{thread_id:u32le(take(&mut b,4)?)?,status:0,version:[0;128]};
    meta.version[..version.len()].copy_from_slice(version);
    let first=take(&mut b,8)?;take(&mut b,1)?;
    let low=u16le(take(&mut b,2)?)? as u32;take(&mut b,3)?;let high=u16le(take(&mut b,2)?)? as u32;
    let flags=low|(high<<16);if flags&BASE!=BASE{return Err(invalid())}
    if take(&mut b,1)?[0]!=21{return Err(invalid())}take(&mut b,10)?;
    let tail=take(&mut b,13)?;if tail[12]!=0{return Err(invalid())}
    let plugin=if b.last()==Some(&0){&b[..b.len()-1]}else{b};
    if plugin!=PLUGIN{return Err(invalid())}
    let mut nonce=[0;20];nonce[..8].copy_from_slice(first);nonce[8..].copy_from_slice(&tail[..12]);
    let mut reply=Vec::new();reply.extend(BASE.to_le_bytes());reply.extend((MAX_PACKET as u32).to_le_bytes());
    reply.push(45);reply.extend([0;23]);reply.extend(&s.user);reply.push(0);reply.push(32);reply.extend(scramble(&s.upstream_password,&nonce));reply.extend(&s.db);reply.push(0);reply.extend(PLUGIN);reply.push(0);
    send(&mut back,&mut seq,&reply).await?;
    let p=read(&mut back,&mut seq).await?;
    // Fast authentication or optional administrator-pinned RSA key for
    // caching_sha2_password full authentication. Never fetch an unverified
    // public key from the peer, send plaintext password, or replay SQL.
    match p.body(){
        [1,3]=>{},
        [1,4]=>{
            let key=s.rsa_key.as_ref().ok_or_else(auth_error)?;
            let mut masked=s.upstream_password.clone();masked.push(0);
            for (i,b) in masked.iter_mut().enumerate(){*b^=nonce[i%nonce.len()]}
            let encrypted=key.oaep_encrypt::<sha1_oaep::Sha1>(&masked);masked.fill(0);
            send(&mut back,&mut seq,&encrypted.map_err(|_|auth_error())?).await?;
        },
        _=>return Err(auth_error())
    }
    let p=read(&mut back,&mut seq).await?;meta.status=ok_status(p.body())?;
    Ok(Backend{io:back,meta,last_probe:None,birth:Instant::now(),physical_budget:None})
}
async fn backend_ok(s:&mut Backend,command:&[u8],scratch:&mut Packet)->Result<()>{
    let mut seq=0;
    // Small fixed maintenance commands: use the same scratch for send and reply.
    let n=command.len();if n==0||n>MAX_PACKET{return Err(invalid())}
    scratch.0.clear();scratch.0.extend([n as u8,(n>>8)as u8,(n>>16)as u8,seq]);
    scratch.0.extend_from_slice(command);s.write_all(&scratch.0).await?;seq=1;
    read_into(s,&mut seq,scratch).await?;
    let st=ok_status(scratch.body())?;if st&MORE!=0{return Err(invalid())}
    s.meta.status=st;Ok(())
}
const RESET_COMMAND:&[u8]=&[0x1f];
const CHARSET_COMMAND:&[u8]=b"\x03SET NAMES utf8mb4 COLLATE utf8mb4_general_ci";
fn schema_command(db:&[u8])->Vec<u8>{
    let mut command=Vec::with_capacity(db.len()+1);command.push(2);command.extend_from_slice(db);command
}
fn maintenance_frames(db:&[u8])->Vec<u8>{
    let schema=schema_command(db);
    let mut frames=Vec::with_capacity(RESET_COMMAND.len()+schema.len()+CHARSET_COMMAND.len()+12);
    for command in [RESET_COMMAND,schema.as_slice(),CHARSET_COMMAND]{
        let n=command.len();frames.extend([n as u8,(n>>8)as u8,(n>>16)as u8,0]);frames.extend_from_slice(command);
    }
    frames
}
// Experimental fixed command pipeline for MySQL 8.4 only. These are
// independent command-phase packets, each with sequence 0. Never batch
// application commands. Every reply must be a complete OK with sequence 1;
// any error, timeout or unexpected framing destroys the physical lease.
async fn restore_batch(io:&mut (impl AsyncRead+AsyncWrite+Unpin),frames:&[u8])->Result<u16>{
    io.write_all(frames).await?;
    let mut scratch=Packet(Vec::with_capacity(256));
    let mut status=0;
    for _ in 0..3{
        let mut seq=1;
        read_into(io,&mut seq,&mut scratch).await?;
        status=ok_status(scratch.body())?;
        if status&MORE!=0{return Err(invalid())}
    }
    if status&1!=0{return Err(invalid())}
    Ok(status)
}
async fn restore(s:&mut Backend,db:&[u8],profile:Option<&Profile>)->Result<()>{
    // Reset is acknowledged before reuse. Restore database and collation
    // explicitly: clients may have used USE, SET NAMES or SET session vars.
    let m=profile.map(|p|&p.phases[3]);let t=mark(m);
    let mut scratch=Packet(Vec::with_capacity(256));
    backend_ok(s,&[0x1f],&mut scratch).await?;finish(m,t);
    let m=profile.map(|p|&p.phases[4]);let t=mark(m);
    let init=schema_command(db);backend_ok(s,&init,&mut scratch).await?;finish(m,t);
    let m=profile.map(|p|&p.phases[5]);let t=mark(m);
    backend_ok(s,CHARSET_COMMAND,&mut scratch).await?;finish(m,t);Ok(())
}
// Sample only one in 256 frontend sessions; disabled in the throughput run.
// Counters contain no SQL, packet contents, credentials or user identifiers.
const PHASES:[&str;11]=["auth","checkout","session","reset","restore_db","restore_charset","auth_reply","reset_batch","checkout_ready","checkout_wait","checkout_connect"];
struct Meter{count:AtomicU64,ns:AtomicU64}
impl Meter{
    fn new()->Self{Self{count:0.into(),ns:0.into()}}
    fn add(&self,elapsed:Duration){self.count.fetch_add(1,Ordering::Relaxed);self.ns.fetch_add(elapsed.as_nanos().min(u64::MAX as u128) as u64,Ordering::Relaxed);}
    fn report(&self,name:&str){let n=self.count.load(Ordering::Relaxed);if n>0{println!("MYSQL_PROXY_PROFILE phase={} count={} total_ms={:.3} mean_us={:.3}",name,n,self.ns.load(Ordering::Relaxed) as f64/1e6,self.ns.load(Ordering::Relaxed) as f64/n as f64/1e3);}}
}
struct Profile{enabled:bool,phases:[Meter;11],commands:[Meter;32],ffi:[Meter;4],ffi_bytes:[AtomicU64;2]}
impl Profile{
    fn new()->Self{Self{enabled:std::env::var("TENSEKAI_PROXY_PROFILE").as_deref()==Ok("1")||std::env::var("TENSEKAI_ISEKAI_PHASE_PROFILE").as_deref()==Ok("1"),phases:std::array::from_fn(|_|Meter::new()),commands:std::array::from_fn(|_|Meter::new()),ffi:std::array::from_fn(|_|Meter::new()),ffi_bytes:std::array::from_fn(|_|0.into())}}
    fn report(&self){if self.enabled{for (i,n) in PHASES.iter().enumerate(){self.phases[i].report(n)}for (i,m) in self.commands.iter().enumerate(){m.report(&format!("cmd_{i:02x}"));}
        for (i,n) in ["ffi_read_ready","ffi_read_wait","ffi_write_ready","ffi_write_wait"].iter().enumerate(){self.ffi[i].report(n)}
        println!("MYSQL_NATIVE_PROFILE_BYTES read={} written={}",self.ffi_bytes[0].load(Ordering::Relaxed),self.ffi_bytes[1].load(Ordering::Relaxed));
    }} 
}
fn mark(p:Option<&Meter>)->Option<Instant>{p.map(|_|Instant::now())}
fn finish(p:Option<&Meter>,start:Option<Instant>){if let (Some(m),Some(t))=(p,start){m.add(t.elapsed())}}
struct Pool{profile:Profile,settings:Arc<Settings>,idle:Mutex<Vec<(Backend,Instant)>>,idle_timeout:Option<Duration>,keepalive:Option<crate::db_profiles::KeepAlive>,probe_ok:AtomicU64,probe_failed:AtomicU64,probe_reconnected:AtomicU64,expired:AtomicU64,idle_dead:AtomicU64,slots:Arc<Semaphore>,created:AtomicU64,reused:AtomicU64,reset:AtomicU64,discarded:AtomicU64,direct_auth:AtomicU64,batch_frames:Option<Vec<u8>>,batch_resets:AtomicU64,ready_leases:AtomicU64,slow_leases:AtomicU64,physical_leases:AtomicU64,poll_read:bool,sync_reset:bool,owner_reset:bool,owner_resets:AtomicU64,skip_unused_reset:bool,unused_returns:AtomicU64,async_reset:bool,async_reset_submitted:AtomicU64,async_reset_completed:AtomicU64,dynamic_budget:Option<Arc<Semaphore>>,dynamic_registry:Option<std::sync::Weak<DynamicRegistry>>,retired:AtomicBool}
impl Pool{
    fn new(settings:Arc<Settings>)->Self{Self::with_batch(settings,false)}
    fn with_batch(settings:Arc<Settings>,batch:bool)->Self{
        let batch_frames=batch.then(||maintenance_frames(&settings.db));
        Self{profile:Profile::new(),idle_timeout:None,keepalive:None,probe_ok:0.into(),probe_failed:0.into(),probe_reconnected:0.into(),expired:0.into(),idle_dead:0.into(),slots:Arc::new(Semaphore::new(settings.max)),settings,idle:Mutex::new(Vec::new()),created:0.into(),reused:0.into(),reset:0.into(),discarded:0.into(),direct_auth:0.into(),batch_frames,batch_resets:0.into(),ready_leases:0.into(),slow_leases:0.into(),physical_leases:0.into(),poll_read:false,sync_reset:false,owner_reset:false,owner_resets:0.into(),skip_unused_reset:false,unused_returns:0.into(),async_reset:false,async_reset_submitted:0.into(),async_reset_completed:0.into(),dynamic_budget:None,dynamic_registry:None,retired:AtomicBool::new(false)}
    }
    fn take_idle(&self)->Result<Option<Backend>>{
        if self.dynamic_budget.is_some()&&self.retired.load(Ordering::Acquire){return Err(config_error())}
        loop{
            // Pop under the lock, then inspect the exclusively owned socket
            // without blocking other owners or acknowledged reset publication.
            let (backend,expired)={
                let mut idle=self.idle.lock().map_err(|_|invalid())?;
                let Some((backend,since))=idle.pop()else{return Ok(None)};
                let expired=self.idle_timeout.is_some_and(|ttl|since.elapsed()>=ttl)
                    &&idle.len()>=self.keepalive.map_or(0,|p|p.warm);
                (backend,expired)
            };
            if expired||(self.dynamic_budget.is_some()&&backend.birth.elapsed()>=Duration::from_secs(300)){drop(backend);self.expired.fetch_add(1,Ordering::Relaxed);continue}
            if !backend.idle_healthy(){drop(backend);self.idle_dead.fetch_add(1,Ordering::Relaxed);continue}
            self.reused.fetch_add(1,Ordering::Relaxed);return Ok(Some(backend))
        }
    }
    fn expire_idle(&self){
        if let (Some(ttl),Ok(mut idle))=(self.idle_timeout,self.idle.lock()){
            let before=idle.len();let warm=self.keepalive.map_or(0,|p|p.warm);
            // Preserve newest warm entries; probes never refresh application age.
            idle.sort_by_key(|(_,since)|*since);
            let mut surplus=before.saturating_sub(warm);
            idle.retain(|(_,since)|{if surplus>0&&since.elapsed()>=ttl{surplus-=1;false}else{true}});
            self.expired.fetch_add((before-idle.len()) as u64,Ordering::Relaxed);
        }
    }
    async fn keepalive_tick(&self,policy:crate::db_profiles::KeepAlive){
        self.expire_idle();
        let tick=Instant::now();
        // Bound the whole sweep, not just individual commands. Never queue for a lease.
        let until=tokio::time::Instant::now()+policy.deadline;
        for _ in 0..self.settings.max{
            let Ok(slot)=self.slots.clone().try_acquire_owned() else{break};
            let candidate={
                let Ok(mut idle)=self.idle.lock() else{return};
                let index=idle.iter().position(|(back,since)|*since<=tick&&back.last_probe.is_none_or(|p|p<tick));
                index.map(|i|idle.remove(i))
            };
            let Some((mut back,since))=candidate else{drop(slot);break};
            let result=tokio::time::timeout_at(until,async{
                if !back.idle_healthy(){return Err(invalid())}
                let mut scratch=Packet(Vec::with_capacity(32));
                backend_ok(&mut back,&[0x0e],&mut scratch).await?;
                if back.meta.status&1!=0||!back.idle_healthy(){return Err(invalid())}
                Ok::<(),io::Error>(())
            }).await;
            if matches!(result,Ok(Ok(()))){
                back.last_probe=Some(Instant::now());
                if let Ok(mut idle)=self.idle.lock(){idle.push((back,since));self.probe_ok.fetch_add(1,Ordering::Relaxed);}
            }else{self.probe_failed.fetch_add(1,Ordering::Relaxed);drop(back);}
            drop(slot);
            if tokio::time::Instant::now()>=until{break}
        }
        // Lazy startup: only replenish after actual previous use. Reserve a
        // spare physical slot under the same lock as checkout; no SQL replay.
        // At most one replacement per interval, including on failed authentication.
        if policy.warm==0||self.created.load(Ordering::Relaxed)==0||tokio::time::Instant::now()>=until{return}
        let Ok(_slot)=self.slots.clone().try_acquire_owned() else{return};
        let need=self.idle.lock().map(|idle|idle.len()<policy.warm&&idle.len()<=self.slots.available_permits()).unwrap_or(false);
        if !need{return}
        let result=tokio::time::timeout_at(until,async{
            let mut back=self.connect_new().await?;
            restore(&mut back,&self.settings.db,None).await?;
            if back.meta.status&1!=0||!back.idle_healthy(){return Err(invalid())}
            back.last_probe=Some(Instant::now());
            Ok::<Backend,io::Error>(back)
        }).await;
        if let Ok(Ok(back))=result{
            // A newly authenticated replacement has no application use.
            // Its age begins at creation; subsequent probes never refresh it.
            if let Ok(mut idle)=self.idle.lock(){idle.push((back,Instant::now()));self.probe_reconnected.fetch_add(1,Ordering::Relaxed);}
        }
    }
    async fn keepalive_loop(self:Arc<Self>,policy:crate::db_profiles::KeepAlive){
        let mut interval=tokio::time::interval_at(tokio::time::Instant::now()+policy.interval,policy.interval);
        interval.set_missed_tick_behavior(tokio::time::MissedTickBehavior::Skip);
        loop{interval.tick().await;self.keepalive_tick(policy).await;}
    }
    // A ready slot AND already-clean backend are required for synchronous
    // acquisition. Keep the permit until the actor completes verified reset.
    fn try_ready(&self)->Result<Option<(OwnedSemaphorePermit,Backend)>>{
        let slot=match self.slots.clone().try_acquire_owned(){
            Ok(p)=>p,
            Err(tokio::sync::TryAcquireError::NoPermits)=>return Ok(None),
            Err(tokio::sync::TryAcquireError::Closed)=>return Err(invalid()),
        };
        Ok(self.take_idle()?.map(|back|(slot,back)))
    }
    async fn acquire_slow(&self,profile:Option<&Profile>)->Result<(OwnedSemaphorePermit,Backend)>{
        let m=profile.map(|p|&p.phases[9]);let t=mark(m);
        let slot=self.slots.clone().acquire_owned().await.map_err(|_|invalid())?;
        finish(m,t);
        if let Some(back)=self.take_idle()?{return Ok((slot,back))}
        let m=profile.map(|p|&p.phases[10]);let t=mark(m);
        let back=self.connect_new().await?;finish(m,t);
        Ok((slot,back))
    }
    async fn connect_new(&self)->Result<Backend>{
        if self.dynamic_budget.is_some()&&self.retired.load(Ordering::Acquire){return Err(config_error())}
        let physical_budget=if let Some(budget)=self.dynamic_budget.as_ref(){
            let deadline=tokio::time::Instant::now()+Duration::from_secs(5);
            loop{
                if self.retired.load(Ordering::Acquire){return Err(config_error())}
                if let Ok(permit)=budget.clone().try_acquire_owned(){break Some(permit)}
                // A peer may have returned a connection for our own identity
                // since acquire_slow checked. Never take an unreset session.
                if let Some(back)=self.take_idle()?{return Ok(back)}
                if let Some(registry)=self.dynamic_registry.as_ref().and_then(|v|v.upgrade()){
                    if let Some(permit)=registry.evict_other_idle(self)?{break Some(permit)}
                }
                if tokio::time::Instant::now()>=deadline{return Err(timed_out())}
                tokio::time::sleep(Duration::from_millis(1)).await;
            }
        }else{None};
        let mut s=backend_connect(&self.settings).await?;
        s.physical_budget=physical_budget;
        if self.dynamic_budget.is_some()&&self.retired.load(Ordering::Acquire){return Err(config_error())}
        if self.batch_frames.is_some()&&!s.meta.version.starts_with(b"8.4."){return Err(config_error())}
        self.created.fetch_add(1,Ordering::Relaxed);Ok(s)
    }
    fn retire(&self){
        self.retired.store(true,Ordering::Release);
        if let Ok(mut idle)=self.idle.lock(){idle.clear();}
    }
    async fn checkout(&self)->Result<Backend>{
        if let Some(s)=self.take_idle()?{return Ok(s)}
        self.connect_new().await
    }
    async fn recycle(&self,mut s:Backend,profile:Option<&Profile>){
        let result=timeout(Duration::from_secs(5),async{
            if let Some(frames)=&self.batch_frames{
                let m=profile.map(|p|&p.phases[7]);let t=mark(m);
                let status=restore_batch(&mut s,frames).await?;
                if !s.io.buffer().is_empty(){return Err(invalid())}
                s.meta.status=status;finish(m,t);
            }else{
                restore(&mut s,&self.settings.db,profile).await?;
            }
            if !s.io.buffer().is_empty(){return Err(invalid())}
            Ok::<(),io::Error>(())
        }).await;
        if matches!(result,Ok(Ok(()))){self.return_reset(s);return}
        self.discarded.fetch_add(1,Ordering::Relaxed);
    }
    // Publish exclusively after a complete acknowledged reset. Both reset
    // implementations share the same return, accounting and failure policy.
    fn return_unused(&self,mut s:Backend){
        if let Ok(mut idle)=self.idle.lock(){
            if self.dynamic_budget.is_some()&&self.retired.load(Ordering::Acquire){self.discarded.fetch_add(1,Ordering::Relaxed);return}
            s.last_probe=None;idle.push((s,Instant::now()));
            self.unused_returns.fetch_add(1,Ordering::Relaxed);return
        }
        self.discarded.fetch_add(1,Ordering::Relaxed);
    }
    fn return_reset(&self,mut s:Backend){
        if let Ok(mut idle)=self.idle.lock(){
            if self.dynamic_budget.is_some()&&self.retired.load(Ordering::Acquire){self.discarded.fetch_add(1,Ordering::Relaxed);return}
            s.last_probe=None;idle.push((s,Instant::now()));
            if self.batch_frames.is_some(){self.batch_resets.fetch_add(1,Ordering::Relaxed);}
            self.reset.fetch_add(1,Ordering::Relaxed);return
        }
        self.discarded.fetch_add(1,Ordering::Relaxed);
    }
}
async fn session(front:&mut (impl AsyncRead+AsyncWrite+Unpin),back:&mut Backend,profile:Option<&Profile>)->Result<()>{
    // Request-local scratch only: never carry packet contents across leases.
    let mut command=Packet(Vec::with_capacity(512));
    let mut reply=Packet(Vec::with_capacity(2048));
    loop{
        let mut seq=0;
        timeout(Duration::from_secs(60),read_into(front,&mut seq,&mut command)).await.map_err(|_|timed_out())??;
        let b=command.body();let cmd=b[0];
        let mut phase=command_phase(b)?;
        if phase==Phase::Quit{
            if !back.io.buffer().is_empty(){return Err(invalid())}
            return Ok(())
        }
        if !back.io.buffer().is_empty(){return Err(invalid())}
        let m=profile.and_then(|p|p.commands.get(cmd as usize));let t=mark(m);
        timeout(Duration::from_secs(30),async{
            back.write_all(&command.0).await?;
            while phase!=Phase::Idle{
                read_into(back,&mut seq,&mut reply).await?;
                phase=next_phase(phase,reply.body())?;
                front.write_all(&reply.0).await?;
            }
            Ok::<(),io::Error>(())
        }).await.map_err(|_|timed_out())??;
        finish(m,t);
        // Do not retain unusually large scratch buffers for an idle session.
        if command.0.capacity()>256*1024{command.0=Vec::with_capacity(512)}
        if reply.0.capacity()>256*1024{reply.0=Vec::with_capacity(2048)}
    }
}
async fn client(mut front:impl AsyncRead+AsyncWrite+Unpin,pool:Arc<Pool>,id:u32)->Result<()>{
    let profile=if pool.profile.enabled&&id%256==0{Some(&pool.profile)}else{None};
    let m=profile.map(|p|&p.phases[0]);let t=mark(m);
    let nonce=challenge()?;let mut seq=0;
    let auth=timeout(Duration::from_secs(5),async{
        send(&mut front,&mut seq,&greeting(id,&nonce)).await?;
        let p=read(&mut front,&mut seq).await?;verify_front(p.body(),&pool.settings,&nonce)
    }).await.map_err(|_|timed_out())?;
    if let Err(e)=auth{
        // Bounded, non-sensitive diagnostics. No credential, proof, user,
        // schema, nonce or client packet contents are ever logged.
        static REJECT_LOGS:AtomicU32=AtomicU32::new(0);
        if REJECT_LOGS.fetch_add(1,Ordering::Relaxed)<8 {
            eprintln!("MYSQL_PROXY_AUTH_REJECT kind={:?}",e.kind());
        }
        let _=send(&mut front,&mut seq,error_packet()).await;return Err(auth_error())
    }
    finish(m,t);
    let m=profile.map(|p|&p.phases[1]);let t=mark(m);
    let slot=timeout(Duration::from_secs(5),pool.slots.clone().acquire_owned()).await.map_err(|_|timed_out())?.map_err(|_|invalid())?;
    let mut back=timeout(Duration::from_secs(5),pool.checkout()).await.map_err(|_|timed_out())??;
    finish(m,t);
    // The lease stays exclusive until a confirmed reset or socket destruction.
    let result=async{
        let m=profile.map(|p|&p.phases[6]);let t=mark(m);
        send(&mut front,&mut seq,&[1,3]).await?;
        send(&mut front,&mut seq,generic_ok()).await?;
        finish(m,t);
        let m=profile.map(|p|&p.phases[2]);let t=mark(m);
        let result=session(&mut front,&mut back,profile).await;finish(m,t);result
    }.await;
    // Close the frontend before potentially blocking reset; no response is
    // expected for COM_QUIT. Keep the physical permit until reset completes.
    drop(front);
    if result.is_ok(){pool.recycle(back,profile).await}else{drop(back);pool.discarded.fetch_add(1,Ordering::Relaxed);}
    drop(slot);result
}
pub async fn run_from_env()->Result<()>{
    let settings=Arc::new(Settings::from_env(false)?);
    let pool=Arc::new(Pool::new(settings.clone()));
    // Probe every physical slot before accepting clients; fail closed if
    // backend protocol/authentication is incompatible.
    let mut initial=Vec::new();
    for _ in 0..settings.max{initial.push(timeout(Duration::from_secs(5),pool.checkout()).await.map_err(|_|timed_out())??)}
    for s in initial{pool.recycle(s,None).await}
    if pool.idle.lock().map_err(|_|invalid())?.len()!=settings.max{return Err(invalid())}
    let listener=TcpListener::bind(settings.listen).await?;
    println!("MYSQL_PROXY_READY {} pool={}",settings.listen,settings.max);
    let clients=Arc::new(Semaphore::new(128));let ids=AtomicU32::new(1);let mut tasks=JoinSet::new();
    let stop=tokio::signal::ctrl_c();tokio::pin!(stop);
    loop{
        tokio::select!{
            _=&mut stop=>break,
            Some(_)=tasks.join_next(),if !tasks.is_empty()=>{},
            accepted=listener.accept()=>{
                let (stream,_)=accepted?;
                if stream.set_nodelay(true).is_err(){continue}
                if let Ok(permit)=clients.clone().try_acquire_owned(){
                    let pool=pool.clone();let id=ids.fetch_add(1,Ordering::Relaxed);
                    tasks.spawn(async move{let _permit=permit;let _=client(stream,pool,id).await;});
                }
            }
        }
    }
    tasks.abort_all();while tasks.join_next().await.is_some(){}
    pool.profile.report();
    println!("MYSQL_PROXY_STATS created={} reused={} reset={} discarded={}",pool.created.load(Ordering::Relaxed),pool.reused.load(Ordering::Relaxed),pool.reset.load(Ordering::Relaxed),pool.discarded.load(Ordering::Relaxed));
    Ok(())
}

// In-process mysqlnd VIO experiment. PHP owns only a request-local stream
// handle. Rust owns every backend socket; no Zend pointer is sent to an actor.
// The existing restricted wire state machine remains the authority for
// authentication, result framing, COM_QUIT and confirmed reset.
// Classic-only experiment: a private logical host, no listener and no
// application-supplied upstream. A partition is visible only after real
// upstream authentication and the existing confirmed session reset.
const DYNAMIC_ALIAS:&[u8]=b"tcp://tensekai-db.invalid:3306";
const DYNAMIC_PROFILE:usize=usize::MAX;
struct DynamicState{
    generation:u64,
    entries:std::collections::HashMap<[u8;32],Arc<Pool>>,
}
// Cache one lookup hint per Classic worker, never a connection or credential.
// The registry remains authoritative (including generation and retirement).
#[derive(Clone,Copy)]
struct DynamicLookupHint{
    scope:crate::db_scope::Scope,key:[u8;32],
}
thread_local!{
    static DYNAMIC_LOOKUP_HINT:std::cell::Cell<Option<DynamicLookupHint>>=const{std::cell::Cell::new(None)};
}
struct DynamicRegistry{
    upstream:SocketAddr,rsa_key:PublicKey,secret:aws_lc_rs::hmac::Key,
    physical_budget:Arc<Semaphore>,max:usize,state:Mutex<DynamicState>,
    batch:bool,poll_read:bool,sync_reset:bool,async_reset:bool,
}
impl DynamicRegistry{
    fn new(upstream:SocketAddr,rsa_key:PublicKey,max:usize,batch:bool,poll_read:bool,sync_reset:bool)->Result<Self>{
        let async_reset=std::env::var("TENSEKAI_CI_DYNAMIC_DB_ISEKAI").as_deref()==Ok("1")&&std::env::var("GITHUB_ACTIONS").as_deref()==Ok("true");
        let mut seed=[0u8;32];
        getrandom::getrandom(&mut seed).map_err(|_|config_error())?;
        let secret=aws_lc_rs::hmac::Key::new(aws_lc_rs::hmac::HMAC_SHA256,&seed);
        seed.zeroize();
        Ok(Self{upstream,rsa_key,secret,physical_budget:Arc::new(Semaphore::new(max)),max,
            state:Mutex::new(DynamicState{generation:0,entries:std::collections::HashMap::new()}),
            batch,poll_read,sync_reset,async_reset})
    }
    // The key is a process-local lookup only; not proof of authentication.
    // Length framing ensures different credential tuples cannot alias.
    fn key(&self,scope:crate::db_scope::Scope,u:&[u8],p:&[u8],db:&[u8])->[u8;32]{
        let mut h=aws_lc_rs::hmac::Context::with_key(&self.secret);
        h.update(b"tensekai.mysql.classic.v1");
        h.update(&scope.app);
        h.update(&scope.generation.to_be_bytes());
        for v in [u,p,db]{h.update(&(v.len() as u64).to_be_bytes());h.update(v);}
        let t=h.sign();let mut key=[0u8;32];key.copy_from_slice(t.as_ref());key
    }
    fn align(state:&mut DynamicState,generation:u64){
        if state.generation!=generation{
            for pool in state.entries.values(){pool.retire();}
            state.entries.clear();state.generation=generation;
        }
    }
    fn sweep(&self){
        if let Ok(mut state)=self.state.lock(){
            Self::align(&mut state,crate::db_scope::observer_generation());
            state.entries.retain(|_,pool|{
                pool.expire_idle();
                Arc::strong_count(pool)>1||pool.idle.lock().map(|v|!v.is_empty()).unwrap_or(false)
            });
        }
    }
    // Slow path only. Close an already-reset idle connection from another
    // identity before reserving its capacity; never transfer its session.
    // Lock order is registry -> idle, identical to retirement/sweep.
    fn evict_other_idle(&self,requesting:&Pool)->Result<Option<OwnedSemaphorePermit>>{
        let state=self.state.lock().map_err(|_|invalid())?;
        if let Ok(permit)=self.physical_budget.clone().try_acquire_owned(){return Ok(Some(permit))}
        let mut candidate:Option<(&Arc<Pool>,Instant)>=None;
        for pool in state.entries.values(){
            if std::ptr::eq(pool.as_ref(),requesting){continue}
            let idle=pool.idle.lock().map_err(|_|invalid())?;
            if let Some(oldest)=idle.iter().map(|(_,at)|*at).min(){
                if candidate.as_ref().is_none_or(|(_,at)|oldest<*at){candidate=Some((pool,oldest));}
            }
        }
        if let Some((pool,_))=candidate{
            let mut idle=pool.idle.lock().map_err(|_|invalid())?;
            if let Some(index)=idle.iter().enumerate().min_by_key(|(_,(_,at))|*at).map(|(i,_)|i){
                let (back,_)=idle.swap_remove(index);
                drop(back);pool.expired.fetch_add(1,Ordering::Relaxed);
            }
        }
        Ok(self.physical_budget.clone().try_acquire_owned().ok())
    }
    fn remember(scope:crate::db_scope::Scope,key:[u8;32]){
        DYNAMIC_LOOKUP_HINT.with(|slot|slot.set(Some(DynamicLookupHint{scope,key})));
    }
    fn exact(pool:&Pool,u:&[u8],p:&[u8],db:&[u8])->bool{
        bool::from(pool.settings.user.as_slice().ct_eq(u)
            &pool.settings.password.as_slice().ct_eq(p)
            &pool.settings.db.as_slice().ct_eq(db))
    }
    fn resolve(self:&Arc<Self>,scope:crate::db_scope::Scope,u:&[u8],p:&[u8],db:&[u8],rt:&tokio::runtime::Handle)->Result<Arc<Pool>>{
        if !crate::db_scope::still_current(scope)||u.is_empty()||p.is_empty()||db.is_empty()
            ||u.contains(&0)||p.contains(&0)||db.contains(&0)||p.len()+1>self.rsa_key.size()-42{return Err(auth_error())}
        // The common case is the same entrypoint and credentials on this
        // worker. Avoid recomputing HMAC, but never bypass the authoritative
        // registry or the exact constant-time credential comparison.
        if let Some(hint)=DYNAMIC_LOOKUP_HINT.with(std::cell::Cell::get).filter(|h|h.scope==scope){
            let mut state=self.state.lock().map_err(|_|invalid())?;
            if !crate::db_scope::still_current(scope){return Err(auth_error())}
            Self::align(&mut state,scope.generation);
            if let Some(pool)=state.entries.get(&hint.key){
                if Self::exact(pool,u,p,db){return Ok(pool.clone())}
            }
        }
        let key=self.key(scope,u,p,db);
        {
            let mut state=self.state.lock().map_err(|_|invalid())?;
            if !crate::db_scope::still_current(scope){return Err(auth_error())}
            Self::align(&mut state,scope.generation);
            if let Some(pool)=state.entries.get(&key){
                if !Self::exact(pool,u,p,db){return Err(auth_error())}
                Self::remember(scope,key);return Ok(pool.clone())
            }
            if state.entries.len()>=512{return Err(timed_out())}
        }
        // Bound pending physical authentication by the instance budget; do
        // not cache failed credentials or hold the registry lock across I/O.
        let settings=Arc::new(Settings{listen:self.upstream,upstream:self.upstream,
            user:u.to_vec(),db:db.to_vec(),password:p.to_vec(),upstream_password:p.to_vec(),
            max:self.max,rsa_key:Some(self.rsa_key.clone())});
        let mut pool=Pool::with_batch(settings,self.batch);
        pool.idle_timeout=Some(Duration::from_secs(60));
        pool.poll_read=self.poll_read;pool.sync_reset=self.sync_reset;pool.async_reset=self.async_reset&&self.batch;
        pool.dynamic_budget=Some(self.physical_budget.clone());
        pool.dynamic_registry=Some(Arc::downgrade(self));
        let pool=Arc::new(pool);
        rt.block_on(async{
            let first=timeout(Duration::from_secs(5),pool.connect_new()).await.map_err(|_|timed_out())??;
            pool.recycle(first,None).await;
            if pool.idle.lock().map_err(|_|invalid())?.is_empty(){return Err(invalid())}
            Ok::<(),io::Error>(())
        })?;
        let mut state=self.state.lock().map_err(|_|invalid())?;
        if !crate::db_scope::still_current(scope){pool.retire();return Err(auth_error())}
        Self::align(&mut state,scope.generation);
        if let Some(winner)=state.entries.get(&key){
            pool.retire();
            if !Self::exact(winner,u,p,db){return Err(auth_error())}
            Self::remember(scope,key);return Ok(winner.clone())
        }
        if state.entries.len()>=512{pool.retire();return Err(timed_out())}
        // New settings were authenticated upstream using these exact fields.
        if !Self::exact(&pool,u,p,db){pool.retire();return Err(auth_error())}
        state.entries.insert(key,pool.clone());Self::remember(scope,key);Ok(pool)
    }
}

// No local TCP/Unix listener. Direct native authentication is the normal
// experimental native path; synthetic handshake is explicit legacy mode.
struct NativeService {
    admission_limit:u32,
    runtime:tokio::runtime::Runtime,
    pools:Vec<(Vec<u8>,Arc<Pool>)>,
    multi:bool,
    mysqli_scoped:bool,
    admission:Arc<Semaphore>,
    ids:AtomicU32,
    direct_handshake:bool,
    physical:bool,
    keepalive_tasks:Vec<tokio::task::JoinHandle<()>>,
    dynamic:Option<Arc<DynamicRegistry>>,
}
static NATIVE:RwLock<Option<NativeService>>=RwLock::new(None);
// A synchronous checkout must never wait for a sibling suspended PHP
// world on the same OS thread. Enabled only by the Fixed32 startup gate.
static FIXED32_FAIL_FAST:AtomicBool=AtomicBool::new(false);
static PRODUCT_SNAPSHOT_FIFO:std::sync::atomic::AtomicBool=std::sync::atomic::AtomicBool::new(false);
pub fn enable_product_snapshot_fifo(){PRODUCT_SNAPSHOT_FIFO.store(true,std::sync::atomic::Ordering::Release);enable_fixed32_fail_fast();}
pub fn enable_fixed32_fail_fast(){FIXED32_FAIL_FAST.store(true,Ordering::Release);}
enum NativeIo { Duplex(tokio::io::DuplexStream), Physical(direct::Lease) }
struct NativeStream {
    io:NativeIo,
    runtime:tokio::runtime::Handle,
    failed:bool,
    profile:Option<Arc<Pool>>,
}
pub fn start_native_from_env()->Result<()> {
    use crate::db_profiles as cfg;
    let multi=cfg::multi();
    let dynamic=match std::env::var("TENSEKAI_EXPERIMENTAL_DYNAMIC_MYSQL"){
        Ok(v) if v=="1"=>true,Err(std::env::VarError::NotPresent)=>false,_=>return Err(config_error()),
    };
    if dynamic&&(multi||std::env::var_os("TENSEKAI_NATIVE_MYSQL").is_some()){return Err(config_error())}
    let mysqli_scoped=match std::env::var("TENSEKAI_NATIVE_MYSQLI_SCOPED"){
        Ok(v) if v=="1"=>true,Ok(v) if v=="0"=>false,
        Err(std::env::VarError::NotPresent)=>false,_=>return Err(config_error()),
    };
    // Explicit single-profile scope only: null-schema mysqli must never
    // select an ambiguous database or implicitly enable a pool.
    if mysqli_scoped&&(multi||std::env::var("TENSEKAI_NATIVE_MYSQL").as_deref()!=Ok("1")){return Err(config_error())}
    if !dynamic&&!multi&&std::env::var("TENSEKAI_NATIVE_MYSQL").as_deref()!=Ok("1"){return Ok(())}
    let mut configs=Vec::new();
    if multi{
        cfg::validate()?;
        for i in 1..=cfg::count("MYSQL")?{
            let key=|field|cfg::key("MYSQL",i,field);
            let upstream:SocketAddr=cfg::value(&key("UPSTREAM"))?.parse().map_err(|_|config_error())?;
            let user=cfg::value(&key("USER"))?.into_bytes();let db=cfg::value(&key("DB"))?.into_bytes();let password=cfg::value(&key("PASSWORD"))?.into_bytes();
            let max=cfg::number(&key("MAX"),1,64,None)?;
            if !upstream.ip().is_loopback()||upstream.port()==0||user.is_empty()||user.len()>64||db.is_empty()||db.len()>64||password.is_empty()||password.len()>1024{return Err(config_error())}
            if configs.iter().any(|(s,_,_):&(Arc<Settings>,Option<Duration>,Option<cfg::KeepAlive>)|s.upstream==upstream&&s.user==user&&s.db==db){return Err(cfg::bad())}
            let rsa_key=cfg::optional(&key("RSA_PUBLIC_KEY"))?.map(|pem|{
                let key=PublicKey::from_public_key_pem(&pem).or_else(|_|PublicKey::from_pkcs1_pem(&pem)).map_err(|_|config_error())?;
                if !(256..=512).contains(&key.size())||password.len()+1>key.size()-42{return Err(config_error())}Ok(key)
            }).transpose()?;
            configs.push((Arc::new(Settings{listen:upstream,upstream,user,db,password:password.clone(),upstream_password:password,max,rsa_key}),Some(cfg::idle("MYSQL",i)?),cfg::mysql_keepalive(Some(i),max)?));
        }
    }else if !dynamic{let settings=Arc::new(Settings::from_env(true)?);let keepalive=cfg::mysql_keepalive(None,settings.max)?;configs.push((settings,None,keepalive));}
    if configs.is_empty()&&!dynamic{return Ok(())}
    for (settings,_,_) in &configs{if !bool::from(settings.password.as_slice().ct_eq(settings.upstream_password.as_slice())){return Err(config_error())}}
    let runtime=tokio::runtime::Builder::new_multi_thread().worker_threads(2).enable_all().build()?;
    let batch=std::env::var("TENSEKAI_NATIVE_BATCH_RESET").as_deref()==Ok("1");
    let direct_handshake=std::env::var("TENSEKAI_NATIVE_LEGACY_HANDSHAKE").as_deref()!=Ok("1");
    let physical=match std::env::var("TENSEKAI_NATIVE_PHYSICAL"){
        Ok(v) if v=="1"=>true,
        Ok(v) if v=="0"=>false,
        Err(std::env::VarError::NotPresent)=>direct_handshake,
        _=>return Err(config_error()),
    };
    let poll_read=cfg::number("TENSEKAI_NATIVE_MYSQL_POLL_READ",0,1,Some(0))?==1;
    let sync_reset=cfg::number("TENSEKAI_NATIVE_MYSQL_SYNC_RESET",0,1,Some(0))?==1;
    // Use the owner-local confirmed reset for the qualified physical Isekai
    // profile. Keep Classic and other transports unchanged until separately
    // qualified. An explicit diagnostic control can still select the old path.
    let owner_default=sync_reset&&poll_read&&physical&&batch&&std::env::var("TENSEKAI_CORE_PROFILE").as_deref()==Ok("isekai-v1");
    let owner_reset=cfg::number("TENSEKAI_MYSQL_OWNER_RESET_EXPERIMENT",0,1,Some(owner_default as usize))?==1;
    // Static configuration remains unchanged. Dynamic registered Isekai
    // entries independently enable the existing native acknowledged async
    // reset path only within the experimental CI-only snapshot gate.
    let async_reset=!dynamic&&(PRODUCT_SNAPSHOT_FIFO.load(std::sync::atomic::Ordering::Acquire)||(std::env::var("TENSEKAI_CI_ASYNC_SQL_RESET").as_deref()==Ok("1")&&std::env::var("GITHUB_ACTIONS").as_deref()==Ok("true")));
    if owner_reset&&(!sync_reset||!poll_read||!physical||!batch){return Err(config_error())}
    if sync_reset&&(!physical||!batch){return Err(config_error())}
    if poll_read&&!physical{return Err(config_error())}
    if physical&&!direct_handshake{return Err(config_error())}
    if mysqli_scoped&&(!physical||!batch||!direct_handshake){return Err(config_error())}
    if multi&&!direct_handshake{return Err(config_error())}
    let dynamic=if dynamic{
        if !physical||!direct_handshake||mysqli_scoped||owner_reset||async_reset{return Err(config_error())}
        let upstream:SocketAddr=cfg::value("TENSEKAI_DYNAMIC_MYSQL_UPSTREAM")?.parse().map_err(|_|config_error())?;
        if !upstream.ip().is_loopback()||upstream.port()==0{return Err(config_error())}
        let max=cfg::number("TENSEKAI_DYNAMIC_MYSQL_MAX",1,256,Some(151))?;
        let pem=cfg::value("TENSEKAI_DYNAMIC_MYSQL_RSA_PUBLIC_KEY")?;
        let key=PublicKey::from_public_key_pem(&pem).or_else(|_|PublicKey::from_pkcs1_pem(&pem)).map_err(|_|config_error())?;
        if !(256..=512).contains(&key.size()){return Err(config_error())}
        Some(Arc::new(DynamicRegistry::new(upstream,key,max,batch,poll_read,sync_reset)?))
    }else{None};
    let mut pools=Vec::new();
    let mut keepalive_tasks=Vec::new();
    if let Some(registry)=dynamic.as_ref(){
        let registry=registry.clone();
        keepalive_tasks.push(runtime.spawn(async move{loop{tokio::time::sleep(Duration::from_secs(1)).await;registry.sweep();}}));
        println!("MYSQL_DYNAMIC_CLASSIC_READY max={}",dynamic.as_ref().expect("dynamic registry").max);
    }
    for (settings,ttl,keepalive) in configs{
        let scheme=format!("tcp://{}",settings.upstream).into_bytes();let mut pool=Pool::with_batch(settings.clone(),batch);pool.idle_timeout=ttl;pool.keepalive=keepalive;pool.poll_read=poll_read;pool.sync_reset=sync_reset;pool.owner_reset=owner_reset;pool.async_reset=async_reset&&physical&&batch;pool.skip_unused_reset=std::env::var("TENSEKAI_CI_UNUSED_MYSQL_RESET").as_deref()==Ok("1")&&std::env::var("GITHUB_ACTIONS").as_deref()==Ok("true");let pool=Arc::new(pool);
        if !multi{runtime.block_on(async{
        let mut initial=Vec::new();
        for _ in 0..settings.max {
            initial.push(timeout(Duration::from_secs(5),pool.checkout()).await.map_err(|_|timed_out())??);
        }
        for s in initial{pool.recycle(s,None).await;}
        if pool.idle.lock().map_err(|_|invalid())?.len()!=settings.max{return Err(invalid())}
        Ok::<(),io::Error>(())
        })?;}
        println!("MYSQL_NATIVE_READY pool={} batch_reset={} physical={}",settings.max,batch,physical);
        println!("MYSQL_NATIVE_READ_PATH poll={}",poll_read);
        println!("MYSQL_NATIVE_RESET_PATH sync={}",sync_reset);
        println!("MYSQL_NATIVE_OWNER_RESET enabled={}",owner_reset);
        if let Some(policy)=keepalive{keepalive_tasks.push(runtime.spawn(pool.clone().keepalive_loop(policy)));}
        pools.push((scheme,pool));
    }
    if multi{let reaper=pools.iter().map(|(_,p)|p.clone()).collect::<Vec<_>>();runtime.spawn(async move{loop{tokio::time::sleep(Duration::from_secs(1)).await;for p in &reaper{p.expire_idle();}}});}
    let mut guard=NATIVE.write().map_err(|_|invalid())?;
    if guard.is_some(){return Err(config_error())}
    let admission_limit=dynamic.as_ref().map_or(128,|r|r.max.max(128)) as u32;
    *guard=Some(NativeService{runtime,pools,multi,mysqli_scoped,admission_limit,admission:Arc::new(Semaphore::new(admission_limit as usize)),ids:AtomicU32::new(1),direct_handshake,physical,keepalive_tasks,dynamic});
    Ok(())
}
pub fn stop_native(){
    let service=NATIVE.write().ok().and_then(|mut s|s.take());
    if let Some(s)=service {
        for task in &s.keepalive_tasks{task.abort();}
        s.runtime.block_on(async{for task in s.keepalive_tasks{let _=task.await;}});
        // Called only after all PHP workers and module shutdown complete.
        // Pending native acquisitions may still be finishing an abort before
        // they have taken a global permit; drain that task domain first.
        let pending_drained=s.runtime.block_on(async{
            timeout(Duration::from_secs(6),async{
                while NATIVE_PENDING_ACTIVE.load(Ordering::Acquire)!=0{tokio::time::sleep(Duration::from_millis(1)).await;}
            }).await.is_ok()
        });
        eprintln!("MYSQL_NATIVE_COOPERATIVE_ACQUIRE submitted={} finished={} active={} drained={}",NATIVE_PENDING_SUBMITTED.load(Ordering::Relaxed),NATIVE_PENDING_FINISHED.load(Ordering::Relaxed),NATIVE_PENDING_ACTIVE.load(Ordering::Acquire),pending_drained);
        // Wait for final acknowledged resets, then destroy all sockets.
        let drained=pending_drained&&matches!(s.runtime.block_on(async{timeout(Duration::from_secs(10),s.admission.clone().acquire_many_owned(s.admission_limit)).await}),Ok(Ok(_)));
        for (i,(_,pool)) in s.pools.iter().enumerate(){
        if s.multi{println!("MYSQL_NATIVE_PROFILE index={} expired={}",i+1,pool.expired.load(Ordering::Relaxed));}
        println!("MYSQL_NATIVE_IDLE_DEAD index={} discarded={}",i+1,pool.idle_dead.load(Ordering::Relaxed));
        println!("MYSQL_NATIVE_KEEPALIVE index={} ok={} failed={} reconnected={}",i+1,pool.probe_ok.load(Ordering::Relaxed),pool.probe_failed.load(Ordering::Relaxed),pool.probe_reconnected.load(Ordering::Relaxed));
        pool.profile.report();
        println!("MYSQL_NATIVE_DIRECT_AUTH authenticated={}",pool.direct_auth.load(Ordering::Relaxed));
        println!("MYSQL_NATIVE_PHYSICAL leases={}",pool.physical_leases.load(Ordering::Relaxed));
        println!("MYSQL_NATIVE_OWNER_RESETS count={}",pool.owner_resets.load(Ordering::Relaxed));
        println!("MYSQL_NATIVE_ACQUISITION ready={} slow={} batch_resets={}",pool.ready_leases.load(Ordering::Relaxed),pool.slow_leases.load(Ordering::Relaxed),pool.batch_resets.load(Ordering::Relaxed));
        println!("MYSQL_NATIVE_UNUSED_RETURNS count={}",pool.unused_returns.load(Ordering::Relaxed));
        println!("MYSQL_NATIVE_ASYNC_RESET submitted={} completed={}",pool.async_reset_submitted.load(Ordering::Relaxed),pool.async_reset_completed.load(Ordering::Relaxed));
        println!("MYSQL_NATIVE_STATS created={} reused={} reset={} discarded={} drained={}",
            pool.created.load(Ordering::Relaxed),pool.reused.load(Ordering::Relaxed),
            pool.reset.load(Ordering::Relaxed),pool.discarded.load(Ordering::Relaxed),drained);
        }
        if let Some(registry)=s.dynamic.as_ref(){
            if let Ok(state)=registry.state.lock(){
                let (mut created,mut reused,mut resets,mut submitted,mut completed)=(0,0,0,0,0);
                for pool in state.entries.values(){created+=pool.created.load(Ordering::Relaxed);reused+=pool.reused.load(Ordering::Relaxed);resets+=pool.reset.load(Ordering::Relaxed);submitted+=pool.async_reset_submitted.load(Ordering::Relaxed);completed+=pool.async_reset_completed.load(Ordering::Relaxed);pool.retire();}
                println!("MYSQL_DYNAMIC_ASYNC_RESET submitted={} completed={} drained={}",submitted,completed,drained);
                assert_eq!(submitted,completed,"dynamic MySQL native reset queue not drained");
                println!("MYSQL_DYNAMIC_CLASSIC_STATS partitions={} created={} reused={} reset={} drained={}",state.entries.len(),created,reused,resets,drained);
            }
        }
        s.runtime.shutdown_timeout(Duration::from_secs(5));
    }
}
// All these entry points are called synchronously on the owning PHP OS
// thread. Panics must never unwind into C. Opaque handles are not shared.
#[no_mangle]
pub extern "C" fn pr_mysql_native_enabled()->i32 {
    NATIVE.read().map(|s|i32::from(s.is_some())).unwrap_or(0)
}
#[no_mangle]
pub unsafe extern "C" fn pr_mysql_native_matches(p:*const u8,n:usize)->i32 {
    if p.is_null()||n>1024{return 0}
    std::panic::catch_unwind(||{
        let bytes=unsafe{std::slice::from_raw_parts(p,n)};
        NATIVE.read().ok().and_then(|s|s.as_ref().map(|v|i32::from(!v.multi&&v.pools.first().is_some_and(|(scheme,_)|scheme.as_slice()==bytes)))).unwrap_or(0)
    }).unwrap_or(0)
}
#[no_mangle]
pub extern "C" fn pr_mysql_native_open()->*mut std::ffi::c_void {
    std::panic::catch_unwind(||{
        let guard=NATIVE.read().ok()?;
        let s=guard.as_ref()?;
        let permit=s.admission.clone().try_acquire_owned().ok()?;
        let (local,remote)=tokio::io::duplex(64*1024);
        let pool=s.pools.first()?.1.clone();let id=s.ids.fetch_add(1,Ordering::Relaxed);
        let profile=if pool.profile.enabled&&id%256==0{Some(pool.clone())}else{None};
        s.runtime.spawn(async move{let _permit=permit;let _=client(remote,pool,id).await;});
        let stream=NativeStream{io:NativeIo::Duplex(local),runtime:s.runtime.handle().clone(),failed:false,profile};
        Some(Box::into_raw(Box::new(stream)).cast::<std::ffi::c_void>())
    }).ok().flatten().unwrap_or(std::ptr::null_mut())
}

// Fast native path: validate the application's actual credentials, then
// obtain an exclusive already-authenticated physical lease. No synthetic
// greeting, challenge or auth-reply packets are generated. Only owned
// scalar metadata crosses FFI, no PHP allocations or pointers enter tasks.
#[no_mangle]
pub extern "C" fn pr_mysql_native_direct_enabled()->i32{
    NATIVE.read().ok().and_then(|s|s.as_ref().map(|v|i32::from(v.direct_handshake))).unwrap_or(0)
}
#[no_mangle]
pub extern "C" fn pr_mysql_native_mysqli_scoped()->i32{
    NATIVE.read().ok().and_then(|s|s.as_ref().map(|v|i32::from(v.mysqli_scoped))).unwrap_or(0)
}
// Profile selection by endpoint + account + schema; password is checked
// separately by open_authenticated, so a wrong password cannot bypass a pool.
#[no_mangle]
pub unsafe extern "C" fn pr_mysql_native_select(scheme:*const u8,n:usize,user:*const u8,ul:usize,db:*const u8,dl:usize)->usize{
    if scheme.is_null()||n>1024{return 0}
    std::panic::catch_unwind(||{
        let scheme=unsafe{std::slice::from_raw_parts(scheme,n)};
        let guard=NATIVE.read().ok()?;let s=guard.as_ref()?;
        if s.dynamic.is_some()&&scheme==DYNAMIC_ALIAS{return Some(DYNAMIC_PROFILE-1)}
        if !s.multi{return s.pools.iter().position(|(k,_)|k.as_slice()==scheme)}
        if user.is_null()||db.is_null()||ul>64||dl>64{return None}
        let (u,d)=unsafe{(std::slice::from_raw_parts(user,ul),std::slice::from_raw_parts(db,dl))};
        s.pools.iter().position(|(k,p)|k.as_slice()==scheme&&p.settings.user.as_slice()==u&&p.settings.db.as_slice()==d)
    }).ok().flatten().map_or(0,|i|i+1)
}
// A pending acquisition holds only native ownership. The worker publishes
// a ready lease before closing its notification socket, including on failure.
// Dropping a cancelled pending handle aborts the task and discards any
// completed but unpublished physical lease (Lease::drop owns both permits).
static NATIVE_PENDING_ACTIVE:AtomicU64=AtomicU64::new(0);
pub fn pending_acquisitions()->u64{NATIVE_PENDING_ACTIVE.load(Ordering::Relaxed)}
static NATIVE_PENDING_SUBMITTED:AtomicU64=AtomicU64::new(0);
static NATIVE_PENDING_FINISHED:AtomicU64=AtomicU64::new(0);
struct PendingAcquireTaskGuard;
impl Drop for PendingAcquireTaskGuard{
    fn drop(&mut self){
        NATIVE_PENDING_FINISHED.fetch_add(1,Ordering::Relaxed);
        NATIVE_PENDING_ACTIVE.fetch_sub(1,Ordering::Release);
    }
}
struct PendingNativeAcquire {
    signal:std::os::unix::net::UnixStream,
    result:Arc<Mutex<Option<(NativeStream,BackendMeta)>>>,
    task:tokio::task::JoinHandle<()>,
}
impl Drop for PendingNativeAcquire {
    fn drop(&mut self){self.task.abort();}
}
fn pending_native_acquire(pool:Arc<Pool>,rt:tokio::runtime::Handle,global:Arc<Semaphore>,
    permit:Option<OwnedSemaphorePermit>,sampled:bool)->Result<Box<PendingNativeAcquire>>{
    let (signal,peer)=std::os::unix::net::UnixStream::pair()?;
    signal.set_nonblocking(true)?;
    let result=Arc::new(Mutex::new(None));let output=result.clone();
    let worker_rt=rt.clone();
    NATIVE_PENDING_SUBMITTED.fetch_add(1,Ordering::Relaxed);
    NATIVE_PENDING_ACTIVE.fetch_add(1,Ordering::Release);
    let pending_guard=PendingAcquireTaskGuard;
    let task=rt.spawn(async move{
        let _pending_guard=pending_guard;
        let profile=if sampled{Some(&pool.profile)}else{None};
        let acquired=timeout(Duration::from_secs(5),async{
            let permit=match permit{Some(p)=>p,None=>global.acquire_owned().await.map_err(|_|invalid())?};
            let (slot,back)=pool.acquire_slow(profile).await?;
            Ok::<_,io::Error>((permit,slot,back))
        }).await;
        if let Ok(Ok((permit,slot,back)))=acquired{
            let meta=back.meta;
            pool.slow_leases.fetch_add(1,Ordering::Relaxed);
            pool.direct_auth.fetch_add(1,Ordering::Relaxed);
            pool.physical_leases.fetch_add(1,Ordering::Relaxed);
            let sample_pool=sampled.then(||pool.clone());
            let lease=direct::Lease::new(back,pool,slot,permit,sampled);
            let stream=NativeStream{io:NativeIo::Physical(lease),runtime:worker_rt,failed:false,profile:sample_pool};
            if let Ok(mut out)=output.lock(){*out=Some((stream,meta));}
        }
        // Socket HUP is the completion notification; no application bytes.
        drop(peer);
    });
    Ok(Box::new(PendingNativeAcquire{signal,result,task}))
}
#[no_mangle]
pub unsafe extern "C" fn pr_mysql_native_acquire_fd(pending:*mut std::ffi::c_void)->i32{
    if pending.is_null(){return -1}
    unsafe{&*pending.cast::<PendingNativeAcquire>()}.signal.as_raw_fd()
}
#[no_mangle]
pub unsafe extern "C" fn pr_mysql_native_acquire_finish(pending:*mut std::ffi::c_void,
    meta:*mut BackendMeta)->*mut std::ffi::c_void{
    if pending.is_null()||meta.is_null(){return std::ptr::null_mut()}
    let pending=unsafe{Box::from_raw(pending.cast::<PendingNativeAcquire>())};
    let output=pending.result.lock().ok().and_then(|mut out|out.take());
    if let Some((stream,backend))=output{
        unsafe{*meta=backend};
        return Box::into_raw(Box::new(stream)).cast()
    }
    std::ptr::null_mut()
}
#[no_mangle]
pub unsafe extern "C" fn pr_mysql_native_acquire_cancel(pending:*mut std::ffi::c_void){
    if !pending.is_null(){drop(unsafe{Box::from_raw(pending.cast::<PendingNativeAcquire>())});}
}
#[no_mangle]
pub unsafe extern "C" fn pr_mysql_native_open_authenticated(
    profile_id:usize,user:*const u8,user_len:usize,password:*const u8,password_len:usize,
    db:*const u8,db_len:usize,meta:*mut BackendMeta,error:*mut i32,
    cooperative:i32,pending:*mut *mut std::ffi::c_void,
)->*mut std::ffi::c_void{
    if error.is_null()||meta.is_null()||pending.is_null(){return std::ptr::null_mut()}
    unsafe{*error=2002;*pending=std::ptr::null_mut()};
    if user.is_null()||password.is_null()||(db.is_null()&&db_len!=0)||user_len>64||password_len>1024||db_len>64{
        unsafe{*error=1045};return std::ptr::null_mut()
    }
    std::panic::catch_unwind(std::panic::AssertUnwindSafe(||{
        let u=unsafe{std::slice::from_raw_parts(user,user_len)};
        let p=unsafe{std::slice::from_raw_parts(password,password_len)};
        let d=if db_len==0{&[][..]}else{unsafe{std::slice::from_raw_parts(db,db_len)}};
        let (pool,rt,global,id,physical,mysqli_scoped)={
            let guard=NATIVE.read().ok()?;
            let s=guard.as_ref()?;
            if !s.direct_handshake{return None}
            let pool=if profile_id==DYNAMIC_PROFILE{
                let scope=crate::db_scope::current()?;
                let registry=s.dynamic.as_ref()?;
                match registry.resolve(scope,u,p,d,s.runtime.handle()){
                    Ok(pool)=>pool,
                    Err(e)=>{if e.kind()==io::ErrorKind::PermissionDenied{unsafe{*error=1045}}return None}
                }
            }else{s.pools.get(profile_id.checked_sub(1)?)?.1.clone()};
            // IDs here are used exclusively to sample diagnostics. Avoid a
            // shared atomic write on every unprofiled PDO checkout.
            let id=if pool.profile.enabled{s.ids.fetch_add(1,Ordering::Relaxed)}else{0};
            (pool,s.runtime.handle().clone(),s.admission.clone(),id,s.physical,s.mysqli_scoped)
        };
        let sampled=pool.profile.enabled&&id%256==0;
        let start=if sampled{Some(Instant::now())}else{None};
        // DynamicRegistry::resolve already compares all three fields once
        // against the authoritative authenticated entry on every return.
        // Static profiles retain their original exact comparison, including
        // the narrowly configured mysqli scope. Never fall back to TCP.
        if profile_id!=DYNAMIC_PROFILE{
            let scoped=mysqli_scoped&&d.is_empty();
            let valid=pool.settings.user.as_slice().ct_eq(u)&pool.settings.password.as_slice().ct_eq(p)&(pool.settings.db.as_slice().ct_eq(d)|subtle::Choice::from(scoped as u8));
            if !bool::from(valid){unsafe{*error=1045};return None}
        }
        finish(if sampled{Some(&pool.profile.phases[0])}else{None},start);
        let start=if sampled{Some(Instant::now())}else{None};
        let profile=if sampled{Some(&pool.profile)}else{None};
        let cooperative=cooperative==1&&physical&&FIXED32_FAIL_FAST.load(Ordering::Acquire);
        let permit=match global.clone().try_acquire_owned(){
            Ok(permit)=>permit,
            Err(tokio::sync::TryAcquireError::NoPermits) if cooperative=>{
                let acquired=pending_native_acquire(pool.clone(),rt.clone(),global.clone(),None,sampled).ok()?;
                unsafe{*pending=Box::into_raw(acquired).cast()};
                return None
            },
            Err(_)=>return None,
        };
        let (slot,mut back)=match pool.try_ready().ok()?{
            Some(lease)=>{
                pool.ready_leases.fetch_add(1,Ordering::Relaxed);
                finish(profile.map(|p|&p.phases[8]),start);
                lease
            },
            None=>{
                if cooperative{
                    let acquired=pending_native_acquire(pool.clone(),rt.clone(),global.clone(),Some(permit),sampled).ok()?;
                    unsafe{*pending=Box::into_raw(acquired).cast()};
                    return None
                }
                let lease=if FIXED32_FAIL_FAST.load(Ordering::Acquire){
                    // Claim capacity atomically, then recheck idle. If no
                    // permit is available, return immediately; only a new
                    // physical connect may perform bounded synchronous I/O.
                    let slot=pool.slots.clone().try_acquire_owned().ok()?;
                    let back=match pool.take_idle().ok()?{
                        Some(back)=>back,
                        None=>rt.block_on(async{timeout(Duration::from_secs(5),pool.connect_new()).await}).ok()?.ok()?
                    };
                    (slot,back)
                }else{
                    rt.block_on(async{
                        timeout(Duration::from_secs(5),pool.acquire_slow(profile)).await.map_err(|_|timed_out())?
                    }).ok()?
                };
                pool.slow_leases.fetch_add(1,Ordering::Relaxed);lease
            }
        };
        finish(if sampled{Some(&pool.profile.phases[1])}else{None},start);
        unsafe{*meta=back.meta};
        let profile=if sampled{Some(pool.clone())}else{None};
        pool.direct_auth.fetch_add(1,Ordering::Relaxed);
        if physical{
            pool.physical_leases.fetch_add(1,Ordering::Relaxed);
            let lease=direct::Lease::new(back,pool,slot,permit,sampled);
            unsafe{*error=0};
            return Some(Box::into_raw(Box::new(NativeStream{io:NativeIo::Physical(lease),runtime:rt,failed:false,profile})).cast::<std::ffi::c_void>())
        }
        let (local,mut remote)=tokio::io::duplex(64*1024);
        rt.spawn(async move{
            let _permit=permit;
            let profile=if sampled{Some(&pool.profile)}else{None};
            let m=profile.map(|p|&p.phases[2]);let t=mark(m);
            let result=session(&mut remote,&mut back,profile).await;
            finish(m,t);
            drop(remote);
            if result.is_ok(){pool.recycle(back,profile).await}else{drop(back);pool.discarded.fetch_add(1,Ordering::Relaxed);}
            drop(slot);
        });
        unsafe{*error=0};
        let stream=NativeStream{io:NativeIo::Duplex(local),runtime:rt,failed:false,profile};
        Some(Box::into_raw(Box::new(stream)).cast::<std::ffi::c_void>())
    })).ok().flatten().unwrap_or(std::ptr::null_mut())
}

// A duplex stream can complete a read/write immediately. Avoid entering
// Tokio and allocating/registering a timer in that case. Pending registers
// a no-op waker only for this probe; block_on immediately re-polls with
// the real waker, including the readiness check, so no wake is lost.
// There is exactly one owner of each endpoint.
fn probe_read(io:&mut tokio::io::DuplexStream,bytes:&mut [u8])->std::task::Poll<Result<usize>>{
    let mut cx=std::task::Context::from_waker(std::task::Waker::noop());
    let mut buf=ReadBuf::new(bytes);
    match std::pin::Pin::new(io).poll_read(&mut cx,&mut buf){
        std::task::Poll::Ready(Ok(()))=>std::task::Poll::Ready(Ok(buf.filled().len())),
        std::task::Poll::Ready(Err(e))=>std::task::Poll::Ready(Err(e)),
        std::task::Poll::Pending=>std::task::Poll::Pending,
    }
}
fn probe_write(io:&mut tokio::io::DuplexStream,bytes:&[u8])->std::task::Poll<Result<usize>>{
    let mut cx=std::task::Context::from_waker(std::task::Waker::noop());
    std::pin::Pin::new(io).poll_write(&mut cx,bytes)
}
fn ffi_measure(s:&NativeStream,start:Option<Instant>,index:usize,n:usize){
    if let (Some(p),Some(t))=(&s.profile,start){
        p.profile.ffi[index].add(t.elapsed());
        p.profile.ffi_bytes[index/2].fetch_add(n as u64,Ordering::Relaxed);
    }
}
// Return -2 with a borrowed FD only if a native receive actually got
// EAGAIN. The C bridge suspends outside the Rust borrow and retries; all
// fragmented frame state remains in the original exclusive lease.
#[no_mangle]
pub unsafe extern "C" fn pr_mysql_native_read_cooperative(handle:*mut std::ffi::c_void,buf:*mut u8,n:usize,fd:*mut i32,ms:*mut u64)->isize{
    if n==0{return 0}
    if handle.is_null()||buf.is_null()||fd.is_null()||ms.is_null()||n>MAX_PACKET+4{return -1}
    let s=unsafe{&mut *handle.cast::<NativeStream>()};
    if s.failed{return -1}
    if !matches!(&s.io,NativeIo::Physical(lease) if lease.cooperative_supported()){
        return unsafe{pr_mysql_native_read(handle,buf,n)};
    }
    let result=std::panic::catch_unwind(std::panic::AssertUnwindSafe(||{
        let out=unsafe{std::slice::from_raw_parts_mut(buf,n)};
        let start=s.profile.as_ref().map(|_|Instant::now());
        let NativeIo::Physical(lease)=&mut s.io else{unreachable!()};
        match lease.read_cooperative(out){
            Ok(direct::CooperativeRead::Data(k))=>{ffi_measure(s,start,0,k);k as isize},
            Ok(direct::CooperativeRead::Wait(f,t))=>{
                unsafe{*fd=f;*ms=t;}
                ffi_measure(s,start,1,0);
                -2
            },
            Err(_)=>-1,
        }
    })).unwrap_or(-1);
    if result==-1{s.failed=true;}
    result
}
#[no_mangle]
pub unsafe extern "C" fn pr_mysql_native_wait_cancel(handle:*mut std::ffi::c_void){
    if !handle.is_null(){unsafe{&mut *handle.cast::<NativeStream>()}.failed=true;}
}
#[no_mangle]
pub unsafe extern "C" fn pr_mysql_native_read(handle:*mut std::ffi::c_void,buf:*mut u8,n:usize)->isize{
    if n==0{return 0} if handle.is_null()||buf.is_null()||n>MAX_PACKET+4{return -1}
    std::panic::catch_unwind(std::panic::AssertUnwindSafe(||{
        let s=unsafe{&mut *handle.cast::<NativeStream>()};
        if s.failed{return -1}
        let bytes=unsafe{std::slice::from_raw_parts_mut(buf,n)};
        let start=s.profile.as_ref().map(|_|Instant::now());
        let (result,index)=match &mut s.io{
            NativeIo::Physical(lease)=>lease.read(&s.runtime,bytes),
            NativeIo::Duplex(io)=>match probe_read(io,bytes){
            std::task::Poll::Ready(v)=>(v,0),
            std::task::Poll::Pending=>{
                let rt=s.runtime.clone();
                let v=rt.block_on(async{timeout(Duration::from_secs(35),io.read(bytes)).await}).map_err(|_|timed_out()).and_then(|v|v);
                (v,1)
            }
        }};
        match result{
            Ok(k)=>{ffi_measure(s,start,index,k);k as isize},
            Err(_)=>{s.failed=true;-1}
        }
    })).unwrap_or(-1)
}
#[no_mangle]
pub unsafe extern "C" fn pr_mysql_native_write(handle:*mut std::ffi::c_void,buf:*const u8,n:usize)->isize{
    if n==0{return 0} if handle.is_null()||buf.is_null()||n>MAX_PACKET+4{return -1}
    std::panic::catch_unwind(std::panic::AssertUnwindSafe(||{
        let s=unsafe{&mut *handle.cast::<NativeStream>()};
        if s.failed{return -1}
        let bytes=unsafe{std::slice::from_raw_parts(buf,n)};
        let start=s.profile.as_ref().map(|_|Instant::now());
        if let NativeIo::Physical(lease)=&mut s.io{
            return match lease.write(&s.runtime,bytes){
                Ok(waited)=>{ffi_measure(s,start,if waited{3}else{2},n);n as isize},
                Err(_)=>{s.failed=true;-1}
            }
        }
        let NativeIo::Duplex(io)=&mut s.io else{unreachable!()};
        let sent=match probe_write(io,bytes){
            std::task::Poll::Ready(Ok(k))=>k,
            std::task::Poll::Ready(Err(_))=>{s.failed=true;return -1},
            std::task::Poll::Pending=>0,
        };
        if sent==n{ffi_measure(s,start,2,n);return n as isize}
        let rt=s.runtime.clone();
        match rt.block_on(async{timeout(Duration::from_secs(35),io.write_all(&bytes[sent..])).await}){
            Ok(Ok(()))=>{ffi_measure(s,start,3,n);n as isize},
            _=>{s.failed=true;-1}
        }
    })).unwrap_or(-1)
}
#[no_mangle]
pub unsafe extern "C" fn pr_mysql_native_close(handle:*mut std::ffi::c_void){
    if !handle.is_null(){let _=std::panic::catch_unwind(||{
        let NativeStream{io,runtime,failed,..}=*unsafe{Box::from_raw(handle.cast::<NativeStream>())};
        if let NativeIo::Physical(lease)=io{lease.close(&runtime,failed);}
    });}
}

#[cfg(test)]
mod tests{
    use super::*;
    #[tokio::test]
    async fn stale_idle_mysql_socket_is_never_leased(){
        let listener=TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr=listener.local_addr().unwrap();
        let pool=Pool::new(Arc::new(Settings{listen:addr,upstream:addr,user:b"test".to_vec(),db:b"test".to_vec(),
            password:b"test".to_vec(),upstream_password:b"test".to_vec(),max:1,rsa_key:None}));
        for fault in [0,1,2]{
            let socket=TcpStream::connect(addr).await.unwrap();
            let (mut peer,_)=listener.accept().await.unwrap();
            let backend=Backend{io:BufReader::new(socket),meta:BackendMeta{thread_id:1,status:2,version:[0;128]},last_probe:None,birth:Instant::now(),physical_budget:None};
            match fault{
                1=>{peer.shutdown().await.unwrap();},
                2=>{peer.write_all(b"unsolicited bytes").await.unwrap();},
                _=>{}
            }
            if fault!=0{
                tokio::time::timeout(Duration::from_secs(2),backend.io.get_ref().readable()).await.unwrap().unwrap();
            }
            pool.idle.lock().unwrap().push((backend,Instant::now()));
            let lease=pool.try_ready().unwrap();
            assert_eq!(lease.is_some(),fault==0);
            drop(lease);
            assert_eq!(pool.slots.available_permits(),1);
            assert!(pool.idle.lock().unwrap().is_empty());
        }
        assert_eq!(pool.reused.load(Ordering::Relaxed),1);
        assert_eq!(pool.idle_dead.load(Ordering::Relaxed),2);
    }
    #[tokio::test]
    async fn scheduled_ping_preserves_idle_age_and_never_touches_leased_socket(){
        let listener=TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr=listener.local_addr().unwrap();
        let policy=crate::db_profiles::KeepAlive{interval:Duration::from_millis(20),deadline:Duration::from_millis(200),warm:1};
        let mut pool=Pool::new(Arc::new(Settings{listen:addr,upstream:addr,user:b"test".to_vec(),db:b"test".to_vec(),
            password:b"test".to_vec(),upstream_password:b"test".to_vec(),max:1,rsa_key:None}));
        pool.keepalive=Some(policy);pool.idle_timeout=Some(Duration::from_secs(1));
        let pool=Arc::new(pool);
        let socket=TcpStream::connect(addr).await.unwrap();
        let (mut peer,_)=listener.accept().await.unwrap();
        let since=Instant::now()-Duration::from_secs(2);
        pool.idle.lock().unwrap().push((Backend{io:BufReader::new(socket),meta:BackendMeta{thread_id:1,status:2,version:[0;128]},last_probe:None,birth:Instant::now(),physical_budget:None},since));
        let task=tokio::spawn(pool.clone().keepalive_loop(policy));
        let mut seq=0;
        let cmd=timeout(Duration::from_secs(2),read(&mut peer,&mut seq)).await.unwrap().unwrap();
        assert_eq!(cmd.body(),&[0x0e]);
        send(&mut peer,&mut seq,generic_ok()).await.unwrap();
        timeout(Duration::from_secs(2),async{while pool.probe_ok.load(Ordering::Relaxed)==0{tokio::task::yield_now().await;}}).await.unwrap();
        task.abort();let _=task.await;
        assert_eq!(pool.idle.lock().unwrap()[0].1,since);
        let lease=pool.try_ready().unwrap().unwrap();
        pool.keepalive_tick(policy).await;
        assert_eq!(pool.probe_ok.load(Ordering::Relaxed),1);
        assert_eq!(pool.slots.available_permits(),0);
        // Readiness may remain cached after the previous packet. Actual data
        // or EOF are both errors; only a pending read proves no traffic.
        let mut unexpected=[0u8;1];
        assert!(timeout(Duration::from_millis(30),peer.read(&mut unexpected)).await.is_err());
        drop(lease);
    }
    #[tokio::test]
    async fn failed_idle_ping_discards_socket_and_releases_slot(){
        let listener=TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr=listener.local_addr().unwrap();
        let pool=Pool::new(Arc::new(Settings{listen:addr,upstream:addr,user:b"test".to_vec(),db:b"test".to_vec(),
            password:b"test".to_vec(),upstream_password:b"test".to_vec(),max:1,rsa_key:None}));
        let socket=TcpStream::connect(addr).await.unwrap();
        let (mut peer,_)=listener.accept().await.unwrap();
        pool.idle.lock().unwrap().push((Backend{io:BufReader::new(socket),meta:BackendMeta{thread_id:1,status:2,version:[0;128]},last_probe:None,birth:Instant::now(),physical_budget:None},Instant::now()));
        let policy=crate::db_profiles::KeepAlive{interval:Duration::from_secs(1),deadline:Duration::from_millis(50),warm:0};
        let ((),())=tokio::join!(pool.keepalive_tick(policy),async{
            let mut seq=0;assert_eq!(read(&mut peer,&mut seq).await.unwrap().body(),&[0x0e]);
            // Do not acknowledge: the entire probe sweep has a bounded deadline.
        });
        assert_eq!(pool.probe_failed.load(Ordering::Relaxed),1);
        assert!(pool.idle.lock().unwrap().is_empty());
        assert_eq!(pool.slots.available_permits(),1);
    }
    #[tokio::test]
    async fn reusable_packet_and_duplex_probe(){
        use std::task::Poll;
        let (mut a,mut b)=tokio::io::duplex(32);
        let mut one=[0;1];
        assert!(matches!(probe_read(&mut a,&mut one),Poll::Pending));
        assert!(matches!(probe_write(&mut b,b"x"),Poll::Ready(Ok(1))));
        assert!(matches!(probe_read(&mut a,&mut one),Poll::Ready(Ok(1))));
        assert_eq!(&one,b"x");
        let mut p=Packet(Vec::with_capacity(16));
        let mut send_seq=0;let mut recv_seq=0;
        send(&mut b,&mut send_seq,b"abcdef").await.unwrap();
        read_into(&mut a,&mut recv_seq,&mut p).await.unwrap();
        let cap=p.0.capacity();assert_eq!(p.body(),b"abcdef");
        send(&mut b,&mut send_seq,b"xy").await.unwrap();
        read_into(&mut a,&mut recv_seq,&mut p).await.unwrap();
        assert_eq!(p.body(),b"xy");assert_eq!(p.0.capacity(),cap);
        send(&mut b,&mut send_seq,b"z").await.unwrap();
        recv_seq=42;assert!(read_into(&mut a,&mut recv_seq,&mut p).await.is_err());
    }
    #[tokio::test]
    async fn reset_batch_requires_all_three_acknowledgements(){
        let frames=maintenance_frames(b"test_db");
        for bad_reply in 0..=3{
            let (mut client,mut server)=tokio::io::duplex(256);
            let expected=frames.clone();
            let actor=tokio::spawn(async move{
                let mut received=vec![0;expected.len()];
                server.read_exact(&mut received).await.unwrap();
                assert_eq!(received,expected);
                for i in 1..=3{
                    let mut seq=1;
                    let body=if bad_reply==i{error_packet()}else{generic_ok()};
                    send(&mut server,&mut seq,body).await.unwrap();
                }
            });
            let result=restore_batch(&mut client,&frames).await;
            assert_eq!(result.is_ok(),bad_reply==0);
            actor.await.unwrap();
        }
        let (mut client,mut server)=tokio::io::duplex(256);
        let n=frames.len();
        let actor=tokio::spawn(async move{
            server.read_exact(&mut vec![0;n]).await.unwrap();
            let mut seq=1;send(&mut server,&mut seq,generic_ok()).await.unwrap();
            // Disconnect before remaining acknowledgements.
        });
        assert!(restore_batch(&mut client,&frames).await.is_err());
        actor.await.unwrap();
    }
    #[test]fn framing_bounds(){
        assert!(lenenc(&mut &[252,1][..]).is_err());
        assert!(lenenc(&mut &[251][..]).is_err());
        assert_eq!(lenenc(&mut &[253,1,2,0][..]).unwrap(),513);
        assert_eq!(ok_status(generic_ok()).unwrap(),2);
        assert!(ok_status(&[0,0,0,2,0]).is_err());
        assert_eq!(eof_status(&[254,0,0,8,0]).unwrap(),8);
        assert!(eof_status(&[254,0]).is_err());
    }
    #[test]fn mysqlnd_handshake_without_optional_prepared_multi_results(){
        let settings=Settings{
            listen:"127.0.0.1:13307".parse().unwrap(),
            upstream:"127.0.0.1:13306".parse().unwrap(),
            user:b"test_user".to_vec(),db:b"test_db".to_vec(),
            password:b"test-password".to_vec(),upstream_password:b"upstream-test".to_vec(),max:1,rsa_key:None,
        };
        let nonce=[7u8;20];
        // PHP 8.5 MYSQLND_CAPABILITIES plus CONNECT_WITH_DB. LOCAL_FILES
        // is a client preference only; the server never advertises it.
        let flags=LONG_PASSWORD|LONG_FLAG|TRANSACTIONS|PROTOCOL_41|SECURE|MULTI_RESULTS|PLUGIN_AUTH|WITH_DB|128;
        let mut packet=Vec::new();
        packet.extend(flags.to_le_bytes());packet.extend((MAX_PACKET as u32).to_le_bytes());
        packet.push(45);packet.extend([0;23]);packet.extend(&settings.user);packet.push(0);
        packet.push(32);packet.extend(scramble(&settings.password,&nonce));
        packet.extend(&settings.db);packet.push(0);packet.extend(PLUGIN);packet.push(0);
        assert!(verify_front(&packet,&settings,&nonce).is_ok());
        let mut bad=packet.clone();bad[32+settings.user.len()+2]^=1;
        assert!(verify_front(&bad,&settings,&nonce).is_err());
        for n in 0..packet.len(){assert!(verify_front(&packet[..n],&settings,&nonce).is_err());}
        assert!(verify_front(&packet,&settings,&[8;20]).is_err());
    }
    #[test]fn proof_changes_with_nonce(){assert_ne!(scramble(b"test",&[1;20]),scramble(b"test",&[2;20]));}
}

