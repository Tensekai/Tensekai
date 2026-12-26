//! Explicit PHP flush streaming. Only the executing PHP worker owns StreamState.
// FFI borrows it synchronously, never across a spawned task or a Zend bailout.
use super::{Reply, response_headers};
use axum::{body::{Body,Bytes},http::StatusCode};
use std::{ffi::c_void,io,panic::{catch_unwind,AssertUnwindSafe},sync::{Arc,atomic::{AtomicBool,Ordering}},time::{Duration,Instant}};
use tokio::{runtime::Handle,sync::{mpsc,oneshot,OwnedSemaphorePermit}};

// Hyper can retain/clone/slice a chunk after the body stream reaches EOF.
 // Keep the same request admission until the last chunk owner is released.
struct AdmittedChunk { data:Vec<u8>, _admission:Arc<OwnedSemaphorePermit> }
impl AsRef<[u8]> for AdmittedChunk {fn as_ref(&self)->&[u8]{&self.data}}
fn admitted_chunk(chunk:&[u8],admission:Arc<OwnedSemaphorePermit>)->Bytes{
    Bytes::from_owner(AdmittedChunk{data:chunk.to_vec(),_admission:admission})
}

const CHUNK:usize=64*1024;
const QUEUE:usize=8;
const MAX_TOTAL:usize=256*1024*1024;
const SEND_TIMEOUT:Duration=Duration::from_secs(5);
const IDLE_TIMEOUT:Duration=Duration::from_secs(60);
const MAX_DURATION:Duration=Duration::from_secs(120);

pub struct State{
    pub reply:Option<oneshot::Sender<Reply>>,
    sender:Option<mpsc::Sender<Bytes>>,
    failed:Option<Arc<AtomicBool>>,
    admission:Arc<OwnedSemaphorePermit>,
    runtime:Handle,
    started:Option<Instant>,
    bytes:usize,
}
impl State{
    pub fn new(reply:oneshot::Sender<Reply>,admission:Arc<OwnedSemaphorePermit>,runtime:Handle)->Self{
        Self{reply:Some(reply),sender:None,failed:None,admission,runtime,started:None,bytes:0}
    }
    pub fn committed(&self)->bool{self.started.is_some()}
    pub fn finish(&mut self,failed:bool){
        if failed{if let Some(flag)=&self.failed{flag.store(true,Ordering::Release)}}
        self.sender.take();
    }
    fn start(&mut self,status:i32,headers:&[u8])->bool{
        let Some(reply)=self.reply.take() else{return false};
        let code=StatusCode::from_u16(status as u16).unwrap_or(StatusCode::INTERNAL_SERVER_ERROR);
        let (tx,rx)=mpsc::channel::<Bytes>(QUEUE);
        let failed=Arc::new(AtomicBool::new(false));
        let body=futures_util::stream::unfold((rx,self.admission.clone(),failed.clone(),false),|(mut rx,permit,flag,done)|async move{
            if done{return None}
            match tokio::time::timeout(IDLE_TIMEOUT,rx.recv()).await{
                Ok(Some(b))=>Some((Ok::<_,io::Error>(b),(rx,permit,flag,false))),
                Ok(None) if !flag.load(Ordering::Acquire)=>None,
                _=>Some((Err(io::Error::other("PHP stream interrupted")),(rx,permit,flag,true))),
            }
        });
        let mut response=response_headers(code,headers,Body::from_stream(body));
        // A flush cannot authorize an internal delivery before execution completes.
        if response.extensions_mut().remove::<crate::private_delivery::Directive>().is_some(){
            let _=reply.send(crate::private_delivery::reject(StatusCode::BAD_GATEWAY));return false
        }
        if reply.send(response).is_err(){return false}
        self.started=Some(Instant::now());self.sender=Some(tx);self.failed=Some(failed);
        true
    }
    fn write(&mut self,bytes:&[u8])->bool{
        let Some(started)=self.started else{return false};
        let Some(tx)=self.sender.as_ref() else{return false};
        if self.bytes.checked_add(bytes.len()).is_none_or(|n|n>MAX_TOTAL)||started.elapsed()>MAX_DURATION{return false}
        for chunk in bytes.chunks(CHUNK){
            let b=admitted_chunk(chunk,self.admission.clone());
            let remaining=MAX_DURATION.saturating_sub(started.elapsed());
            if remaining.is_zero(){return false}
            let result=self.runtime.block_on(async{tokio::time::timeout(SEND_TIMEOUT.min(remaining),tx.send(b)).await});
            if !matches!(result,Ok(Ok(()))){return false}
        }
        self.bytes+=bytes.len();
        true
    }
}
fn slice<'a>(p:*const u8,len:usize)->&'a [u8]{
    if len==0{&[]}else{unsafe{std::slice::from_raw_parts(p,len)}}
}
// C guarantees pointer validity for this synchronous call. No unwinding through C.
#[no_mangle]
pub extern "C" fn pr_stream_start(state:*mut c_void,status:i32,headers:*const u8,len:usize)->i32{
    if state.is_null()||len>64*1024|| (len!=0&&headers.is_null()){return 0}
    let state=unsafe{&mut *state.cast::<State>()};
    i32::from(catch_unwind(AssertUnwindSafe(||state.start(status,slice(headers,len)))).unwrap_or(false))
}
#[no_mangle]
pub extern "C" fn pr_stream_write(state:*mut c_void,data:*const u8,len:usize)->i32{
    if state.is_null()||(len!=0&&data.is_null()){return 0}
    let state=unsafe{&mut *state.cast::<State>()};
    i32::from(catch_unwind(AssertUnwindSafe(||state.write(slice(data,len)))).unwrap_or(false))
}


