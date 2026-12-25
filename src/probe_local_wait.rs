//! Owner-local, bounded fd readiness. No PHP pointer or fd ownership crosses a
//! thread. Retain a CLOEXEC duplicate while suspended, validate generation and
//! ticket on cancellation, and remove the watch before resuming Zend.
use std::{os::fd::{AsRawFd,FromRawFd,OwnedFd},time::{Duration,Instant}};

const CAP:usize=32;
const INGRESS:u64=u64::MAX;
struct Watch { fd:OwnedFd, generation:u64, ticket:u64, deadline:Instant, events:i16, observed:Option<(i32,Instant)> }
pub(super) struct LocalWait { slots:[Option<Watch>;CAP], last:[u64;CAP], next:u64, cursor:usize, width:usize, live:u64, ready:u64, observed_age:Option<u64>, reactor:Option<OwnedFd>, ingress:i32 }
impl LocalWait {
    pub(super) fn new(width:usize)->Self{assert!((2..=CAP).contains(&width));Self{slots:std::array::from_fn(|_|None),last:[0;CAP],next:1,cursor:0,width,live:0,ready:0,observed_age:None,reactor:None,ingress:-1}}
    pub(super) fn reactor(width:usize,ingress:i32)->Self{
        let mut q=Self::new(width);
        let fd=unsafe{libc::epoll_create1(libc::EPOLL_CLOEXEC)};
        assert!(fd>=0,"epoll creation");
        q.reactor=Some(unsafe{OwnedFd::from_raw_fd(fd)});
        q.ingress=ingress;
        let mut event=libc::epoll_event{events:libc::EPOLLIN as u32,u64:INGRESS};
        assert_eq!(unsafe{libc::epoll_ctl(fd,libc::EPOLL_CTL_ADD,ingress,&mut event)},0);
        q
    }
    fn del(&self,fd:i32){
        if let Some(ep)=self.reactor.as_ref(){
            assert_eq!(unsafe{libc::epoll_ctl(ep.as_raw_fd(),libc::EPOLL_CTL_DEL,fd,std::ptr::null_mut())},0,"epoll remove");
        }
    }
    pub(super) fn submit(&mut self,id:usize,generation:u64,fd:i32,ms:u64,interest:i32)->u64{
        if id>=self.width||generation<=self.last[id]||self.slots[id].is_some()||ms==0||ms>30_000||!matches!(interest,1|2){return 0}
        let flags=unsafe{libc::fcntl(fd,libc::F_GETFL)};
        if flags<0||flags&libc::O_NONBLOCK==0{return 0}
        let dup=unsafe{libc::fcntl(fd,libc::F_DUPFD_CLOEXEC,0)};
        if dup<0{return 0}
        let fd=unsafe{OwnedFd::from_raw_fd(dup)};
        let ticket=self.next;self.next=self.next.checked_add(1).expect("readiness ticket exhaustion");
        if let Some(ep)=self.reactor.as_ref(){
            assert!(ticket<(u64::MAX>>5));
            let mut ev=libc::epoll_event{events:((if interest==1{libc::EPOLLIN}else{libc::EPOLLOUT})|libc::EPOLLONESHOT) as u32,u64:(ticket<<5)|id as u64};
            if unsafe{libc::epoll_ctl(ep.as_raw_fd(),libc::EPOLL_CTL_ADD,fd.as_raw_fd(),&mut ev)}!=0{return 0}
        }
        self.last[id]=generation;
        self.slots[id]=Some(Watch{fd,generation,ticket,deadline:Instant::now()+Duration::from_millis(ms),
            events:if interest==1{libc::POLLIN}else{libc::POLLOUT},observed:None});
        self.live|=1u64<<id;
        ticket
    }
    pub(super) fn cancel(&mut self,id:usize,generation:u64,ticket:u64)->bool{
        if !self.slots.get(id).and_then(Option::as_ref).is_some_and(|w|w.generation==generation&&w.ticket==ticket){return false}
        let w=self.slots[id].take().unwrap();self.del(w.fd.as_raw_fd());self.live&=!(1u64<<id);self.ready&=!(1u64<<id);true
    }
    pub(super) fn pending(&self)->usize{self.live.count_ones() as usize}
    // Age of the observation, not the unobservable kernel readiness instant.
    pub(super) fn observed_age_ns(&mut self)->Option<u64>{self.observed_age.take()}
    fn pop_ready(&mut self,now:Instant)->Option<(usize,u64,u64,i32)>{
        if self.ready==0{return None}
        // Round-robin among queued observations; retain the duplicate until
        // delivery. A canceled watch removes its observation atomically.
        let tail=self.ready&(!0u64<<self.cursor);
        let id=if tail!=0{tail.trailing_zeros()}else{self.ready.trailing_zeros()} as usize;
        let w=self.slots[id].take().expect("observed watch");
        self.del(w.fd.as_raw_fd());
        let (status,observed)=w.observed.expect("ready bit");
        let status=if status!=-1&&now>=w.deadline{0}else{status};
        self.observed_age=Some(now.saturating_duration_since(observed).as_nanos().min(u64::MAX as u128) as u64);
        self.ready&=!(1u64<<id);self.live&=!(1u64<<id);
        self.cursor=(id+1)%self.width;
        Some((id,w.generation,w.ticket,status))
    }
    pub(super) fn take(&mut self,limit:Duration)->Option<(usize,u64,u64,i32)>{
        self.observed_age=None;
        if self.live==0{return None}
        let now=Instant::now();
        if let Some(completion)=self.pop_ready(now){return Some(completion)}
        if self.reactor.is_some(){return self.take_reactor(limit,now)}
        let mut timeout=limit;
        let mut fds=[libc::pollfd{fd:-1,events:0,revents:0};CAP];
        let mut inspect=self.live;
        while inspect!=0{
            let id=inspect.trailing_zeros() as usize;inspect&=inspect-1;
            let w=self.slots[id].as_ref().expect("live bit");
            fds[id]=libc::pollfd{fd:w.fd.as_raw_fd(),events:w.events,revents:0};
            timeout=timeout.min(w.deadline.saturating_duration_since(now));
        }
        let ts=libc::timespec{tv_sec:timeout.as_secs() as _,tv_nsec:timeout.subsec_nanos() as _};
        // Do not pass unused trailing worlds into the kernel when only a
        // handful are waiting. All live descriptors remain in this poll.
        let nfds=(u64::BITS-self.live.leading_zeros()) as usize;
        debug_assert!(nfds>0&&nfds<=self.width);
        let n=unsafe{libc::ppoll(fds.as_mut_ptr(),nfds as _,&ts,std::ptr::null())};
        if n<0{
            if std::io::Error::last_os_error().raw_os_error()==Some(libc::EINTR){return None}
            panic!("owner readiness ppoll: {}",std::io::Error::last_os_error());
        }
        let now=Instant::now();
        // Retain every readiness observation from this poll, not only the
        // first. Subsequent resumes need no repeat syscall for ready siblings.
        let mut inspect=self.live;
        while inspect!=0{
            let id=inspect.trailing_zeros() as usize;inspect&=inspect-1;
            let w=self.slots[id].as_mut().expect("live bit");
            let r=fds[id].revents;
            let status=if r&libc::POLLNVAL!=0{-1}
                else if now>=w.deadline{0}
                else if r&(w.events|libc::POLLERR|libc::POLLHUP)!=0{1}
                else{continue};
            w.observed=Some((status,now));self.ready|=1u64<<id;
        }
        self.pop_ready(now)
    }
    fn take_reactor(&mut self,limit:Duration,now:Instant)->Option<(usize,u64,u64,i32)>{
        let mut timeout=limit;
        for w in self.slots.iter().flatten(){timeout=timeout.min(w.deadline.saturating_duration_since(now));}
        let ms=timeout.as_nanos().div_ceil(1_000_000).min(i32::MAX as u128) as i32;
        let mut events=[libc::epoll_event{events:0,u64:0};CAP+1];
        let n=unsafe{libc::epoll_wait(self.reactor.as_ref().unwrap().as_raw_fd(),events.as_mut_ptr(),events.len() as i32,ms)};
        if n<0{
            if std::io::Error::last_os_error().raw_os_error()==Some(libc::EINTR){return None}
            panic!("epoll wait: {}",std::io::Error::last_os_error());
        }
        let now=Instant::now();
        for event in &events[..n as usize]{
            let key=event.u64;
            if key==INGRESS{
                let mut value=0u64;
                loop{
                    let n=unsafe{libc::read(self.ingress,(&mut value as *mut u64).cast(),8)};
                    if n==8{break}
                    let e=std::io::Error::last_os_error();
                    if e.kind()==std::io::ErrorKind::Interrupted{continue}
                    if e.kind()==std::io::ErrorKind::WouldBlock{break}
                    panic!("ingress eventfd: {e}");
                }
                continue
            }
            let id=(key&31) as usize;
            if let Some(w)=self.slots[id].as_mut().filter(|w|w.ticket==key>>5){
                let status=if now>=w.deadline{0}else{1};
                w.observed=Some((status,now));self.ready|=1u64<<id;
            }
        }
        let mut inspect=self.live&!self.ready;
        while inspect!=0{
            let id=inspect.trailing_zeros() as usize;inspect&=inspect-1;
            let w=self.slots[id].as_mut().unwrap();
            if now>=w.deadline{w.observed=Some((0,now));self.ready|=1u64<<id;}
        }
        self.pop_ready(now)
    }

}
#[cfg(test)]
mod tests{
    use super::*;
    use std::{io::Write,os::unix::net::UnixStream};
    #[test]fn batch_observations_cancel_and_deadline(){
        let(a,mut b)=UnixStream::pair().unwrap();a.set_nonblocking(true).unwrap();
        let(c,mut d)=UnixStream::pair().unwrap();c.set_nonblocking(true).unwrap();
        let(e,mut f)=UnixStream::pair().unwrap();e.set_nonblocking(true).unwrap();
        let mut q=LocalWait::new(32);
        let t0=q.submit(0,1,a.as_raw_fd(),100,1);
        let t1=q.submit(1,1,c.as_raw_fd(),100,1);
        let t2=q.submit(31,1,e.as_raw_fd(),100,1);
        b.write_all(b"x").unwrap();d.write_all(b"x").unwrap();f.write_all(b"x").unwrap();
        assert_eq!(q.take(Duration::ZERO),Some((0,1,t0,1)));
        assert!(q.cancel(1,1,t1));
        assert_eq!(q.take(Duration::ZERO),Some((31,1,t2,1)));
        assert!(q.observed_age_ns().is_some());
        assert_eq!(q.pending(),0);
    }
    #[test]fn reactor_ingress_and_cancelled_ticket(){
        let hub=crate::probe_wake::WakeHub::new(1).unwrap();
        let(a,mut b)=UnixStream::pair().unwrap();a.set_nonblocking(true).unwrap();
        let mut q=LocalWait::reactor(32,hub.fd(0));
        let old=q.submit(0,1,a.as_raw_fd(),100,1);assert!(q.cancel(0,1,old));
        let t=q.submit(0,2,a.as_raw_fd(),100,1);
        hub.arm(0);hub.notify();assert_eq!(q.take(Duration::from_millis(20)),None);
        b.write_all(b"x").unwrap();assert_eq!(q.take(Duration::ZERO),Some((0,2,t,1)));
        let(c,_d)=UnixStream::pair().unwrap();c.set_nonblocking(true).unwrap();
        let t=q.submit(31,1,c.as_raw_fd(),2,1);
        assert_eq!(q.take(Duration::from_millis(20)),Some((31,1,t,0)));
        assert_eq!(q.pending(),0);
    }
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
