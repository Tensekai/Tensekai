//! Exclusive libpq handle ownership. Each profile owns physical sessions,
//! including in-flight connect/reset. No SQL or C pointers dereferenced here.
use std::{os::fd::{AsRawFd,FromRawFd,OwnedFd},collections::{HashMap,VecDeque},sync::{Arc,Condvar,Mutex,OnceLock,RwLock,atomic::{AtomicBool,Ordering}},thread::{self,JoinHandle},time::{Duration,Instant}};
#[derive(Default)]
struct State {
    idle:Vec<(usize,Instant,Option<Instant>)>,active:HashMap<usize,bool>,total:usize,
    created:u64,reused:u64,reset:u64,discarded:u64,saturated:u64,expired:u64,
    probe_ok:u64,probe_failed:u64,probe_reconnected:u64,
    reset_pending:VecDeque<usize>,reset_inflight:usize,async_submitted:u64,async_completed:u64,reset_pending_peak:usize,
    waiters:VecDeque<Waiter>,next_waiter:u64,waiter_peak:usize,waiter_grants:u64,waiter_cancels:u64,
}
struct Pool{max:usize,ttl:Duration,keepalive:Option<tensekai_runtime::db_profiles::KeepAlive>,state:Mutex<State>,ready:Condvar,reset_ready:Condvar,async_reset:bool,fifo_enabled:bool}
static POOLS:OnceLock<RwLock<Vec<Arc<Pool>>>>=OnceLock::new();
static STOP:AtomicBool=AtomicBool::new(false);
// Fixed32 can suspend with a live lease on this same OS thread. Never
// wait for a sibling Fiber to release a session while blocking its owner.
static FIXED32_FAIL_FAST:AtomicBool=AtomicBool::new(false);
static PRODUCT_SNAPSHOT_FIFO:AtomicBool=AtomicBool::new(false);
pub fn enable_product_snapshot_fifo(){PRODUCT_SNAPSHOT_FIFO.store(true,Ordering::Release);enable_fixed32_fail_fast();}
static PG_WAITING:std::sync::atomic::AtomicU64=std::sync::atomic::AtomicU64::new(0);
pub(crate) fn waiting_pressure()->u64{PG_WAITING.load(Ordering::Relaxed)}
static PG_COOP_ATTEMPTS:std::sync::atomic::AtomicU64=std::sync::atomic::AtomicU64::new(0);
static PG_COOP_SATURATED:std::sync::atomic::AtomicU64=std::sync::atomic::AtomicU64::new(0);
pub fn enable_fixed32_fail_fast(){FIXED32_FAIL_FAST.store(true,Ordering::Release);}
static REAPER:Mutex<Vec<JoinHandle<()>>>=Mutex::new(Vec::new());
static RESETTERS:Mutex<Vec<JoinHandle<()>>>=Mutex::new(Vec::new());
static PROBE_RESET_WORKERS:AtomicBool=AtomicBool::new(false);
pub fn enable_probe_reset_parallelism(){PROBE_RESET_WORKERS.store(true,Ordering::Release);}
fn async_reset_enabled()->bool{
    PRODUCT_SNAPSHOT_FIFO.load(Ordering::Acquire)||(std::env::var("TENSEKAI_CI_ASYNC_SQL_RESET").as_deref()==Ok("1")
        &&std::env::var("GITHUB_ACTIONS").as_deref()==Ok("true"))
}
// Reserve actual physical capacity in FIFO order. Each waiter owns its
// notification, so a release never wakes unrelated fibers. A reservation
// remains counted until claim or cancellation; it never publishes dirty state.
type Idle=(usize,Instant,Option<Instant>);
enum Reservation{Idle(Idle),New}
struct Waiter{ticket:u64,fd:OwnedFd,grant:Option<Reservation>}
const WAITERS_MAX:usize=512;
fn fifo_enabled()->bool{
    FIXED32_FAIL_FAST.load(Ordering::Acquire)
        &&(PRODUCT_SNAPSHOT_FIFO.load(Ordering::Acquire)||(std::env::var("GITHUB_ACTIONS").as_deref()==Ok("true")
        &&std::env::var("TENSEKAI_CI_COOPERATIVE_ACQUIRE").as_deref()==Ok("1")))
}
fn event_fd()->std::io::Result<OwnedFd>{
    let fd=unsafe{libc::eventfd(0,libc::EFD_CLOEXEC|libc::EFD_NONBLOCK)};
    if fd<0{return Err(std::io::Error::last_os_error())}
    Ok(unsafe{OwnedFd::from_raw_fd(fd)})
}
fn reserve(p:&Pool,s:&mut State)->Option<Reservation>{
    if let Some(idle)=s.idle.pop(){return Some(Reservation::Idle(idle))}
    if s.total<p.max{s.total+=1;return Some(Reservation::New)}
    None
}
fn claim(s:&mut State,grant:Reservation,out:&mut usize)->i32{
    match grant{
        Reservation::Idle((conn,_,_))=>{
            assert!(s.active.insert(conn,false).is_none());
            *out=conn;2
        },
        Reservation::New=>1,
    }
}
fn signal(fd:&OwnedFd){
    let value=1u64;
    loop{
        let n=unsafe{libc::write(fd.as_raw_fd(),(&value as *const u64).cast(),8)};
        if n==8{return}
        let e=std::io::Error::last_os_error();
        if e.kind()==std::io::ErrorKind::Interrupted{continue}
        if e.kind()==std::io::ErrorKind::WouldBlock{return}
        std::process::abort()
    }
}
fn publish_capacity(p:&Pool,s:&mut State){
    // FIFO assignment, not serial execution: every available slot can
    // be assigned in this pass, independently of when its owner resumes.
    // Grants always form a prefix: claim/cancel can remove a member
    // but cannot reorder the remaining tickets. Avoid repeatedly scanning
    // that prefix under the shared pool mutex, especially when saturated.
    if !s.idle.is_empty()||s.total<p.max{
        let mut i=s.waiters.partition_point(|w|w.grant.is_some());
        while i<s.waiters.len(){
            let Some(grant)=reserve(p,s)else{break};
        let w=&mut s.waiters[i];w.grant=Some(grant);PG_WAITING.fetch_sub(1,Ordering::Relaxed);signal(&w.fd);
        s.waiter_grants+=1;i+=1;
        }
    }
    p.ready.notify_one();
}
fn enqueue(p:&Pool,s:&mut State)->Option<(u64,i32)>{
    if !p.fifo_enabled||s.waiters.len()>=WAITERS_MAX{return None}
    let fd=event_fd().ok()?;let raw=fd.as_raw_fd();
    s.next_waiter=s.next_waiter.checked_add(1).expect("PG waiter ticket exhaustion");
    let ticket=s.next_waiter;
    PG_WAITING.fetch_add(1,Ordering::Relaxed);
    s.waiters.push_back(Waiter{ticket,fd,grant:None});
    s.waiter_peak=s.waiter_peak.max(s.waiters.len());
    publish_capacity(p,s);Some((ticket,raw))
}
fn cancel(p:&Pool,s:&mut State,ticket:u64){
    let Some(i)=s.waiters.iter().position(|w|w.ticket==ticket)else{return};
    let waiter=s.waiters.remove(i).expect("PG waiter");
    if let Some(grant)=waiter.grant{
        match grant{Reservation::Idle(idle)=>s.idle.push(idle),Reservation::New=>s.total-=1}
    }
    else{PG_WAITING.fetch_sub(1,Ordering::Relaxed);}
    s.waiter_cancels+=1;publish_capacity(p,s);
}
#[no_mangle] pub unsafe extern "C" fn pr_pg_waiter_register(id:usize,ticket:*mut u64)->i32{
    if ticket.is_null(){return -1}
    let Some(p)=pool(id)else{return -1};
    let Ok(mut s)=p.state.lock()else{return -1};
    expire(&p,&mut s);
    let Some((t,fd))=enqueue(&p,&mut s)else{return -1};
    unsafe{*ticket=t};fd
}
#[no_mangle] pub unsafe extern "C" fn pr_pg_waiter_checkout(id:usize,ticket:u64,out:*mut usize)->i32{
    if out.is_null(){return 0}
    let Some(p)=pool(id)else{return 0};
    let Ok(mut s)=p.state.lock()else{return 0};
    let Some(i)=s.waiters.iter().position(|w|w.ticket==ticket)else{return 0};
    if s.waiters[i].grant.is_none(){return 3}
    let waiter=s.waiters.remove(i).expect("PG waiter");
    claim(&mut s,waiter.grant.expect("PG grant"),unsafe{&mut *out})
}
#[no_mangle] pub extern "C" fn pr_pg_waiter_cancel(id:usize,ticket:u64){
    if let Some(p)=pool(id){if let Ok(mut s)=p.state.lock(){cancel(&p,&mut s,ticket)}}
}
fn registry()->&'static RwLock<Vec<Arc<Pool>>>{POOLS.get_or_init(||RwLock::new(Vec::new()))}
fn pool(id:usize)->Option<Arc<Pool>>{registry().read().ok()?.get(id.checked_sub(1)?).cloned()}
fn all()->Vec<Arc<Pool>>{POOLS.get().and_then(|p|p.read().ok().map(|v|v.clone())).unwrap_or_default()}
#[no_mangle] pub extern "C" fn pr_pg_configure(id:usize,max:usize,idle_seconds:usize)->i32{
    if !(1..=16).contains(&id)||!(1..=256).contains(&max)||!(1..=3600).contains(&idle_seconds){return 0}
    let Ok(mut pools)=registry().write()else{return 0};
    if id!=pools.len()+1{return 0}
    let index=tensekai_runtime::db_profiles::multi().then_some(id);
    let Ok(keepalive)=tensekai_runtime::db_profiles::pg_keepalive(index,max)else{return 0};
    let fifo_enabled=fifo_enabled();
    pools.push(Arc::new(Pool{max,ttl:Duration::from_secs(idle_seconds as u64),keepalive,state:Mutex::new(State::default()),ready:Condvar::new(),reset_ready:Condvar::new(),async_reset:async_reset_enabled(),fifo_enabled}));1
}
extern "C"{
    fn pr_pg_close_physical(conn:usize);
    fn pr_pg_reset_physical(conn:usize)->i32;
    fn pr_pg_probe_idle(conn:usize,timeout_ms:u64)->i32;
    fn pr_pg_reconnect_idle(id:usize,timeout_ms:u64)->usize;
}
fn expire(p:&Pool,s:&mut State){
    // Keep capacity counted until physical close completes. No concurrent
    // checkout can create a replacement before destruction of this socket.
    let before=s.idle.len();
    let mut surplus=before.saturating_sub(p.keepalive.map_or(0,|policy|policy.warm));
    if surplus==0{return}
    let now=Instant::now();
    if !s.idle.iter().any(|(_,since,_)|now.saturating_duration_since(*since)>=p.ttl){return}
    s.idle.sort_by_key(|(_,since,_)|*since);
    s.idle.retain(|(conn,since,_)|{
        if surplus>0&&now.saturating_duration_since(*since)>=p.ttl{surplus-=1;unsafe{pr_pg_close_physical(*conn)};false}else{true}
    });
    let n=before-s.idle.len();s.total-=n;s.expired+=n as u64;if n>0{p.ready.notify_all();publish_capacity(p,s);}
}
// Reserve an idle handle without reducing total: checkout cannot allocate
// beyond max while a physical handle is being probed or reconnected.
fn remaining_ms(deadline:Instant)->u64{
    deadline.saturating_duration_since(Instant::now()).as_millis() as u64
}
fn keepalive_tick(id:usize,p:&Pool,policy:tensekai_runtime::db_profiles::KeepAlive){
    let tick=Instant::now();
    let deadline=tick+policy.deadline;
    for _ in 0..p.max{
        let left=remaining_ms(deadline);
        if STOP.load(Ordering::Acquire)||left==0{return}
        let candidate={
            let Ok(mut s)=p.state.lock()else{return};
            if !s.waiters.is_empty(){return}
            let index=s.idle.iter().position(|(_,since,last)|*since<=tick&&last.is_none_or(|t|t<tick));
            index.map(|i|s.idle.remove(i))
        };
        let Some((conn,since,_))=candidate else{break};
        let left=remaining_ms(deadline);
        let ok=left>0&&unsafe{pr_pg_probe_idle(conn,left)}!=0;
        if !ok{unsafe{pr_pg_close_physical(conn)};}
        if let Ok(mut s)=p.state.lock(){
            if ok{s.idle.push((conn,since,Some(Instant::now())));s.probe_ok+=1}
            else{s.total-=1;s.probe_failed+=1}
            publish_capacity(p,&mut s);
        }else{if ok{unsafe{pr_pg_close_physical(conn)};}return}
    }
    if STOP.load(Ordering::Acquire)||remaining_ms(deadline)==0||policy.warm==0{return}
    // Lazy until the first real successful connection. Only one new
    // connection attempt per timer interval (bounded retry backoff).
    {
        let Ok(mut s)=p.state.lock()else{return};
        if !s.waiters.is_empty()||s.created==0||s.idle.len()>=policy.warm||s.total>=p.max{return}
        s.total+=1;
    }
    let left=remaining_ms(deadline);
    let conn=if left>0{unsafe{pr_pg_reconnect_idle(id,left)}}else{0};
    if let Ok(mut s)=p.state.lock(){
        if conn==0{s.total-=1;}
        else{let now=Instant::now();s.idle.push((conn,now,Some(now)));s.created+=1;s.probe_reconnected+=1;}
        publish_capacity(p,&mut s);
    }else if conn!=0{unsafe{pr_pg_close_physical(conn)};}
}
// Reset jobs are bounded by the same physical capacity as active and idle
// handles. Each worker receives exclusive ownership, and only a successful
// reset can publish an idle connection. No Zend pointer crosses the queue.
fn reset_worker(p:&Pool){
    loop{
        let conn={
            let mut s=p.state.lock().expect("PG reset state");
            loop{
                if let Some(conn)=s.reset_pending.pop_front(){
                    s.reset_inflight+=1;break conn;
                }
                if STOP.load(Ordering::Acquire){return}
                s=p.reset_ready.wait(s).expect("PG reset state");
            }
        };
        let ok=unsafe{pr_pg_reset_physical(conn)}!=0;
        let mut s=p.state.lock().expect("PG reset completion state");
        if ok{s.idle.push((conn,Instant::now(),None));s.reset+=1}
        else{s.total-=1;s.discarded+=1}
        s.reset_inflight-=1;s.async_completed+=1;
        publish_capacity(p,&mut s);
    }
}
fn stop_resetters(){
    STOP.store(true,Ordering::Release);
    for p in all(){
        // Take the condition's mutex before notifying; no lost wake race.
        let _guard=p.state.lock().expect("PG reset shutdown state");
        p.reset_ready.notify_all();
    }
    let mut threads=RESETTERS.lock().expect("PG resetters registry");
    for worker in threads.drain(..){
        if worker.join().is_err(){std::process::abort()}
    }
}
fn start_resetters(pools:&[Arc<Pool>])->std::io::Result<()>{
    let mut threads=RESETTERS.lock().map_err(|_|std::io::Error::other("PG resetters registry"))?;
    if !threads.is_empty(){return Err(std::io::Error::other("PG resetters already started"))}
    for (index,p) in pools.iter().enumerate(){
        if !p.async_reset{continue}
        // Native product snapshots acknowledge DISCARD ALL on a bounded queue.
        // Network waits do not consume owner Fibers; four blocking resetters
        // cap capacity at ~800 acknowledgements/s for a 5ms round trip.
        // Preserve exclusive leases, the exact reset protocol and error path.
        let count=p.max.min(if PRODUCT_SNAPSHOT_FIFO.load(Ordering::Acquire)||PROBE_RESET_WORKERS.load(Ordering::Acquire){16}else{4});
        eprintln!("POSTGRES_ASYNC_RESET_WORKERS index={} count={}",index+1,count);
        for worker in 0..count{
            let p=p.clone();
            match thread::Builder::new().name(format!("tensekai-pg-reset-{}-{}",index+1,worker)).spawn(move||reset_worker(&p)){
                Ok(t)=>threads.push(t),
                Err(e)=>{
                    drop(threads);stop_resetters();return Err(e);
                }
            }
        }
    }
    Ok(())
}
pub fn start_reaper()->std::io::Result<()>{
    let pools=all();if pools.is_empty()&&!crate::libpq_dynamic::enabled(){return Ok(())}
    let indexed=tensekai_runtime::db_profiles::multi();
    let mut threads=REAPER.lock().map_err(|_|std::io::Error::other("PG reaper lock"))?;
    if !threads.is_empty(){return Err(std::io::Error::other("PG reaper already started"))}
    STOP.store(false,Ordering::Release);
    start_resetters(&pools)?;
    if crate::libpq_dynamic::enabled(){
        crate::libpq_dynamic::start_resetters()?;
        let reaper=thread::Builder::new().name("tensekai-pg-dynamic-idle".into()).spawn(move||{
            while !STOP.load(Ordering::Acquire){thread::park_timeout(Duration::from_secs(1));if !STOP.load(Ordering::Acquire){crate::libpq_dynamic::sweep();}}
        })?;
        threads.push(reaper);
    }
    for (index,p) in pools.into_iter().enumerate(){
        if !indexed&&p.keepalive.is_none(){continue}
        let result=thread::Builder::new().name(format!("tensekai-pg-idle-{}",index+1)).spawn(move||{
            let mut next=p.keepalive.map(|policy|Instant::now()+policy.interval);
            while !STOP.load(Ordering::Acquire){
                let delay=next.map_or(Duration::from_secs(1),|at|at.saturating_duration_since(Instant::now()).min(Duration::from_secs(1)));
                thread::park_timeout(delay);
                if STOP.load(Ordering::Acquire){break}
                if let Ok(mut s)=p.state.lock(){expire(&p,&mut s);}
                if let (Some(at),Some(policy))=(next,p.keepalive){
                    if Instant::now()>=at{
                        keepalive_tick(index+1,&p,policy);
                        // Skip missed ticks; do not run catch-up bursts.
                        next=Some(Instant::now()+policy.interval);
                    }
                }
            }
        });
        match result{Ok(t)=>threads.push(t),Err(e)=>{
            STOP.store(true,Ordering::Release);
            for t in threads.iter(){t.thread().unpark();}
            for t in threads.drain(..){let _=t.join();}
            stop_resetters();
            return Err(e)
        }}
    }
    Ok(())
}
// Return 3 only for temporary saturation. No reserved capacity belongs to
// the caller on that path, so it may safely suspend and retry on its owner.
#[no_mangle] pub unsafe extern "C" fn pr_pg_checkout_cooperative(id:usize,out:*mut usize)->i32{
    if out.is_null()||!FIXED32_FAIL_FAST.load(Ordering::Acquire){return 0}
    PG_COOP_ATTEMPTS.fetch_add(1,Ordering::Relaxed);
    let Some(p)=pool(id)else{return 0};
    let Ok(mut s)=p.state.lock()else{return 0};
    expire(&p,&mut s);
    if !s.waiters.is_empty(){publish_capacity(&p,&mut s);}
    if let Some(grant)=reserve(&p,&mut s){return claim(&mut s,grant,unsafe{&mut *out})}
    PG_COOP_SATURATED.fetch_add(1,Ordering::Relaxed);
    3
}
#[no_mangle] pub extern "C" fn pr_pg_note_saturated(id:usize){
    if let Some(p)=pool(id){if let Ok(mut s)=p.state.lock(){s.saturated+=1;}}
}
#[no_mangle] pub unsafe extern "C" fn pr_pg_checkout(id:usize,out:*mut usize)->i32{
    if out.is_null(){return 0}
    let Some(p)=pool(id)else{return 0};
    let deadline=Instant::now()+Duration::from_secs(3);
    let Ok(mut s)=p.state.lock()else{return 0};
    loop{
        expire(&p,&mut s);
        if !s.waiters.is_empty(){publish_capacity(&p,&mut s);}
        if let Some(grant)=reserve(&p,&mut s){return claim(&mut s,grant,unsafe{&mut *out})}
        let left=deadline.saturating_duration_since(Instant::now());
        if FIXED32_FAIL_FAST.load(Ordering::Acquire)||left.is_zero(){s.saturated+=1;return 0}
        let Ok((next,_))=p.ready.wait_timeout(s,left)else{return 0};s=next;
    }
}
#[no_mangle] pub extern "C" fn pr_pg_new_done(id:usize,conn:usize){
    if let Some(p)=pool(id){if let Ok(mut s)=p.state.lock(){
        if conn==0{s.total-=1;publish_capacity(&p,&mut s)}else{s.active.insert(conn,false);s.created+=1}
    }}
}
#[no_mangle] pub extern "C" fn pr_pg_reused(id:usize){if let Some(p)=pool(id){if let Ok(mut s)=p.state.lock(){s.reused+=1;}}}
#[no_mangle] pub extern "C" fn pr_pg_taint(conn:usize){
    if crate::libpq_dynamic::taint(conn){return}
    if let Some(pools)=POOLS.get(){if let Ok(pools)=pools.read(){
        for p in pools.iter(){if let Ok(mut s)=p.state.lock(){if let Some(v)=s.active.get_mut(&conn){*v=true;return}}}
    }}
}
// This check does not pin the mutex through I/O. The active PGconn already
// belongs exclusively to the calling request until PQfinish.
#[no_mangle] pub extern "C" fn pr_pg_wait_lease(conn:usize)->i32{
    if let Some(v)=crate::libpq_dynamic::wait_lease(conn){return v}
    if let Some(pools)=POOLS.get(){if let Ok(pools)=pools.read(){
        for p in pools.iter(){
            if let Ok(s)=p.state.lock(){if let Some(tainted)=s.active.get(&conn){
                return if *tainted{0}else{1};
            }}
        }
    }}
    0
}
// Positive ID = clean owned lease; negative ID = tainted owned lease.
// Zero = ordinary nonpooled handle. The caller retains the ID through reset,
// even when the physical pointer has already been destroyed.
#[no_mangle] pub extern "C" fn pr_pg_begin_release(conn:usize)->i32{
    if let Some(pools)=POOLS.get(){if let Ok(pools)=pools.read(){
        for (i,p) in pools.iter().enumerate(){
            if let Ok(mut s)=p.state.lock(){if let Some(taint)=s.active.remove(&conn){let id=(i+1) as i32;return if taint{-id}else{id}}}
        }
    }}0
}
// Release removed the handle from active; its physical capacity is still
// held. A false return means C retains ownership for the synchronous path.
#[no_mangle] pub extern "C" fn pr_pg_enqueue_reset(id:usize,conn:usize)->i32{
    if conn==0||STOP.load(Ordering::Acquire){return 0}
    let Some(p)=pool(id)else{return 0};
    if !p.async_reset{return 0}
    let Ok(mut s)=p.state.lock()else{return 0};
    if STOP.load(Ordering::Acquire){return 0}
    if s.active.contains_key(&conn)||s.idle.iter().any(|x|x.0==conn)||s.reset_pending.contains(&conn)
        ||s.reset_pending.len()+s.reset_inflight>=p.max{std::process::abort()}
    s.reset_pending.push_back(conn);s.async_submitted+=1;
    s.reset_pending_peak=s.reset_pending_peak.max(s.reset_pending.len());
    p.reset_ready.notify_one();1
}
#[no_mangle] pub extern "C" fn pr_pg_return(id:usize,conn:usize){
    if let Some(p)=pool(id){if let Ok(mut s)=p.state.lock(){
        if conn==0{s.total-=1;s.discarded+=1}else{s.idle.push((conn,Instant::now(),None));s.reset+=1}
        publish_capacity(&p,&mut s);
    }}
}
pub fn shutdown(){
    eprintln!("POSTGRES_COOPERATIVE_ACQUIRE attempts={} capacity_ticks={}",PG_COOP_ATTEMPTS.load(Ordering::Relaxed),PG_COOP_SATURATED.load(Ordering::Relaxed));
    STOP.store(true,Ordering::Release);
    if let Ok(mut threads)=REAPER.lock(){for t in threads.iter(){t.thread().unpark();}for t in threads.drain(..){let _=t.join();}}
    stop_resetters();
    crate::libpq_dynamic::shutdown();
    for (i,p) in all().iter().enumerate(){if let Ok(mut s)=p.state.lock(){
        assert!(s.waiters.is_empty(),"PG waiter queue was not drained");
        let idle=std::mem::take(&mut s.idle);
        for (conn,_,_) in idle{unsafe{pr_pg_close_physical(conn)};s.total-=1;}
        if tensekai_runtime::db_profiles::multi(){eprintln!("POSTGRES_LIBPQ_POOL_PROFILE index={}",i+1);}
        eprintln!("POSTGRES_ASYNC_RESET submitted={} completed={}",s.async_submitted,s.async_completed);
        eprintln!("POSTGRES_ASYNC_RESET_PENDING_PEAK {}",s.reset_pending_peak);
        eprintln!("POSTGRES_FIFO_WAITERS peak={} grants={} cancelled={} remaining={}",s.waiter_peak,s.waiter_grants,s.waiter_cancels,s.waiters.len());
        eprintln!("POSTGRES_LIBPQ_POOL_STATS created={} reused={} reset={} discarded={} saturated={} drained={}",s.created,s.reused,s.reset,s.discarded,s.saturated,s.total==0&&s.active.is_empty()&&s.reset_pending.is_empty()&&s.reset_inflight==0&&s.async_submitted==s.async_completed);
        eprintln!("POSTGRES_LIBPQ_POOL_EXPIRED {}",s.expired);
        eprintln!("POSTGRES_LIBPQ_KEEPALIVE index={} ok={} failed={} reconnected={}",i+1,s.probe_ok,s.probe_failed,s.probe_reconnected);
    }}
}