#[cfg(test)]
mod tests{
    use super::*;
    use tokio::sync::Semaphore;
    #[test]
    fn streamed_chunk_retains_admission_after_worker_and_stream_drop(){
        let sem=Arc::new(Semaphore::new(1));
        let permit=Arc::new(sem.clone().try_acquire_owned().unwrap());
        let first=admitted_chunk(b"first",permit.clone());
        let second=admitted_chunk(b"second",permit.clone());
        let slice=second.slice(1..);
        let clone=slice.clone();
        drop(permit);
        drop(first);
        drop(second);
        drop(slice);
        assert_eq!(&clone[..],b"econd");
        assert!(sem.clone().try_acquire_owned().is_err());
        drop(clone);
        assert!(sem.try_acquire_owned().is_ok());
    }
}

// The buffered owner writes to a bounded nonblocking socket pair. The
// HTTP body owns the receiving end; dropping it wakes/invalidates the writer.
// Only copied bytes cross threads and the Zend owner never blocks in Rust.
#[cfg(feature="probe-owner-integration")]
pub mod cooperative {
    use super::*;
    use std::os::{fd::AsRawFd,unix::net::UnixStream};
    use tokio::io::AsyncReadExt;

    pub struct Stream {
        pub reply:Option<oneshot::Sender<Reply>>,
        admission:Arc<OwnedSemaphorePermit>,
        writer:Option<UnixStream>,
        failed:Option<Arc<AtomicBool>>,
        started:Option<Instant>,
        bytes:usize,
        allow_body:bool,
    }
    impl Stream {
        pub fn new(reply:oneshot::Sender<Reply>,admission:Arc<OwnedSemaphorePermit>,allow_body:bool)->Self {
            Self{reply:Some(reply),admission,writer:None,failed:None,started:None,bytes:0,allow_body}
        }
        pub fn committed(&self)->bool {self.started.is_some()}
        pub fn closed(&self)->bool {
            if let Some(writer)=&self.writer {
                let mut p=libc::pollfd{fd:writer.as_raw_fd(),events:0,revents:0};
                return self.failed.as_ref().is_some_and(|flag|flag.load(Ordering::Acquire)) ||
                    (unsafe{libc::poll(&mut p,1,0)}>0 && p.revents&(libc::POLLHUP|libc::POLLERR|libc::POLLNVAL)!=0)
            }
            self.reply.as_ref().is_none_or(|r|r.is_closed())
        }
        pub fn finish(&mut self,failed:bool) {
            if failed{if let Some(flag)=&self.failed{flag.store(true,Ordering::Release);}}
            self.writer.take();
        }
        fn start(&mut self,status:i32,headers:&[u8])->i32 {
            if self.committed()||!self.allow_body{return -1}
            let Ok(code)=StatusCode::from_u16(status as u16) else{return -1};
            if code.is_informational()||matches!(status,204|205|304){return -1}
            for line in headers.split(|b|*b==b'\n').filter(|line|!line.is_empty()){
                let Some(colon)=line.iter().position(|b|*b==b':') else{return -1};
                if axum::http::HeaderName::from_bytes(&line[..colon]).is_err()||
                    axum::http::HeaderValue::from_bytes(&line[colon+1..]).is_err(){return -1}
            }
            let Ok((writer,reader))=UnixStream::pair() else{return -1};
            if writer.set_nonblocking(true).is_err()||reader.set_nonblocking(true).is_err(){return -1}
            let size:i32=CHUNK as i32;
            if unsafe{libc::setsockopt(writer.as_raw_fd(),libc::SOL_SOCKET,libc::SO_SNDBUF,(&size as *const i32).cast(),std::mem::size_of_val(&size) as _)}!=0{return -1}
            let failed=Arc::new(AtomicBool::new(false));
            self.failed=Some(failed.clone());
            let body=futures_util::stream::unfold((Some(reader),None::<tokio::net::UnixStream>,self.admission.clone(),failed,false),|(mut raw,mut socket,permit,flag,done)|async move{
                if done{return None}
                let result=async{
                    if let Some(raw)=raw.take(){socket=Some(tokio::net::UnixStream::from_std(raw)?);}
                    let mut buf=vec![0;CHUNK];
                    let n=socket.as_mut().unwrap().read(&mut buf).await?;
                    buf.truncate(n);
                    Ok::<_,io::Error>(buf)
                };
                match tokio::time::timeout(IDLE_TIMEOUT,result).await{
                    Ok(Ok(buf)) if !buf.is_empty()=>Some((Ok(Bytes::from_owner(AdmittedChunk{data:buf,_admission:permit.clone()})),(raw,socket,permit,flag,false))),
                    Ok(Ok(_)) if !flag.load(Ordering::Acquire)=>None,
                    _=>{flag.store(true,Ordering::Release);Some((Err(io::Error::other("PHP stream interrupted")),(None,None,permit,flag,true)))}
                }
            });
            let mut response=response_headers(code,headers,Body::from_stream(body));
            if response.extensions_mut().remove::<crate::private_delivery::Directive>().is_some(){return -1}
            response.headers_mut().remove(axum::http::header::CONTENT_LENGTH);
            let Some(reply)=self.reply.take() else{return -1};
            if reply.send(response).is_err(){return -1}
            let fd=writer.as_raw_fd();
            self.started=Some(Instant::now());self.writer=Some(writer);
            fd
        }
    }
    #[no_mangle]
    pub extern "C" fn pr_snapshot_stream_start(state:*mut c_void,status:i32,headers:*const u8,len:usize)->i32 {
        if state.is_null()||len>64*1024||(len!=0&&headers.is_null()){return -1}
        let state=unsafe{&mut *state.cast::<Stream>()};
        catch_unwind(AssertUnwindSafe(||state.start(status,slice(headers,len)))).unwrap_or(-1)
    }
    #[no_mangle]
    pub extern "C" fn pr_snapshot_stream_budget(state:*mut c_void,len:usize)->i32 {
        let state=unsafe{&mut *state.cast::<Stream>()};
        if state.closed()||state.started.is_none_or(|t|t.elapsed()>=MAX_DURATION)||
            state.bytes.checked_add(len).is_none_or(|n|n>MAX_TOTAL){return 0}
        state.bytes+=len;1
    }
    #[no_mangle]
    pub extern "C" fn pr_snapshot_stream_fail(state:*mut c_void) {
        if let Some(flag)=&unsafe{&mut *state.cast::<Stream>()}.failed{flag.store(true,Ordering::Release);}
    }
}
