//! Worker-side inherited broker channel. Blocking IPC is kept off Tokio
//! request executors; failures close the channel permanently (no local fallback).
use crate::{download_registry::Error,download_wire::{self,Code,FileInfo,Proof,Request,Response}};
use axum::body::{Body,Bytes};
use http_body::Body as HttpBody;
use std::{future::poll_fn,pin::Pin};
use std::{fs::File,os::{fd::{AsRawFd,FromRawFd,OwnedFd,RawFd},unix::net::UnixStream},sync::{Arc,Mutex,OnceLock},time::Duration,io};
static CLIENT:OnceLock<Arc<Client>>=OnceLock::new();
pub struct Client{socket:Mutex<Option<UnixStream>>}
fn error(c:Code)->Error{match c{Code::Invalid=>Error::Invalid,Code::Unavailable=>Error::Unavailable,Code::Busy=>Error::Busy,Code::Capacity=>Error::Capacity,Code::Entropy=>Error::Entropy}}
pub fn get()->Option<Arc<Client>>{CLIENT.get().cloned()}
pub fn install_inherited(handoff:bool)->io::Result<()>{
    let Some(raw)=std::env::var_os("TENSEKAI_DOWNLOAD_BROKER_FD")else{return Ok(())};
    std::env::remove_var("TENSEKAI_DOWNLOAD_BROKER_FD");
    let fd:RawFd=raw.to_str().and_then(|s|s.parse().ok()).filter(|n|*n>=3).ok_or_else(||io::Error::other("invalid broker fd"))?;
    if !handoff{return Err(io::Error::other("download broker requires managed handoff"))}
    let mut kind=0i32;let mut len=std::mem::size_of::<i32>() as libc::socklen_t;
    if unsafe{libc::getsockopt(fd,libc::SOL_SOCKET,libc::SO_TYPE,(&mut kind as *mut i32).cast(),&mut len)}!=0||kind!=libc::SOCK_STREAM{return Err(io::Error::other("invalid broker socket"))}
    let socket=unsafe{UnixStream::from_raw_fd(fd)};
    socket.peer_addr()?;socket.local_addr()?;
    if unsafe{libc::fcntl(fd,libc::F_SETFD,libc::FD_CLOEXEC)}<0{return Err(io::Error::last_os_error())}
    socket.set_read_timeout(Some(Duration::from_secs(2)))?;socket.set_write_timeout(Some(Duration::from_secs(2)))?;
    CLIENT.set(Arc::new(Client{socket:Mutex::new(Some(socket))})).map_err(|_|io::Error::other("duplicate download broker"))
}
impl Client{
    fn call(&self,request:Request,fd:Option<RawFd>)->Result<(Response,Option<OwnedFd>),Error>{
        let mut guard=self.socket.lock().map_err(|_|Error::Unavailable)?;
        let socket=guard.as_ref().ok_or(Error::Unavailable)?;
        let result=download_wire::send(socket,&request,fd).and_then(|_|download_wire::receive::<Response>(socket));
        match result{
            Ok(Some((Response::Error{code},None)))=>Err(error(code)),
            Ok(Some(v))=>Ok(v),
            _=>{guard.take();Err(Error::Unavailable)}
        }
    }
    pub fn issue(&self,file:&File,filename:String,ttl:u32,count:u16,resume:bool,proof:Proof)->Result<String,Error>{
        match self.call(Request::Issue{filename,ttl,count,resume,proof},Some(file.as_raw_fd()))?{(Response::Issued{token},None)=>Ok(token),_=>Err(Error::Unavailable)}
    }
    pub fn inspect(&self,token:String,proof:Proof)->Result<(File,FileInfo),Error>{
        match self.call(Request::Inspect{token,proof},None)?{(Response::File{info},Some(fd))=>Ok((File::from(fd),info)),_=>Err(Error::Unavailable)}
    }
    pub fn acquire(self:&Arc<Self>,token:String,proof:Proof,start:u64,end:u64)->Result<RemoteLease,Error>{
        match self.call(Request::Acquire{token,proof,start,end},None)?{
            (Response::Acquired{lease},None)=>Ok(RemoteLease{client:self.clone(),id:Some(lease),emitted:0}),
            _=>Err(Error::Unavailable)
        }
    }
    pub fn revoke(&self,token:String)->Result<bool,Error>{
        match self.call(Request::Revoke{token},None)?{(Response::Revoked{revoked},None)=>Ok(revoked),_=>Err(Error::Unavailable)}
    }
    fn finish(&self,lease:u64,emitted:u64)->Result<bool,Error>{
        match self.call(Request::Finish{lease,emitted},None)?{(Response::Finished{consumed},None)=>Ok(consumed),_=>Err(Error::Unavailable)}
    }
    fn live(&self,lease:u64)->bool{matches!(self.call(Request::Live{lease},None),Ok((Response::Live{live:true},None)))}
}
pub struct RemoteLease{client:Arc<Client>,id:Option<u64>,emitted:u64}
impl RemoteLease{
    pub fn finish(mut self,emitted:u64)->Result<bool,Error>{
        let id=self.id.take().ok_or(Error::Unavailable)?;self.client.finish(id,emitted)
    }
    async fn live(&self)->bool{
        let client=self.client.clone();let Some(id)=self.id else{return false};
        tokio::task::spawn_blocking(move||client.live(id)).await.unwrap_or(false)
    }
}
impl Drop for RemoteLease{
    fn drop(&mut self){
        if let Some(id)=self.id.take(){
            let client=self.client.clone();let emitted=self.emitted;
            if let Ok(rt)=tokio::runtime::Handle::try_current(){rt.spawn_blocking(move||{let _=client.finish(id,emitted);});}
            else{let _=client.finish(id,emitted);}
        }
    }
}
struct Transfer{body:Body,lease:RemoteLease,expected:u64}
pub fn tracked(body:Body,lease:RemoteLease,expected:u64)->Body{
    Body::from_stream(futures_util::stream::unfold(Some(Transfer{body,lease,expected}),|state|async move{
        let mut state=state?;
        let fail=||Some((Err::<Bytes,io::Error>(io::Error::other("download unavailable")),None));
        if !state.lease.live().await{return fail()}
        let next=poll_fn(|cx|Pin::new(&mut state.body).poll_frame(cx)).await;
        let Some(Ok(frame))=next else{return fail()};
        let Ok(data)=frame.into_data()else{return fail()};
        let emitted=state.lease.emitted.saturating_add(data.len() as u64);
        if emitted>state.expected{return fail()}
        // Recheck immediately after the read, before handing bytes to Hyper.
        if !state.lease.live().await{return fail()}
        if emitted==state.expected{
            let lease=state.lease;
            // Commit the final frame before releasing it to Hyper. On an
            // uncertain reply fail closed rather than permit another download.
            match tokio::task::spawn_blocking(move||lease.finish(emitted)).await{
                Ok(Ok(true))=>crate::ghost_delivery::audit("download_consumed"),
                Ok(Ok(false))=>{},
                _=>return fail()
            }
            Some((Ok(data),None))
        }else{
            state.lease.emitted=emitted;Some((Ok(data),Some(state)))
        }
    }))
}
