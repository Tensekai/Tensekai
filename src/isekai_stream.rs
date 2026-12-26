//! Bounded cooperative transport for explicitly declared Isekai streaming.
//! The PHP owner never blocks on a Tokio channel. Only C may suspend its
//! active Zend Fiber; Rust returns WouldBlock plus a readiness descriptor.
use bytes::Bytes;
use std::{io,os::fd::{AsRawFd,FromRawFd,OwnedFd},sync::{Arc,atomic::{AtomicU8,Ordering}}};
use tokio::sync::{mpsc,OwnedSemaphorePermit};
pub(crate) const CHUNK:usize=64*1024;
const QUEUE:usize=8;
pub(crate) const MAX_TOTAL:usize=256*1024*1024;
/// In-process response marker, never derived from an HTTP header.
#[derive(Clone)]
pub(crate) struct LiveStream;
const PENDING:u8=0;const COMPLETE:u8=1;const FAILED:u8=2;
struct Signal(OwnedFd);
impl Signal{
    fn new()->io::Result<Self>{
        let fd=unsafe{libc::eventfd(0,libc::EFD_CLOEXEC|libc::EFD_NONBLOCK)};
        if fd<0{Err(io::Error::last_os_error())}else{Ok(Self(unsafe{OwnedFd::from_raw_fd(fd)}))}
    }
    fn notify(&self){
        let n=1u64.to_ne_bytes();
        loop{
            let count=unsafe{libc::write(self.0.as_raw_fd(),n.as_ptr().cast(),n.len())};
            if count==8{return}
            if count<0&&io::Error::last_os_error().raw_os_error()==Some(libc::EINTR){continue}
            return // EAGAIN means the fd is already signalled.
        }
    }
    fn clear(&self){
        let mut n=0u64;
        loop {
            let count=unsafe{libc::read(self.0.as_raw_fd(),(&mut n as *mut u64).cast(),8)};
            if count==8 {continue}
            if count<0&&io::Error::last_os_error().raw_os_error()==Some(libc::EINTR){continue}
            return
        }
    }
}
struct AdmittedChunk{data:Vec<u8>,_permit:Arc<OwnedSemaphorePermit>}
impl AsRef<[u8]> for AdmittedChunk{fn as_ref(&self)->&[u8]{&self.data}}
pub(crate) fn admitted_bytes(data:Vec<u8>,permit:Arc<OwnedSemaphorePermit>)->Bytes{Bytes::from_owner(AdmittedChunk{data,_permit:permit})}
#[derive(Debug,PartialEq,Eq)]
pub(crate) enum Write{Accepted(usize),WouldBlock,Closed}
pub(crate) struct Writer{
    tx:Option<mpsc::Sender<Bytes>>,signal:Arc<Signal>,outcome:Arc<AtomicU8>,
    permit:Arc<OwnedSemaphorePermit>,sent:usize,
}
pub(crate) struct Reader{
    rx:mpsc::Receiver<Bytes>,signal:Arc<Signal>,outcome:Arc<AtomicU8>,
    _permit:Arc<OwnedSemaphorePermit>,
}
pub(crate) fn pipe(permit:Arc<OwnedSemaphorePermit>)->io::Result<(Writer,Reader)>{
    let signal=Arc::new(Signal::new()?);
    let outcome=Arc::new(AtomicU8::new(PENDING));let(tx,rx)=mpsc::channel(QUEUE);
    Ok((Writer{tx:Some(tx),signal:signal.clone(),outcome:outcome.clone(),permit:permit.clone(),sent:0},
        Reader{rx,signal,outcome,_permit:permit}))
}
impl Writer{
    pub(crate) fn fd(&self)->i32{self.signal.0.as_raw_fd()}
    pub(crate) fn closed(&self)->bool{self.tx.as_ref().is_none_or(mpsc::Sender::is_closed)}
    pub(crate) fn write(&mut self,data:&[u8])->Write{
        let Some(tx)=self.tx.as_ref() else{return Write::Closed};
        if data.is_empty(){return if tx.is_closed(){Write::Closed}else{Write::Accepted(0)}}
        let n=data.len().min(CHUNK);
        if self.sent.checked_add(n).is_none_or(|x|x>MAX_TOTAL){return Write::Closed}
        // Drain stale notifications first, then check capacity. A consumer
        // dequeue/drop after this point signals a fresh readiness event.
        self.signal.clear();
        match tx.try_reserve(){
            Ok(slot)=>{slot.send(Bytes::from_owner(AdmittedChunk{data:data[..n].to_vec(),_permit:self.permit.clone()}));self.sent+=n;Write::Accepted(n)}
            Err(mpsc::error::TrySendError::Full(()))=>Write::WouldBlock,
            Err(mpsc::error::TrySendError::Closed(()))=>Write::Closed,
        }
    }
    pub(crate) fn finish(&mut self,success:bool){
        if self.tx.is_none(){return}
        self.outcome.store(if success{COMPLETE}else{FAILED},Ordering::Release);
        self.tx.take();
    }
}
impl Drop for Writer{fn drop(&mut self){self.finish(false)}}
impl Reader{
    pub(crate) async fn next(&mut self)->io::Result<Option<Bytes>>{
        match self.rx.recv().await{
            Some(b)=>{self.signal.notify();Ok(Some(b))}
            None if self.outcome.load(Ordering::Acquire)==COMPLETE=>Ok(None),
            None=>Err(io::Error::other("Isekai stream interrupted before restore")),
        }
    }
}
impl Drop for Reader{fn drop(&mut self){self.rx.close();self.signal.notify();}}

