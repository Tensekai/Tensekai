//! Private request transport for an isolated app owner. The satellite
//! chooses the app before creating a request channel; no HTTP header can
//! select a destination or authorize a second execution.
use serde::{Deserialize,Serialize};
use std::{io,os::fd::AsRawFd,os::unix::net::UnixDatagram,time::Duration};
use tokio::{io::{AsyncReadExt,AsyncWriteExt,unix::AsyncFd},net::UnixStream,time::timeout};

const MAX_META:usize=256*1024;
const MAX_BODY:usize=8*1024*1024;
const ADMISSION_TIMEOUT:Duration=Duration::from_secs(3);
fn invalid(why:&'static str)->io::Error{io::Error::new(io::ErrorKind::InvalidData,why)}
#[derive(Debug,Clone,PartialEq,Eq,Serialize,Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct RequestMeta{
    pub script:String,pub method:String,pub uri:String,pub query:String,
    pub content_type:String,pub cookie:String,pub authorization:String,
    pub vars:Vec<(String,String)>,pub proto_num:i32,
}
#[derive(Debug,Clone,PartialEq,Eq,Serialize,Deserialize)]
#[serde(deny_unknown_fields)]
pub(crate) struct ResponseMeta{
    pub status:u16,pub headers:Vec<(String,Vec<u8>)>,
    #[serde(default)] pub streaming:bool,
}
fn credentials(fd:i32)->io::Result<libc::ucred>{
    let mut value=libc::ucred{pid:0,uid:0,gid:0};
    let mut len=std::mem::size_of::<libc::ucred>() as libc::socklen_t;
    let n=unsafe{libc::getsockopt(fd,libc::SOL_SOCKET,libc::SO_PEERCRED,(&mut value as *mut libc::ucred).cast(),&mut len)};
    if n!=0||len as usize!=std::mem::size_of::<libc::ucred>()||value.pid<=0{return Err(invalid("invalid app peer credentials"))}
    Ok(value)
}
fn same(a:libc::ucred,b:libc::ucred)->bool{a.pid==b.pid&&a.uid==b.uid&&a.gid==b.gid}
/// No TCP listener, path socket, or client-selected destination. The peer
/// is created in the parent process and handed once to a child over an
/// existing private launcher-supplied Unix datagram pair.
pub(crate) fn connect(channel:&UnixDatagram)->io::Result<UnixStream>{
    let (client,worker)=UnixStream::pair()?;
    crate::handoff::send_fd(channel,worker.as_raw_fd())?;
    drop(worker);
    Ok(client)
}
pub(crate) struct Incoming{control:AsyncFd<UnixDatagram>,parent:libc::ucred}
impl Incoming{
    pub(crate) fn new(channel:UnixDatagram)->io::Result<Self>{
        channel.set_nonblocking(true)?;
        let parent=credentials(channel.as_raw_fd())?;
        // SAFETY: the owned control socket is moved into AsyncFd and remains
        // valid until AsyncFd deregisters it.
        let control=unsafe{AsyncFd::register(channel)}.map_err(|e|e.into_parts().1)?;
        Ok(Self{control,parent})
    }
    pub(crate) async fn accept(&self)->io::Result<UnixStream>{
        loop{
            let mut ready=self.control.readable().await?;
            let fd=match ready.try_io(|c|crate::handoff::recv_fd(c.get_ref())){
                Ok(Ok(fd))=>fd,
                Ok(Err(e)) if e.kind()==io::ErrorKind::InvalidData=>continue,
                Ok(Err(e))=>return Err(e),Err(_)=>continue,
            };
            let raw=fd.as_raw_fd();
            let mut addr:libc::sockaddr_storage=unsafe{std::mem::zeroed()};
            let mut len=std::mem::size_of_val(&addr) as libc::socklen_t;
            if unsafe{libc::getpeername(raw,(&mut addr as *mut libc::sockaddr_storage).cast(),&mut len)}!=0
                ||addr.ss_family as i32!=libc::AF_UNIX{continue}
            let mut ty=0i32;let mut n=std::mem::size_of_val(&ty) as libc::socklen_t;
            if unsafe{libc::getsockopt(raw,libc::SOL_SOCKET,libc::SO_TYPE,(&mut ty as *mut i32).cast(),&mut n)}!=0||ty!=libc::SOCK_STREAM{continue}
            let Ok(peer)=credentials(raw)else{continue};
            if !same(peer,self.parent){continue}
            let std_stream=std::os::unix::net::UnixStream::from(fd);
            std_stream.set_nonblocking(true)?;
            return UnixStream::from_std(std_stream)
        }
    }
}
async fn write_frame<M:Serialize>(stream:&mut UnixStream,meta:&M,body:&[u8])->io::Result<()>{
    let head=serde_json::to_vec(meta).map_err(io::Error::other)?;
    if head.is_empty()||head.len()>MAX_META||body.len()>MAX_BODY{return Err(invalid("app frame exceeds bound"))}
    stream.write_u32(head.len() as u32).await?;
    stream.write_u32(body.len() as u32).await?;
    stream.write_all(&head).await?;
    stream.write_all(body).await?;
    stream.flush().await
}
async fn read_frame<M:for<'de> Deserialize<'de>>(stream:&mut UnixStream)->io::Result<(M,Vec<u8>)>{
    let m=stream.read_u32().await? as usize;
    let b=stream.read_u32().await? as usize;
    if m==0||m>MAX_META||b>MAX_BODY{return Err(invalid("app frame exceeds bound"))}
    let mut head=vec![0;m];stream.read_exact(&mut head).await?;
    let meta=serde_json::from_slice(&head).map_err(io::Error::other)?;
    let mut body=vec![0;b];stream.read_exact(&mut body).await?;
    Ok((meta,body))
}
impl RequestMeta{
    fn validate(&self)->io::Result<()>{
        if !self.script.starts_with('/')||!self.script.ends_with(".php")||self.script.len()>4096||
            self.method.is_empty()||self.method.len()>32||axum::http::Method::from_bytes(self.method.as_bytes()).is_err()||
            !self.uri.starts_with('/')||self.uri.starts_with("//")||self.uri.len()>16384||self.vars.len()>1024||
            self.vars.iter().any(|(k,v)|k.is_empty()||k.len()>1024||v.len()>16384||k.as_bytes().contains(&0)||v.as_bytes().contains(&0))
        {return Err(invalid("invalid app request metadata"))}Ok(())
    }
}
pub(crate) async fn send_request(stream:&mut UnixStream,meta:&RequestMeta,body:&[u8])->io::Result<()>{
    meta.validate()?;timeout(ADMISSION_TIMEOUT,write_frame(stream,meta,body)).await.map_err(|_|invalid("app frame send timeout"))?
}
pub(crate) async fn receive_request(stream:&mut UnixStream,approved_script:&str)->io::Result<(RequestMeta,Vec<u8>)>{
    let (meta,body)=timeout(ADMISSION_TIMEOUT,read_frame::<RequestMeta>(stream)).await.map_err(|_|invalid("app frame receive timeout"))??;
    meta.validate()?;
    if meta.script!=approved_script{return Err(invalid("wrong app entrypoint"))}
    Ok((meta,body))
}
pub(crate) async fn send_response(stream:&mut UnixStream,meta:&ResponseMeta,body:&[u8])->io::Result<()>{
    if !(100..=599).contains(&meta.status)||meta.headers.len()>1024||meta.headers.iter().any(|(k,v)|axum::http::HeaderName::from_bytes(k.as_bytes()).is_err()||axum::http::HeaderValue::from_bytes(v).is_err()){return Err(invalid("invalid app response metadata"))}
    if meta.streaming&&!body.is_empty(){return Err(invalid("stream headers frame must not include body"))}
    write_frame(stream,meta,body).await
}
pub(crate) async fn receive_response(stream:&mut UnixStream)->io::Result<(ResponseMeta,Vec<u8>)>{
    let (meta,body)=read_frame::<ResponseMeta>(stream).await?;
    if !(100..=599).contains(&meta.status)||meta.headers.len()>1024||meta.headers.iter().any(|(k,v)|axum::http::HeaderName::from_bytes(k.as_bytes()).is_err()||axum::http::HeaderValue::from_bytes(v).is_err()){return Err(invalid("invalid app response metadata"))}
    if meta.streaming&&!body.is_empty(){return Err(invalid("stream headers frame must not include body"))}
    Ok((meta,body))
}
// The private channel must carry an explicit zero-length success frame.
// A disconnect or malformed/truncated frame is an interrupted HTTP body.
pub(crate) async fn write_stream_chunk(stream:&mut UnixStream,body:&[u8])->io::Result<()>{
    if body.len()>crate::isekai_stream::CHUNK{return Err(invalid("stream chunk exceeds bound"))}
    stream.write_u32(body.len() as u32).await?;stream.write_all(body).await
}
pub(crate) async fn read_stream_chunk(stream:&mut UnixStream)->io::Result<Option<Vec<u8>>>{
    let n=stream.read_u32().await? as usize;
    if n==0{return Ok(None)}
    if n>crate::isekai_stream::CHUNK{return Err(invalid("stream chunk exceeds bound"))}
    let mut b=vec![0;n];stream.read_exact(&mut b).await?;Ok(Some(b))
}
#[cfg(test)]
mod tests{
    use super::*;
    fn request(script:&str)->RequestMeta{RequestMeta{script:script.into(),method:"POST".into(),uri:"/api/check".into(),query:"".into(),content_type:"application/octet-stream".into(),cookie:"".into(),authorization:"".into(),vars:vec![("REQUEST_METHOD".into(),"POST".into())],proto_num:1001}}
    #[tokio::test]
    async fn exactly_one_private_request_and_binary_response(){
        let (p,c)=UnixDatagram::pair().unwrap();p.set_nonblocking(true).unwrap();
        let incoming=Incoming::new(c).unwrap();let mut client=connect(&p).unwrap();let mut worker=incoming.accept().await.unwrap();
        let req=request("/api/index.php");let bytes=[0,1,255,5];
        send_request(&mut client,&req,&bytes).await.unwrap();
        let (got,raw)=receive_request(&mut worker,"/api/index.php").await.unwrap();
        assert_eq!(got,req);assert_eq!(raw,bytes);
        let res=ResponseMeta{status:200,headers:vec![("x-test".into(),vec![255])],streaming:false};
        send_response(&mut worker,&res,b"ok").await.unwrap();
        let (got,body)=receive_response(&mut client).await.unwrap();
        assert_eq!(got,res);assert_eq!(body,b"ok");
    }
    #[tokio::test]
    async fn mismatched_script_and_oversized_frames_refused(){
        let (p,c)=UnixDatagram::pair().unwrap();p.set_nonblocking(true).unwrap();
        let incoming=Incoming::new(c).unwrap();let mut client=connect(&p).unwrap();let mut worker=incoming.accept().await.unwrap();
        send_request(&mut client,&request("/other.php"),b"bad").await.unwrap();
        assert!(receive_request(&mut worker,"/api/index.php").await.is_err());
        let mut client=connect(&p).unwrap();let mut worker=incoming.accept().await.unwrap();
        client.write_u32((MAX_META+1) as u32).await.unwrap();client.write_u32(0).await.unwrap();
        assert!(receive_request(&mut worker,"/api/index.php").await.is_err());
    }
}
