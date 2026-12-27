//! Opt-in owner-thread readiness broker. No Zend pointers cross threads.
//! This is not an independent Zend request context or a database driver.
use std::{cell::RefCell, collections::HashMap, io, os::fd::{AsRawFd, FromRawFd, OwnedFd}, sync::{atomic::{AtomicU64,Ordering},mpsc}, time::{Duration,Instant}};
use tokio::{io::{unix::AsyncFd,Interest},runtime::Handle,task::JoinHandle};
const MAX_WATCHES:usize=64;
const MAX_DB_OPERATIONS:usize=32;
const MAX_MS:u64=10_000;
static NEXT:AtomicU64=AtomicU64::new(1);
fn ticket()->Option<u64>{NEXT.fetch_update(Ordering::Relaxed,Ordering::Relaxed,|n|if n<i64::MAX as u64{Some(n+1)}else{None}).ok()}
#[derive(Clone,Copy,Debug,PartialEq,Eq)]
struct Completion { scope:u64, id:u64, status:i32, value:Option<i64> }
struct Pending { task:JoinHandle<()>, database:bool }
struct Scope {
    id:u64,
    rt:Handle,
    tx:mpsc::Sender<Completion>,
    rx:mpsc::Receiver<Completion>,
    watches:HashMap<u64,Pending>,
    db:Option<DbPools>,
    sealed:bool,
    issued:usize,
}
thread_local! {static ACTIVE:RefCell<Option<Scope>>=const {RefCell::new(None)};}
pub struct RequestGuard { id:u64, _owner:std::marker::PhantomData<std::rc::Rc<()>> }
impl RequestGuard {
    pub fn begin(rt:Handle)->Option<Self>{Self::begin_with_db(rt,None)}
    pub fn begin_with_db(rt:Handle,db:Option<DbPools>)->Option<Self>{
        ACTIVE.with(|s|{
            let mut s=s.borrow_mut();
            if s.is_some(){return None}
            let id=ticket()?;let (tx,rx)=mpsc::channel();
            *s=Some(Scope{id,rt,tx,rx,watches:HashMap::new(),db,sealed:false,issued:0});
            Some(Self{id,_owner:std::marker::PhantomData})
        })
    }
}
impl Scope {
    fn seal(&mut self){
        if self.sealed{return}
        self.sealed=true;
        for pending in self.watches.values(){if !pending.database{pending.task.abort();}}
        // Complete bounded submitted DB work; abort only readiness tasks.
        // The scope remains sealed through Zend cleanup.
        self.rt.block_on(async{for (_,pending) in self.watches.drain(){let _=pending.task.await;}});
        while self.rx.try_recv().is_ok(){}
    }
    fn can_submit(&self)->bool{
        // Bound total tickets as well as simultaneous watches: repeated
        // cancel/submit cannot grow the unconsumed completion queue without limit.
        !self.sealed&&self.watches.len()<MAX_WATCHES&&self.issued<4096
    }
}
impl Drop for RequestGuard {
    fn drop(&mut self){
        let mut scope=ACTIVE.with(|s|s.borrow_mut().take()).expect("missing Isekai I/O owner");
        assert_eq!(scope.id,self.id,"Isekai I/O owner mismatch");
        scope.seal();
    }
}
fn scope_id()->u64{ACTIVE.with(|s|s.borrow().as_ref().filter(|s|!s.sealed).map_or(0,|s|s.id))}
fn seal_current(){
    ACTIVE.with(|cell|{if let Some(s)=cell.borrow_mut().as_mut(){s.seal();}});
}
fn dup_socket(fd:i32)->io::Result<OwnedFd>{
    let flags=unsafe{libc::fcntl(fd,libc::F_GETFL)};
    if flags<0||flags&libc::O_NONBLOCK==0{return Err(io::Error::new(io::ErrorKind::InvalidInput,"nonblocking socket required"))}
    let mut kind:libc::c_int=0;let mut len=std::mem::size_of_val(&kind) as libc::socklen_t;
    if unsafe{libc::getsockopt(fd,libc::SOL_SOCKET,libc::SO_TYPE,(&mut kind as *mut libc::c_int).cast(),&mut len)}!=0||kind!=libc::SOCK_STREAM{return Err(io::Error::new(io::ErrorKind::InvalidInput,"stream socket required"))}
    let dup=unsafe{libc::fcntl(fd,libc::F_DUPFD_CLOEXEC,0)};
    if dup<0{return Err(io::Error::last_os_error())}
    Ok(unsafe{OwnedFd::from_raw_fd(dup)})
}
fn watch(fd:i32,ms:u64)->Option<u64>{
    if ms==0||ms>MAX_MS{return None}
    ACTIVE.with(|cell|{
        let mut cell=cell.borrow_mut();let s=cell.as_mut()?;
        if !s.can_submit(){return None}
        let fd=dup_socket(fd).ok()?;let id=ticket()?;let scope=s.id;let tx=s.tx.clone();
        let handle=s.rt.spawn(async move{
            // The duplicated OwnedFd stays valid until AsyncFd deregisters
            // it; the original PHP socket may close independently.
            // SAFETY: this independent OwnedFd is moved into the registration;
            // the original PHP descriptor can close without replacing it.
            let status=match unsafe{AsyncFd::register_with_interest(fd,Interest::READABLE)}{
                Ok(sock)=>match tokio::time::timeout(Duration::from_millis(ms),sock.readable()).await{
                    Ok(Ok(_))=>1,Ok(Err(_))=>-1,Err(_)=>0
                },
                Err(_)=>-1
            };
            let _=tx.send(Completion{scope,id,status,value:None});
        });
        s.watches.insert(id,Pending{task:handle,database:false});s.issued+=1;Some(id)
    })
}
fn next(ms:u64)->Option<Completion>{
    if ms==0||ms>MAX_MS{return None}
    ACTIVE.with(|cell|{
        let mut cell=cell.borrow_mut();let s=cell.as_mut()?;
        let deadline=Instant::now()+Duration::from_millis(ms);
        while !s.watches.is_empty(){
            let c=s.rx.recv_timeout(deadline.saturating_duration_since(Instant::now())).ok()?;
            if c.scope!=s.id{continue}
            if let Some(pending)=s.watches.remove(&c.id){
                // Completion contains only IDs/status. Join before releasing the slot.
                if s.rt.block_on(pending.task).is_err(){return Some(Completion{status:-1,..c})}
                return Some(c)
            }
        }
        None
    })
}
fn cancel(id:u64)->bool{
    ACTIVE.with(|cell|{
        let mut cell=cell.borrow_mut();let Some(s)=cell.as_mut() else{return false};
        let Some(pending)=s.watches.remove(&id) else{return false};
        if !pending.database{pending.task.abort();}
        // A submitted SQL command is never replayed or abandoned mid-reset.
        let _=s.rt.block_on(pending.task);true
    })
}
#[no_mangle]
pub extern "C" fn pr_isekai_io_watch(fd:i32,ms:u64)->i64{watch(fd,ms).map_or(-1,|n|n as i64)}
#[no_mangle]
pub extern "C" fn pr_isekai_io_next(ms:u64,status:*mut i32,has_value:*mut i32,value:*mut i64)->i64{
    if status.is_null()||has_value.is_null()||value.is_null(){return -1}
    match next(ms){Some(c)=>{unsafe{*status=c.status;*has_value=i32::from(c.value.is_some());*value=c.value.unwrap_or(0)};c.id as i64},None=>0}
}
#[no_mangle]
pub extern "C" fn pr_isekai_scope_active()->i32{i32::from(scope_id()!=0)}
#[no_mangle]
pub extern "C" fn pr_isekai_scope_id()->u64{scope_id()}
#[no_mangle]
pub extern "C" fn pr_isekai_scope_seal(){seal_current()}
#[no_mangle]
pub extern "C" fn pr_isekai_db_submit(engine:i32,key:i64,count:i32,canary:i32)->i64{db_submit(engine,key,count,canary==1).map_or(-1,|v|v as i64)}
#[no_mangle]
pub extern "C" fn pr_isekai_io_cancel(id:u64)->i32{i32::from(cancel(id))}

