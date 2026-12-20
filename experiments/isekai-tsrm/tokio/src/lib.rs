//! Disposable slot-aware counterpart of src/isekai_io.rs's single-scope broker.
//! Only scalar completion tickets cross threads; no PHP or Zend callbacks.
//! FFI entry points are restricted to the owning C driver thread.
use std::{
    cell::RefCell, collections::HashMap, os::fd::{FromRawFd, OwnedFd},
    sync::mpsc, time::{Duration,Instant},
};
use tokio::{io::{unix::AsyncFd,Interest}, runtime::Runtime, task::JoinHandle};
const CAP: usize = 32;
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct Completion { slot: usize, generation: u64, ticket: u64, status: i32, ready_at: Option<Instant> }
struct Pending { generation: u64, ticket: u64, task: JoinHandle<()> }
struct Broker {
    rt: Runtime,
    tx: mpsc::Sender<Completion>,
    rx: mpsc::Receiver<Completion>,
    active: HashMap<usize, Pending>,
    generation: [u64; CAP],
    next: u64,
    profile: bool,
    last_ready: Option<Instant>,
}
impl Broker {
    fn new() -> Option<Self> {
        let rt = tokio::runtime::Builder::new_multi_thread().worker_threads(2).enable_all().build().ok()?;
        let (tx, rx) = mpsc::channel();
        Some(Self { rt, tx, rx, active: HashMap::new(), generation: [0; CAP], next: 1, profile: std::env::var("SAKER_ISEKAI_PHASE_PROFILE").as_deref()==Ok("1"), last_ready:None })
    }
    fn submit(&mut self, slot: usize, generation: u64, fd: i32, ms: u64, interest: i32) -> Option<u64> {
        if slot >= CAP || generation <= self.generation[slot] || self.active.contains_key(&slot)
            || ms == 0 || ms > 30_000 || !matches!(interest,1|2) { return None; }
        // Unlike the existing stream-only broker this gate accepts nonblocking
        // timerfd descriptors from trusted C; duplicate before handing to Tokio.
        let flags = unsafe { libc::fcntl(fd, libc::F_GETFL) };
        if flags < 0 || flags & libc::O_NONBLOCK == 0 { return None; }
        let dup = unsafe { libc::fcntl(fd, libc::F_DUPFD_CLOEXEC, 0) };
        if dup < 0 { return None; }
        let fd = unsafe { OwnedFd::from_raw_fd(dup) };
        let ticket = self.next;
        self.next = self.next.checked_add(1)?;
        self.generation[slot] = generation;
        let tx = self.tx.clone();
        let profile = self.profile;
        let task = self.rt.spawn(async move {
            let status = match AsyncFd::with_interest(fd,if interest==1{Interest::READABLE}else{Interest::WRITABLE}) {
                Ok(watch) => match tokio::time::timeout(Duration::from_millis(ms), async {
                    if interest==1{watch.readable().await.map(|_|())}else{watch.writable().await.map(|_|())}
                }).await {
                    Ok(Ok(_)) => 1, Ok(Err(_)) => -1, Err(_) => 0,
                },
                Err(_) => -1,
            };
            let _ = tx.send(Completion { slot, generation, ticket, status, ready_at:profile.then(Instant::now) });
        });
        self.active.insert(slot, Pending { generation, ticket, task });
        Some(ticket)
    }
    fn cancel(&mut self, slot: usize, generation: u64, ticket: u64) -> bool {
        if !self.active.get(&slot).is_some_and(|p| p.generation == generation && p.ticket == ticket) { return false; }
        let p = self.active.remove(&slot).unwrap();
        p.task.abort();
        let _ = self.rt.block_on(p.task);
        // At most CAP cancellations may accumulate between calls. Remove
        // stale completion(s) without discarding any live completion.
        self.purge_stale();
        true
    }
    fn purge_stale(&mut self) {
        // The sender is unbounded but there is at most one completion per
        // active task plus one just-cancelled task; requeue only live items.
        let live: Vec<_> = self.rx.try_iter().filter(|c| self.active.get(&c.slot)
            .is_some_and(|p| p.generation == c.generation && p.ticket == c.ticket)).collect();
        for c in live { let _ = self.tx.send(c); }
    }
    fn take(&mut self, ms: u64) -> Option<Completion> {
        if self.active.is_empty() || ms > 10_000 { return None; }
        let deadline = std::time::Instant::now() + Duration::from_millis(ms);
        loop {
            // Zero timeout is a true non-blocking poll; never drop a live ticket.
            let c = if ms == 0 { self.rx.try_recv().ok()? } else {
                self.rx.recv_timeout(deadline.saturating_duration_since(std::time::Instant::now())).ok()?
            };
            if !self.active.get(&c.slot).is_some_and(|p| p.generation == c.generation && p.ticket == c.ticket) { continue; }
            let p = self.active.remove(&c.slot).unwrap();
            self.last_ready = c.ready_at;
            return Some(if self.rt.block_on(p.task).is_err() { Completion { status: -1, ..c } } else { c });
        }
    }
}
impl Drop for Broker {
    fn drop(&mut self) {
        for (_, p) in self.active.drain() {
            p.task.abort();
            let _ = self.rt.block_on(p.task);
        }
    }
}
thread_local! { static BROKER: RefCell<Option<Broker>> = const { RefCell::new(None) }; }
#[no_mangle]
pub extern "C" fn isekai_ready_init() -> i32 {
    BROKER.with(|b| { let mut b = b.borrow_mut(); if b.is_some() { return 0; } *b = Broker::new(); i32::from(b.is_some()) })
}
#[no_mangle]
pub extern "C" fn isekai_ready_submit(slot: u32, generation: u64, fd: i32, ms: u64) -> u64 {
    BROKER.with(|b| b.borrow_mut().as_mut().and_then(|b| b.submit(slot as usize,generation,fd,ms,1)).unwrap_or(0))
}
#[no_mangle]
pub extern "C" fn isekai_ready_submit_interest(slot:u32,generation:u64,fd:i32,ms:u64,interest:i32)->u64{
    BROKER.with(|b|b.borrow_mut().as_mut().and_then(|b|b.submit(slot as usize,generation,fd,ms,interest)).unwrap_or(0))
}
#[no_mangle]
pub extern "C" fn isekai_ready_cancel(slot: u32, generation: u64, ticket: u64) -> i32 {
    BROKER.with(|b| i32::from(b.borrow_mut().as_mut().is_some_and(|b| b.cancel(slot as usize,generation,ticket))))
}
#[no_mangle]
pub unsafe extern "C" fn isekai_ready_take(ms: u64, slot: *mut u32, generation: *mut u64, ticket: *mut u64, status: *mut i32) -> i32 {
    if slot.is_null() || generation.is_null() || ticket.is_null() || status.is_null() { return -1; }
    let c = BROKER.with(|b| b.borrow_mut().as_mut().and_then(|b| b.take(ms)));
    if let Some(c) = c {
        *slot = c.slot as u32; *generation = c.generation; *ticket = c.ticket; *status = c.status; 1
    } else { 0 }
}
/// Diagnostic only; age since the broker observed readiness, not kernel readiness.
pub fn isekai_ready_age_ns() -> Option<u128> {
    BROKER.with(|b| b.borrow().as_ref().and_then(|b| b.last_ready).map(|t|t.elapsed().as_nanos()))
}
#[no_mangle]
pub extern "C" fn isekai_ready_pending() -> i32 {
    BROKER.with(|b| b.borrow().as_ref().map_or(-1, |b| b.active.len() as i32))
}
#[no_mangle]
pub extern "C" fn isekai_ready_shutdown() -> i32 {
    BROKER.with(|b| { let mut b = b.borrow_mut(); if b.as_ref().is_some_and(|b| b.active.is_empty()) { b.take(); 1 } else { 0 } })
}
#[cfg(test)]
mod tests {
    use super::*;
    use std::{io::Write, os::{fd::AsRawFd, unix::net::UnixStream}};
    #[test]
    fn owners_deadlines_cancel_and_reuse() {
        let (a, mut peer) = UnixStream::pair().unwrap();
        a.set_nonblocking(true).unwrap();
        let fd = a.as_raw_fd();
        assert_eq!(isekai_ready_submit(0,1,fd,100),0);
        assert_eq!(isekai_ready_init(),1);
        let first = isekai_ready_submit(0,1,fd,1000);
        assert_ne!(first,0);
        assert!(BROKER.with(|b| b.borrow_mut().as_mut().unwrap().take(0)).is_none());
        assert_eq!(isekai_ready_pending(),1);
        assert_eq!(isekai_ready_submit(0,2,fd,100),0);
        assert_eq!(isekai_ready_submit(32,1,fd,100),0);
        assert_eq!(isekai_ready_cancel(1,1,first),0);
        assert_eq!(isekai_ready_cancel(0,2,first),0);
        std::thread::spawn(move || { assert_eq!(isekai_ready_cancel(0,1,first),0); }).join().unwrap();
        assert_eq!(isekai_ready_shutdown(),0);
        assert_eq!(isekai_ready_cancel(0,1,first),1);
        assert_eq!(isekai_ready_cancel(0,1,first),0);
        assert_eq!(isekai_ready_submit(0,1,fd,100),0);
        let timeout = isekai_ready_submit(0,2,fd,10);
        let c = BROKER.with(|b| b.borrow_mut().as_mut().unwrap().take(1000)).unwrap();
        assert_eq!((c.slot,c.generation,c.ticket,c.status),(0,2,timeout,0));
        let ready = isekai_ready_submit(0,3,fd,1000);
        peer.write_all(b"x").unwrap();
        let c = BROKER.with(|b| b.borrow_mut().as_mut().unwrap().take(1000)).unwrap();
        assert_eq!((c.slot,c.generation,c.ticket,c.status),(0,3,ready,1));
        assert_eq!(isekai_ready_submit_interest(0,4,fd,1000,3),0);
        let writable=isekai_ready_submit_interest(0,4,fd,1000,2);
        assert_ne!(writable,0);
        let c=BROKER.with(|b|b.borrow_mut().as_mut().unwrap().take(1000)).unwrap();
        assert_eq!((c.generation,c.ticket,c.status),(4,writable,1));
        assert_eq!(isekai_ready_pending(),0);
        assert_eq!(isekai_ready_shutdown(),1);
    }
}

