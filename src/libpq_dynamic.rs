//! Dynamic libpq registry with exclusively owned native sessions. All physical connections
//! are established by libpq with the caller's actual credentials.
use std::{collections::{HashMap,VecDeque},ffi::{c_char,CStr},os::fd::{AsRawFd,FromRawFd,OwnedFd},sync::{Condvar,Mutex,OnceLock,atomic::{AtomicU64,Ordering}},thread::{self,JoinHandle},time::{Duration,Instant}};
use aws_lc_rs::hmac;
use zeroize::Zeroize;
use tensekai_runtime::db_scope;
type Conn=usize;
type Key=[u8;32];
struct Idle{conn:Conn,birth:Instant,since:Instant}
struct Active{birth:Instant,tainted:bool}
struct Entry{key:Key,generation:u64,retired:bool,idle:Vec<Idle>,active:HashMap<Conn,Active>,releasing:HashMap<Conn,Instant>,pending:usize}
impl Entry{fn empty(&self)->bool{self.idle.is_empty()&&self.active.is_empty()&&self.releasing.is_empty()&&self.pending==0}}
struct State{
    generation:u64,next:usize,used:usize,keys:HashMap<Key,usize>,entries:HashMap<usize,Entry>,
    created:u64,resets:u64,discarded:u64,
    reset_pending:VecDeque<(usize,Conn)>,reset_inflight:usize,reset_stop:bool,async_submitted:u64,async_completed:u64,
    waiters:HashMap<u64,OwnedFd>,next_waiter:u64,classic_waiters:usize,
}
struct Registry{secret:hmac::Key,max:usize,state:Mutex<State>,async_mode:bool,ready:Condvar,capacity:Condvar,reused:AtomicU64}
static REGISTRY:OnceLock<Registry>=OnceLock::new();
static RESETTERS:Mutex<Vec<JoinHandle<()>>> = Mutex::new(Vec::new());
extern "C"{fn pr_pg_close_physical(conn:usize);fn pr_pg_dynamic_reset_physical(conn:usize)->i32;}
fn wake_waiters(s:&State){
    let one: u64=1;
    for fd in s.waiters.values(){
        loop{
            let n=unsafe{libc::write(fd.as_raw_fd(),(&one as *const u64).cast(),8)};
            if n==8{break}
            let e=std::io::Error::last_os_error();
            if e.kind()==std::io::ErrorKind::Interrupted{continue}
            if e.kind()==std::io::ErrorKind::WouldBlock{break}
            std::process::abort()
        }
    }
}
pub(crate) fn start_resetters()->std::io::Result<()>{
    let Some(r)=REGISTRY.get()else{return Ok(())};
    if !r.async_mode{return Ok(())}
    let mut handles=RESETTERS.lock().expect("dynamic PG resetters");
    if !handles.is_empty(){return Err(std::io::Error::other("dynamic PG resetters already started"))}
    for i in 0..r.max.min(16){
        match thread::Builder::new().name(format!("tensekai-pg-dynamic-reset-{i}")).spawn(move||{
            loop{
                let (id,conn)={
                    let mut s=r.state.lock().expect("dynamic PG reset state");
                    loop{
                        if let Some(job)=s.reset_pending.pop_front(){s.reset_inflight+=1;break job}
                        if s.reset_stop{return}
                        s=r.ready.wait(s).expect("dynamic PG reset state");
                    }
                };
                // Only native state crosses the queue, with capacity reserved.
                // The C helper leaves the handle live even after reset failure.
                let clean=unsafe{pr_pg_dynamic_reset_physical(conn)};
                let mut s=r.state.lock().expect("dynamic PG reset completion");
                s.reset_inflight-=1;s.async_completed+=1;
                return_locked(&mut s,id,conn,clean);
            }
        }){
            Ok(t)=>handles.push(t),
            Err(e)=>{drop(handles);stop_resetters();return Err(e)}
        }
    }
    Ok(())
}
pub(crate) fn stop_resetters(){
    if let Some(r)=REGISTRY.get(){
        {let mut s=r.state.lock().expect("dynamic PG reset shutdown");s.reset_stop=true;r.ready.notify_all();r.capacity.notify_all();wake_waiters(&s);}
        for t in RESETTERS.lock().expect("dynamic PG resetters").drain(..){if t.join().is_err(){std::process::abort()}}
    }
}
#[no_mangle] pub extern "C" fn pr_pg_dynamic_enqueue_reset(id:usize,conn:usize)->i32{
    let Some(r)=REGISTRY.get()else{return 0};
    if !r.async_mode{return 0}
    let Ok(mut s)=r.state.lock()else{return 0};
    if s.reset_stop{return 0}
    if !s.entries.get(&id).is_some_and(|e|e.releasing.contains_key(&conn))||
        s.reset_pending.iter().any(|&(_,v)|v==conn)||s.reset_pending.len()>=r.max{std::process::abort()}
    s.reset_pending.push_back((id,conn));s.async_submitted+=1;r.ready.notify_one();1
}
#[no_mangle] pub unsafe extern "C" fn pr_pg_dynamic_waiter_register(ticket:*mut u64)->i32{
    if ticket.is_null(){return -1}
    let Some(r)=REGISTRY.get()else{return -1};let Some(scope)=db_scope::current()else{return -1};
    if !r.async_mode{return -1}
    let Ok(mut s)=r.state.lock()else{return -1};
    if s.reset_stop||!db_scope::still_current(scope)||s.waiters.len()>=256{return -1}
    let raw=unsafe{libc::eventfd(0,libc::EFD_CLOEXEC|libc::EFD_NONBLOCK)};
    if raw<0{return -1}
    let fd=unsafe{OwnedFd::from_raw_fd(raw)};
    s.next_waiter=s.next_waiter.checked_add(1).expect("dynamic PG waiter tickets");
    let t=s.next_waiter;s.waiters.insert(t,fd);
    // Recheck under the lock to avoid losing a reset completion that
    // occurred after saturated checkout but before eventfd registration.
    if s.used<r.max||s.entries.values().any(|e|!e.idle.is_empty())||s.generation!=scope.generation{wake_waiters(&s)}
    unsafe{*ticket=t};raw
}
#[no_mangle] pub extern "C" fn pr_pg_dynamic_waiter_cancel(ticket:u64){
    if let Some(r)=REGISTRY.get(){if let Ok(mut s)=r.state.lock(){s.waiters.remove(&ticket);}}
}
fn close(conn:Conn){if conn!=0{unsafe{pr_pg_close_physical(conn)}}}
fn dec(s:&mut State,n:usize){s.used=s.used.checked_sub(n).unwrap_or_else(||std::process::abort());}
pub(crate) fn enabled()->bool{REGISTRY.get().is_some()}
#[no_mangle] pub extern "C" fn pr_pg_dynamic_enable(max:usize)->i32{
    if !(1..=256).contains(&max){return 0}
    let mut seed=[0u8;32];
    if getrandom::getrandom(&mut seed).is_err(){return 0}
    let secret=hmac::Key::new(hmac::HMAC_SHA256,&seed);seed.zeroize();
    let async_mode=std::env::var("TENSEKAI_CI_DYNAMIC_DB_ISEKAI").as_deref()==Ok("1")&&std::env::var("GITHUB_ACTIONS").as_deref()==Ok("true");
    i32::from(REGISTRY.set(Registry{secret,max,async_mode,ready:Condvar::new(),capacity:Condvar::new(),reused:AtomicU64::new(0),state:Mutex::new(State{
        generation:0,next:1000,used:0,keys:HashMap::new(),entries:HashMap::new(),created:0,resets:0,discarded:0,
        reset_pending:VecDeque::new(),reset_inflight:0,reset_stop:false,async_submitted:0,async_completed:0,waiters:HashMap::new(),next_waiter:0,classic_waiters:0,
    })}).is_ok())
}
fn remove_empty(s:&mut State){
    let empty=s.entries.iter().filter_map(|(id,e)|e.empty().then_some(*id)).collect::<Vec<_>>();
    for id in empty{if let Some(e)=s.entries.remove(&id){if s.keys.get(&e.key)==Some(&id){s.keys.remove(&e.key);}}}
}
fn align(s:&mut State,generation:u64){
    if s.generation==generation{return}
    let mut n=0;
    for e in s.entries.values_mut(){
        e.retired=true;
        for v in e.idle.drain(..){close(v.conn);n+=1;}
    }
    dec(s,n);s.keys.clear();s.generation=generation;remove_empty(s);wake_waiters(s);
}
fn expire(s:&mut State){
    let mut n=0;
    for e in s.entries.values_mut(){
        let retired=e.retired;
        e.idle.retain(|v|{
            if retired||v.birth.elapsed()>=Duration::from_secs(300)||v.since.elapsed()>=Duration::from_secs(60){close(v.conn);n+=1;false}else{true}
        });
    }
    dec(s,n);remove_empty(s);if n>0{wake_waiters(s)}
}
// Capacity transfer only: close the oldest reset idle connection from
// another identity, then release its physical slot. No session is transferred.
fn evict_other_idle(s:&mut State,requesting:Option<usize>)->bool{
    let candidate=s.entries.iter().filter(|(id,_)|Some(**id)!=requesting)
        .flat_map(|(id,e)|e.idle.iter().enumerate().map(move |(i,v)|(*id,i,v.since)))
        .min_by_key(|(_,_,at)|*at);
    let Some((id,index,_))=candidate else{return false};
    let v=s.entries.get_mut(&id).expect("PG eviction entry").idle.swap_remove(index);
    close(v.conn);dec(s,1);s.discarded+=1;
    true
}
pub(crate) fn sweep(){
    if let Some(r)=REGISTRY.get(){if let Ok(mut s)=r.state.lock(){let before=(s.generation,s.used);align(&mut s,db_scope::observer_generation());expire(&mut s);if before!=(s.generation,s.used)&&s.classic_waiters!=0{r.capacity.notify_all();}}}
}
fn key(r:&Registry,scope:db_scope::Scope,fields:&[&[u8]])->Key{
    let mut h=hmac::Context::with_key(&r.secret);h.update(b"tensekai.pg.classic.v1");
    h.update(&scope.app);h.update(&scope.generation.to_be_bytes());
    for v in fields{h.update(&(v.len() as u64).to_be_bytes());h.update(v);}
    let mut key=[0;32];key.copy_from_slice(h.sign().as_ref());key
}
fn classic_capacity_wait<'a>(r:&'a Registry,mut s:std::sync::MutexGuard<'a,State>,deadline:&mut Option<Instant>,timeout:&[u8])->Option<std::sync::MutexGuard<'a,State>>{
    // The lock prevents a missed wake between detecting saturation and
    // blocking. A bounded number of sleepers avoids unbounded queue memory.
    if s.classic_waiters>=256{return None}
    let end=*deadline.get_or_insert_with(||{
        let seconds=std::str::from_utf8(timeout).ok().and_then(|x|x.parse::<u64>().ok()).unwrap_or(3).clamp(1,3);
        Instant::now()+Duration::from_secs(seconds)
    });
    let remaining=end.checked_duration_since(Instant::now())?;
    if remaining.is_zero(){return None}
    s.classic_waiters+=1;
    let (mut next,wait)=r.capacity.wait_timeout(s,remaining).ok()?;
    next.classic_waiters=next.classic_waiters.checked_sub(1).expect("dynamic PG classic waiters");
    if wait.timed_out(){None}else{Some(next)}
}
#[no_mangle] pub unsafe extern "C" fn pr_pg_dynamic_checkout(user:*const c_char,password:*const c_char,db:*const c_char,timeout:*const c_char,encoding:*const c_char,id_out:*mut usize,conn_out:*mut usize)->i32{
    if [user,password,db,timeout,encoding].iter().any(|p|p.is_null())||id_out.is_null()||conn_out.is_null(){return 0}
    let Some(r)=REGISTRY.get()else{return 0};let Some(scope)=db_scope::current()else{return 0};
    let fields=[user,password,db,timeout,encoding].map(|p|unsafe{CStr::from_ptr(p)}.to_bytes());
    if fields[0].is_empty()||fields[1].is_empty()||fields[2].is_empty()||fields[0].len()>128||fields[1].len()>1024||fields[2].len()>128||fields[3].len()>2||fields[4].len()>4{return 0}
    let lookup=key(r,scope,&fields);
    let Ok(mut s)=r.state.lock()else{return 0};
    // Classic owners block only when the native physical budget is actually
    // exhausted. The asynchronous Isekai eventfd scheduler is unchanged.
    // Bound queue time by the existing 3s cooperative limit and caller's timeout.
    // No extra kernel operation, clock read or alternate auth on warm checkout.
    let mut deadline=None;
    'checkout: loop{
        if s.reset_stop||!db_scope::still_current(scope){return 0}
        if s.generation!=scope.generation{
            align(&mut s,scope.generation);
            if s.classic_waiters!=0{r.capacity.notify_all();}
        }
        let id=if let Some(id)=s.keys.get(&lookup).copied(){id}else{
            if s.entries.len()>=512{expire(&mut s);}
            if s.used>=r.max{evict_other_idle(&mut s,None);remove_empty(&mut s);}
            if s.entries.len()>=512||s.next>=i32::MAX as usize{return 0}
            if s.used>=r.max{
                if r.async_mode{return 3}
                let Some(next)=classic_capacity_wait(r,s,&mut deadline,fields[3])else{return 0};
                s=next;continue 'checkout
            }
            let id=s.next;s.next+=1;
            s.keys.insert(lookup,id);
            s.entries.insert(id,Entry{key:lookup,generation:scope.generation,retired:false,idle:Vec::new(),active:HashMap::new(),releasing:HashMap::new(),pending:0});
            id
        };
        loop{
            let idle=s.entries.get_mut(&id).and_then(|e|e.idle.pop());
            let Some(v)=idle else{break};
            if v.birth.elapsed()>=Duration::from_secs(300)||v.since.elapsed()>=Duration::from_secs(60){close(v.conn);dec(&mut s,1);continue}
            s.entries.get_mut(&id).expect("PG entry").active.insert(v.conn,Active{birth:v.birth,tainted:false});
            unsafe{*id_out=id;*conn_out=v.conn};return 2
        }
        if s.used>=r.max{evict_other_idle(&mut s,Some(id));}
        if s.used>=r.max{
            remove_empty(&mut s);
            if r.async_mode{return 3}
            let Some(next)=classic_capacity_wait(r,s,&mut deadline,fields[3])else{return 0};
            s=next;continue 'checkout
        }
        s.entries.get_mut(&id).expect("PG entry").pending+=1;s.used+=1;
        unsafe{*id_out=id;*conn_out=0};return 1
    }
}
// Success is called only after libpq reports a real password-authenticated
// upstream connection. No unverified idle connection is published.
#[no_mangle] pub extern "C" fn pr_pg_dynamic_new_done(id:usize,conn:usize)->i32{
    let Some(r)=REGISTRY.get()else{close(conn);return 0};
    let Ok(mut s)=r.state.lock()else{close(conn);return 0};
    let Some(e)=s.entries.get_mut(&id)else{close(conn);std::process::abort()};
    e.pending=e.pending.checked_sub(1).unwrap_or_else(||std::process::abort());
    if conn==0||e.retired||e.generation!=db_scope::observer_generation(){
        close(conn);dec(&mut s,1);s.discarded+=1;remove_empty(&mut s);wake_waiters(&s);if s.classic_waiters!=0{r.capacity.notify_all();}return 0
    }
    e.active.insert(conn,Active{birth:Instant::now(),tainted:false});s.created+=1;1
}
#[no_mangle] pub extern "C" fn pr_pg_dynamic_reused(){
    if let Some(r)=REGISTRY.get(){r.reused.fetch_add(1,Ordering::Relaxed);}
}
pub(crate) fn taint(conn:usize)->bool{
    if let Some(r)=REGISTRY.get(){if let Ok(mut s)=r.state.lock(){for e in s.entries.values_mut(){if let Some(v)=e.active.get_mut(&conn){v.tainted=true;return true}}}}
    false
}
pub(crate) fn wait_lease(conn:usize)->Option<i32>{
    let r=REGISTRY.get()?;let s=r.state.lock().ok()?;
    for e in s.entries.values(){if let Some(v)=e.active.get(&conn){return Some(i32::from(!v.tainted&&!e.retired))}}
    None
}
#[no_mangle] pub extern "C" fn pr_pg_dynamic_begin_release(conn:usize)->i32{
    let Some(r)=REGISTRY.get()else{return 0};let Ok(mut s)=r.state.lock()else{return 0};
    for (id,e) in &mut s.entries{
        if let Some(v)=e.active.remove(&conn){
            e.releasing.insert(conn,v.birth);
            return if v.tainted||e.retired||e.generation!=db_scope::observer_generation(){-(*id as i32)}else{*id as i32}
        }
    }
    0
}
// The C owner has completed the existing confirmed DISCARD ALL reset,
// or marked the handle for disposal. This function owns the live handle:
// remove its releasing record before closing it so allocator address reuse
// cannot collide with an outstanding release. Retired handles cannot become
// reusable even if their reset raced a deployment.
#[no_mangle] pub extern "C" fn pr_pg_dynamic_return(id:usize,original:usize,clean:i32){
    let Some(r)=REGISTRY.get()else{close(original);return};
    let Ok(mut s)=r.state.lock()else{close(original);return};
    return_locked(&mut s,id,original,clean);
    if s.classic_waiters!=0{r.capacity.notify_all();}
}
// Single publication lock: reset completion accounting and the acknowledged
// idle/discard transition are committed together.
fn return_locked(s:&mut State,id:usize,original:usize,clean:i32){
    let Some(e)=s.entries.get_mut(&id)else{close(original);std::process::abort()};
    let birth=e.releasing.remove(&original).unwrap_or_else(||std::process::abort());
    if clean!=0&&!e.retired&&e.generation==db_scope::observer_generation()&&birth.elapsed()<Duration::from_secs(300){
        e.idle.push(Idle{conn:original,birth,since:Instant::now()});s.resets+=1;
    }else{
        close(original);dec(s,1);s.discarded+=1;
        remove_empty(s);
    }
    wake_waiters(s);
}
pub(crate) fn shutdown(){
    stop_resetters();
    if let Some(r)=REGISTRY.get(){if let Ok(mut s)=r.state.lock(){
        let used=s.used;
        align(&mut s,0);
        println!("PG_DYNAMIC_CLASSIC_STATS physical_at_shutdown={} created={} reused={} reset={} discarded={} drained={}",used,s.created,r.reused.load(Ordering::Relaxed),s.resets,s.discarded,s.used==0);
        println!("PG_DYNAMIC_ASYNC_RESET submitted={} completed={} pending={} inflight={} waiters={}",s.async_submitted,s.async_completed,s.reset_pending.len(),s.reset_inflight,s.waiters.len());
        assert_eq!(s.async_submitted,s.async_completed);assert!(s.reset_pending.is_empty()&&s.reset_inflight==0&&s.waiters.is_empty()&&s.classic_waiters==0);
        assert_eq!(s.used,0,"automatic PG physical sessions not drained");
    }}
}