#[cfg(test)]
mod capacity_tests{
    use super::*;
    #[test]
    fn armed_capacity_notification_is_level_triggered_and_fifo_reservation_cancel_exact(){
        let p=Pool{max:2,ttl:Duration::from_secs(1),keepalive:None,state:Mutex::new(State::default()),
            ready:Condvar::new(),reset_ready:Condvar::new(),async_reset:false,fifo_enabled:true};
        let mut s=p.state.lock().unwrap();
        s.total=2;
        let (a,fd_a)=enqueue(&p,&mut s).unwrap();
        let (b,fd_b)=enqueue(&p,&mut s).unwrap();
        let (c,fd_c)=enqueue(&p,&mut s).unwrap();
        let readable=|fd|{let mut f=libc::pollfd{fd,events:libc::POLLIN,revents:0};unsafe{libc::poll(&mut f,1,0)==1&&f.revents&libc::POLLIN!=0}};
        assert!(!readable(fd_a)&&!readable(fd_b)&&!readable(fd_c));
        s.total-=1;publish_capacity(&p,&mut s);
        assert!(readable(fd_a)&&!readable(fd_b)&&!readable(fd_c));
        assert!(reserve(&p,&mut s).is_none()); // no bypass
        s.total-=1;publish_capacity(&p,&mut s);
        assert!(readable(fd_a)&&readable(fd_b)&&!readable(fd_c));
        cancel(&p,&mut s,a); // a granted slot transfers to c
        assert!(readable(fd_b)&&readable(fd_c));
        cancel(&p,&mut s,b);cancel(&p,&mut s,c);
        assert_eq!(s.total,0);assert!(s.waiters.is_empty());
        assert_eq!(s.waiter_grants,3);assert_eq!(s.waiter_cancels,3);
        // An idle physical lease assigned to a cancelled waiter returns
        // intact (no reset/reconnect) and transfers to the next waiter.
        s.total=2;
        let (d,_)=enqueue(&p,&mut s).unwrap();let (e,fd_e)=enqueue(&p,&mut s).unwrap();
        s.idle.push((123,Instant::now(),None));publish_capacity(&p,&mut s);
        assert!(!readable(fd_e));
        cancel(&p,&mut s,d);assert!(readable(fd_e));
        let i=s.waiters.iter().position(|w|w.ticket==e).unwrap();
        let w=s.waiters.remove(i).unwrap();let mut out=0;
        assert_eq!(claim(&mut s,w.grant.unwrap(),&mut out),2);assert_eq!(out,123);
        assert_eq!(s.active.remove(&123),Some(false));assert!(s.waiters.is_empty());
        assert_eq!(s.total,2);
    }
}
