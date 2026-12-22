//! Owner-local, bounded fd readiness. No PHP pointer or fd ownership crosses a
//! thread. Retain a CLOEXEC duplicate while suspended, validate generation and
//! ticket on cancellation, and remove the watch before resuming Zend.
use std::{os::fd::{AsRawFd,FromRawFd,OwnedFd},time::{Duration,Instant}};

const CAP:usize=32;
struct Watch { fd:OwnedFd, generation:u64, ticket:u64, deadline:Instant, events:i16 }
pub(super) struct LocalWait { slots:[Option<Watch>;CAP], last:[u64;CAP], next:u64, cursor:usize, width:usize }
impl LocalWait {
    pub(super) fn new(width:usize)->Self{assert!((2..=CAP).contains(&width));Self{slots:std::array::from_fn(|_|None),last:[0;CAP],next:1,cursor:0,width}}
    pub(super) fn submit(&mut self,id:usize,generation:u64,fd:i32,ms:u64,interest:i32)->u64{
        if id>=self.width||generation<=self.last[id]||self.slots[id].is_some()||ms==0||ms>30_000||!matches!(interest,1|2){return 0}
        let flags=unsafe{libc::fcntl(fd,libc::F_GETFL)};
        if flags<0||flags&libc::O_NONBLOCK==0{return 0}
        let dup=unsafe{libc::fcntl(fd,libc::F_DUPFD_CLOEXEC,0)};
        if dup<0{return 0}
        let fd=unsafe{OwnedFd::from_raw_fd(dup)};
        let ticket=self.next;self.next=self.next.checked_add(1).expect("readiness ticket exhaustion");
        self.last[id]=generation;
        self.slots[id]=Some(Watch{fd,generation,ticket,deadline:Instant::now()+Duration::from_millis(ms),
            events:if interest==1{libc::POLLIN}else{libc::POLLOUT}});
        ticket
    }
    pub(super) fn cancel(&mut self,id:usize,generation:u64,ticket:u64)->bool{
        if !self.slots.get(id).and_then(Option::as_ref).is_some_and(|w|w.generation==generation&&w.ticket==ticket){return false}
        self.slots[id].take();true
    }
    pub(super) fn pending(&self)->usize{self.slots.iter().filter(|w|w.is_some()).count()}
    pub(super) fn take(&mut self,limit:Duration)->Option<(usize,u64,u64,i32)>{
        if self.pending()==0{return None}
        let now=Instant::now();
        let mut timeout=limit;
        let mut fds=[libc::pollfd{fd:-1,events:0,revents:0};CAP];
        for(id,w)in self.slots.iter().enumerate(){if let Some(w)=w{
            fds[id]=libc::pollfd{fd:w.fd.as_raw_fd(),events:w.events,revents:0};
            timeout=timeout.min(w.deadline.saturating_duration_since(now));
        }}
        let ts=libc::timespec{tv_sec:timeout.as_secs() as _,tv_nsec:timeout.subsec_nanos() as _};
        // ppoll supports sub-millisecond sleeps without spin or rounding. Each
        // owner has at most four descriptors, so a fixed stack array suffices.
        let n=unsafe{libc::ppoll(fds.as_mut_ptr(),self.width as _,&ts,std::ptr::null())};
        if n<0{
            if std::io::Error::last_os_error().raw_os_error()==Some(libc::EINTR){return None}
            panic!("owner readiness ppoll: {}",std::io::Error::last_os_error());
        }
        let now=Instant::now();
        for offset in 0..self.width{
            let id=(self.cursor+offset)%self.width;
            let Some(w)=self.slots[id].as_ref()else{continue};
            let r=fds[id].revents;
            // HUP/ERR wake the original driver to observe EOF/error; invalid
            // descriptor fails closed. Deadline is never reset on polling.
            let status=if r&libc::POLLNVAL!=0{-1}
                else if now>=w.deadline{0}
                else if r&(w.events|libc::POLLERR|libc::POLLHUP)!=0{1}
                else{continue};
            let w=self.slots[id].take().unwrap();self.cursor=(id+1)%self.width;
            return Some((id,w.generation,w.ticket,status))
        }
        None
    }
}
#[cfg(test)]
mod tests{
    use super::*;
    use std::{io::Write,os::unix::net::UnixStream};
    #[test]fn readiness_deadline_cancel_generation(){
        let(a,mut b)=UnixStream::pair().unwrap();a.set_nonblocking(true).unwrap();
        let mut q=LocalWait::new(4);let fd=a.as_raw_fd();
        let t=q.submit(0,1,fd,100,1);assert_ne!(t,0);
        assert_eq!(q.submit(0,2,fd,100,1),0);
        assert!(!q.cancel(0,2,t));assert!(q.cancel(0,1,t));
        assert_eq!(q.submit(0,1,fd,100,1),0);
        let t=q.submit(0,2,fd,2,1);assert_eq!(q.take(Duration::from_millis(20)),Some((0,2,t,0)));
        let t=q.submit(0,3,fd,100,1);b.write_all(b"x").unwrap();
        assert_eq!(q.take(Duration::ZERO),Some((0,3,t,1)));
        assert_eq!(q.pending(),0);
    }
}