#[cfg(test)]
mod tests{
    use super::*;
    use tokio::sync::Semaphore;
    fn ready(fd:i32)->bool{
        let mut p=libc::pollfd{fd,events:libc::POLLIN,revents:0};
        unsafe{libc::poll(&mut p,1,0)==1&&p.revents&libc::POLLIN!=0}
    }
    #[tokio::test]
    async fn bounded_backpressure_and_admission_until_last_chunk(){
        let sem=Arc::new(Semaphore::new(1));
        let permit=Arc::new(sem.clone().try_acquire_owned().unwrap());
        let(mut writer,mut reader)=pipe(permit).unwrap();
        for _ in 0..QUEUE{assert_eq!(writer.write(b"one"),Write::Accepted(3))}
        assert_eq!(writer.write(b"two"),Write::WouldBlock);
        assert!(!ready(writer.fd()));
        let retained=reader.next().await.unwrap().unwrap();
        assert!(ready(writer.fd()));
        assert_eq!(writer.write(b"two"),Write::Accepted(3));
        writer.finish(true);
        for _ in 0..QUEUE{assert!(reader.next().await.unwrap().is_some())}
        assert!(reader.next().await.unwrap().is_none());
        drop(writer);drop(reader);
        assert!(sem.clone().try_acquire_owned().is_err());
        assert_eq!(&retained[..],b"one");
        drop(retained);assert!(sem.try_acquire_owned().is_ok());
    }
    #[tokio::test]
    async fn disconnect_notifies_waiting_owner_and_failure_is_not_eof(){
        let sem=Arc::new(Semaphore::new(2));
        let(mut writer,reader)=pipe(Arc::new(sem.clone().try_acquire_owned().unwrap())).unwrap();
        for _ in 0..QUEUE{assert_eq!(writer.write(b"x"),Write::Accepted(1))}
        assert_eq!(writer.write(b"y"),Write::WouldBlock);
        drop(reader);assert!(ready(writer.fd()));assert!(writer.closed());assert_eq!(writer.write(b"z"),Write::Closed);
        assert!(sem.clone().try_acquire_owned().is_ok());
        let(mut writer,mut reader)=pipe(Arc::new(sem.try_acquire_owned().unwrap())).unwrap();
        writer.write(b"x");writer.finish(false);assert_eq!(&reader.next().await.unwrap().unwrap()[..],b"x");
        assert!(reader.next().await.is_err());
    }
}