// Explicit, bounded diagnostic lookup, not a transparent PDO hook.
// Both existing connection managers retain their own reset/discard policy.
#[derive(Clone)]
pub struct DbPools {
    mysql:Option<tensekai_runtime::mysql::ConnectionManager>,
    pg:Option<tensekai_runtime::postgres::Pool>,
}
impl DbPools {
    pub fn from_env()->Result<Option<Self>,Box<dyn std::error::Error>>{
        let mysql=match std::env::var("TENSEKAI_EXPERIMENTAL_ISEKAI_MYSQL_URL"){
            Ok(url)=>Some(tensekai_runtime::mysql::ConnectionManager::new(&url,tensekai_runtime::mysql::PoolConfig{min:0,max:4,acquire_timeout:Duration::from_secs(2),idle_ttl:Duration::from_secs(30)})?),
            Err(std::env::VarError::NotPresent)=>None,Err(e)=>return Err(e.into())
        };
        let pg=match std::env::var("TENSEKAI_EXPERIMENTAL_ISEKAI_PG_ADDR"){
            Ok(addr)=>Some(tensekai_runtime::postgres::Pool::new(addr.parse()?,&std::env::var("TENSEKAI_EXPERIMENTAL_ISEKAI_PG_USER")?,&std::env::var("TENSEKAI_EXPERIMENTAL_ISEKAI_PG_PASSWORD")?,&std::env::var("TENSEKAI_EXPERIMENTAL_ISEKAI_PG_DATABASE")?,4,Duration::from_secs(2))?),
            Err(std::env::VarError::NotPresent)=>None,Err(e)=>return Err(e.into())
        };
        if mysql.is_none()&&pg.is_none(){Ok(None)}else{Ok(Some(Self{mysql,pg}))}
    }
    // One exclusive physical lease for the complete ordered batch. These
    // are fixed diagnostic operations, not an arbitrary SQL or PDO API.
    // Canary writes are always rolled back; no user write is retried.
    async fn lookup(&self,engine:i32,key:i64,count:i32,canary:bool)->Option<i64>{
        let end=key.checked_add(i64::from(count))?;
        match engine{
            1=>{
                use mysql_async::prelude::Queryable;
                let mut lease=self.mysql.as_ref()?.acquire().await.ok()?;
                let result=tokio::time::timeout(Duration::from_secs(2),async{
                    let conn=lease.connection();
                    if canary{
                        conn.query_drop("START TRANSACTION").await.ok()?;
                        let v=conn.exec_first::<i64,_,_>("SELECT val FROM isekai_probe WHERE id = ? FOR UPDATE",(key,)).await.ok()??;
                        if v!=key*11{return None}
                        conn.exec_drop("UPDATE isekai_probe SET val = val + 1 WHERE id = ?",(key,)).await.ok()?;
                        let changed=conn.exec_first::<i64,_,_>("SELECT val FROM isekai_probe WHERE id = ?",(key,)).await.ok()??;
                        if changed!=v+1{return None}
                        conn.query_drop("ROLLBACK").await.ok()?;
                    }
                    let stmt=conn.prep("SELECT val FROM isekai_probe WHERE id = ?").await.ok()?;
                    let mut sum=0i64;
                    for k in key..end{
                        let v=conn.exec_first::<i64,_,_>(&stmt,(k,)).await.ok()??;
                        if v!=k*11{return None}
                        sum=sum.checked_add(v)?;
                    }
                    conn.close(stmt).await.ok()?;Some(sum)
                }).await;
                match result{
                    Ok(Some(v))=>Some(v),
                    _=>{let _=tokio::time::timeout(Duration::from_secs(2),lease.discard()).await;None}
                }
            },
            2=>{
                let lease=self.pg.as_ref()?.acquire().await.ok()?;
                let result=tokio::time::timeout(Duration::from_secs(2),async{
                    let client=lease.client();
                    if canary{
                        client.batch_execute("BEGIN").await.ok()?;
                        let v=client.query_one("SELECT val FROM isekai_probe WHERE id = $1 FOR UPDATE",&[&key]).await.ok()?.try_get::<_,i64>(0).ok()?;
                        if v!=key*11{return None}
                        if client.execute("UPDATE isekai_probe SET val = val + 1 WHERE id = $1",&[&key]).await.ok()?!=1{return None}
                        let changed=client.query_one("SELECT val FROM isekai_probe WHERE id = $1",&[&key]).await.ok()?.try_get::<_,i64>(0).ok()?;
                        if changed!=v+1{return None}
                        client.batch_execute("ROLLBACK").await.ok()?;
                    }
                    let stmt=client.prepare("SELECT val FROM isekai_probe WHERE id = $1").await.ok()?;
                    let mut sum=0i64;
                    for k in key..end{
                        let v=client.query_one(&stmt,&[&k]).await.ok()?.try_get::<_,i64>(0).ok()?;
                        if v!=k*11{return None}
                        sum=sum.checked_add(v)?;
                    }
                    Some(sum)
                }).await;
                match result{
                    Ok(Some(v))=>{lease.release().await.ok()?;Some(v)},
                    _=>{lease.discard();None}
                }
            },
            _=>None
        }
    }
}

