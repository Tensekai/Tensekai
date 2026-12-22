//! Per-owner ingress notification. The existing bounded MPMC channel is the
//! stealable queue: only unstarted jobs move to another owner, never Zend.
use std::{os::fd::{AsRawFd,FromRawFd,OwnedFd},sync::atomic::{AtomicU64,AtomicUsize,Ordering}};
pub(crate) struct WakeHub{fds:Vec<OwnedFd>,armed:AtomicU64,cursor:AtomicUsize}
impl WakeHub{
    pub(crate) fn new(owners:usize)->std::io::Result<Self>{
        assert!((1..=8).contains(&owners));
        let mut fds=Vec::with_capacity(owners);
        for _ in 0..owners{
            let fd=unsafe{libc::eventfd(0,libc::EFD_CLOEXEC|libc::EFD_NONBLOCK)};
            if fd<0{return Err(std::io::Error::last_os_error())}
            fds.push(unsafe{OwnedFd::from_raw_fd(fd)});
        }
        Ok(Self{fds,armed:AtomicU64::new(0),cursor:AtomicUsize::new(0)})
    }
    pub(crate) fn fd(&self,owner:usize)->i32{self.fds[owner].as_raw_fd()}
    pub(crate) fn arm(&self,owner:usize){self.armed.fetch_or(1<<owner,Ordering::SeqCst);}
    pub(crate) fn disarm(&self,owner:usize){self.armed.fetch_and(!(1<<owner),Ordering::SeqCst);}
    pub(crate) fn notify(&self){
        // One parked owner per incoming job, round-robin. If nobody is
        // armed, a subsequent park must recheck the MPMC queue.
        let mut mask=self.armed.load(Ordering::SeqCst);
        if mask==0{return}
        let start=self.cursor.fetch_add(1,Ordering::Relaxed)%self.fds.len();
        loop{
            if mask==0{return}
            let high=mask&(!0u64<<start);
            let owner=if high!=0{high.trailing_zeros()}else{mask.trailing_zeros()} as usize;
            match self.armed.compare_exchange_weak(mask,mask&!(1<<owner),Ordering::SeqCst,Ordering::SeqCst){
                Ok(_)=>{let one=1u64;loop{
                    let n=unsafe{libc::write(self.fd(owner),(&one as *const u64).cast(),8)};
                    if n==8{return}
                    match std::io::Error::last_os_error().kind(){
                        std::io::ErrorKind::Interrupted=>continue,
                        std::io::ErrorKind::WouldBlock=>return,
                        _=>std::process::abort()
                    }
                }},
                Err(v)=>mask=v
            }
        }
    }
}
#[cfg(test)]
mod tests{
    use super::*;
    #[test]fn one_ingress_wake_per_armed_owner(){
        let hub=WakeHub::new(2).unwrap();
        hub.arm(0);hub.arm(1);hub.notify();
        let mut f=[libc::pollfd{fd:hub.fd(0),events:libc::POLLIN,revents:0},libc::pollfd{fd:hub.fd(1),events:libc::POLLIN,revents:0}];
        assert_eq!(unsafe{libc::poll(f.as_mut_ptr(),2,0)},1);
        hub.notify();assert_eq!(unsafe{libc::poll(f.as_mut_ptr(),2,0)},2);
        assert_eq!(hub.armed.load(Ordering::SeqCst),0);
    }
}