fn db_submit(engine:i32,key:i64,count:i32,canary:bool)->Option<u64>{
    if !(1..=2).contains(&engine)||!(1..=8).contains(&key)||!(1..=8).contains(&count)||key+i64::from(count)>9||(canary&&count!=1){return None}
    ACTIVE.with(|cell|{
        let mut cell=cell.borrow_mut();let s=cell.as_mut()?;
        if !s.can_submit(){return None}
        if s.watches.values().filter(|p|p.database).count()>=MAX_DB_OPERATIONS{return None}
        let pools=s.db.clone()?;
        if (engine==1&&pools.mysql.is_none())||(engine==2&&pools.pg.is_none()){return None}
        let id=ticket()?;let scope=s.id;let tx=s.tx.clone();
        let task=s.rt.spawn(async move{
            let value=pools.lookup(engine,key,count,canary).await;
            let _=tx.send(Completion{scope,id,status:if value.is_some(){1}else{-1},value});
        });
        s.watches.insert(id,Pending{task,database:true});s.issued+=1;Some(id)
    })
}

#[cfg(test)]
mod tests{
    use super::*;
    use std::{io::{Read,Write},os::unix::net::UnixStream};
    #[test]
    fn readiness_owner_cancel_and_next_request(){
        let rt=tokio::runtime::Builder::new_multi_thread().worker_threads(2).enable_all().build().unwrap();
        let (mut a,mut b)=UnixStream::pair().unwrap();a.set_nonblocking(true).unwrap();
        assert!(watch(a.as_raw_fd(),100).is_none());
        let g=RequestGuard::begin(rt.handle().clone()).unwrap();
        assert!(RequestGuard::begin(rt.handle().clone()).is_none());
        let first=watch(a.as_raw_fd(),1000).unwrap();
        b.write_all(b"x").unwrap();
        let c=next(1000).unwrap();assert_eq!((c.id,c.status),(first,1));
        let mut byte=[0];a.read_exact(&mut byte).unwrap();assert_eq!(byte,[b'x']);
        let timeout=watch(a.as_raw_fd(),10).unwrap();let c=next(1000).unwrap();assert_eq!((c.id,c.status),(timeout,0));
        let old=watch(a.as_raw_fd(),1000).unwrap();assert!(cancel(old));assert!(!cancel(old));
        let pending=watch(a.as_raw_fd(),1000).unwrap();drop(g);
        let _g=RequestGuard::begin(rt.handle().clone()).unwrap();assert!(!cancel(pending));
        assert!(next(10).is_none());let new=watch(a.as_raw_fd(),1000).unwrap();assert!(new>pending);
        b.write_all(b"y").unwrap();let c=next(1000).unwrap();assert_eq!((c.id,c.status),(new,1));
        a.read_exact(&mut byte).unwrap();assert_eq!(byte,[b'y']);
    }
    #[test]
    fn seal_before_zend_teardown_and_unique_generation(){
        let rt=tokio::runtime::Builder::new_multi_thread().worker_threads(2).enable_all().build().unwrap();
        let (a,_b)=UnixStream::pair().unwrap();a.set_nonblocking(true).unwrap();
        let g=RequestGuard::begin(rt.handle().clone()).unwrap();let old=scope_id();
        let id=watch(a.as_raw_fd(),1000).unwrap();
        seal_current();seal_current();
        assert_eq!(scope_id(),0);assert!(!cancel(id));assert!(next(10).is_none());
        assert!(watch(a.as_raw_fd(),1000).is_none());
        assert!(RequestGuard::begin(rt.handle().clone()).is_none());drop(g);
        let _g=RequestGuard::begin(rt.handle().clone()).unwrap();assert!(scope_id()>old);
        assert!(watch(a.as_raw_fd(),1000).unwrap()>id);
    }
    #[test]
    fn bounded_and_thread_affine(){
        let rt=tokio::runtime::Builder::new_multi_thread().worker_threads(2).enable_all().build().unwrap();
        let (a,_b)=UnixStream::pair().unwrap();
        let _g=RequestGuard::begin(rt.handle().clone()).unwrap();
        assert!(watch(a.as_raw_fd(),100).is_none());a.set_nonblocking(true).unwrap();
        let fd=a.as_raw_fd();let ids:Vec<_>=(0..MAX_WATCHES).map(|_|watch(fd,1000).unwrap()).collect();
        assert!(watch(fd,1000).is_none());
        let id=ids[0];std::thread::spawn(move||{assert!(!cancel(id));assert!(watch(fd,100).is_none())}).join().unwrap();
        for id in ids{assert!(cancel(id));}
    }
}
