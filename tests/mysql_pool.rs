//! Real MySQL integration tests. CI supplies a disposable, isolated database.
//! Never run with a production schema or account.
use mysql_async::prelude::Queryable;
use tensekai_runtime::mysql::{ConnectionManager,PoolConfig,PoolError};
use std::{collections::HashSet,future::{Future,poll_fn},task::Poll,time::{Duration,Instant}};

#[tokio::test(flavor="multi_thread",worker_threads=4)]
#[ignore = "requires disposable MySQL test database and TENSEKAI_TEST_MYSQL_URL"]
async fn mysql_pool_lifecycle() {
    let url=std::env::var("TENSEKAI_TEST_MYSQL_URL").expect("test database URL required");
    let cfg=PoolConfig{min:1,max:1,acquire_timeout:Duration::from_millis(500),..PoolConfig::default()};
    let pool=ConnectionManager::new(&url,cfg).unwrap();
    pool.warmup().await.unwrap();
    let mut first=pool.acquire().await.unwrap();
    let conn=first.connection();
    let id:u64=conn.query_first("SELECT CONNECTION_ID()").await.unwrap().unwrap();
    conn.query_drop("DROP TABLE IF EXISTS tensekai_pool_test").await.unwrap();
    conn.query_drop("CREATE TABLE tensekai_pool_test (id INT PRIMARY KEY, value VARCHAR(64)) ENGINE=InnoDB").await.unwrap();
    conn.query_drop("SET @tensekai_private = 'first-session-secret'").await.unwrap();
    conn.query_drop("CREATE TEMPORARY TABLE tensekai_private_temp (id INT)").await.unwrap();
    conn.query_drop("START TRANSACTION").await.unwrap();
    conn.exec_drop("INSERT INTO tensekai_pool_test VALUES (?,?)",(1,"uncommitted")).await.unwrap();
    let inside: u64=conn.query_first("SELECT COUNT(*) FROM tensekai_pool_test").await.unwrap().unwrap();
    assert_eq!(inside,1);
    assert!(matches!(pool.acquire().await,Err(PoolError::CheckoutTimeout)));
    // Disconnect logical client with an open transaction and session state.
    drop(first);
    let mut second=pool.acquire().await.unwrap();
    let conn=second.connection();
    let id2:u64=conn.query_first("SELECT CONNECTION_ID()").await.unwrap().unwrap();
    assert_eq!(id,id2,"expected physical connection reuse");
    let var:Option<String>=conn.query_first::<Option<String>,_>("SELECT @tensekai_private").await.unwrap().unwrap();
    assert_eq!(var,None);
    assert!(conn.query_drop("SELECT * FROM tensekai_private_temp").await.is_err(),"temporary table leaked");
    let count:u64=conn.query_first("SELECT COUNT(*) FROM tensekai_pool_test").await.unwrap().unwrap();
    assert_eq!(count,0,"uncommitted data leaked");
    conn.query_drop("START TRANSACTION").await.unwrap();
    conn.exec_drop("INSERT INTO tensekai_pool_test VALUES (?,?)",(2,"committed")).await.unwrap();
    conn.query_drop("COMMIT").await.unwrap();
    drop(second);
    let mut third=pool.acquire().await.unwrap();
    let row:(i32,String)=third.connection().exec_first("SELECT id,value FROM tensekai_pool_test WHERE id=?",(2,)).await.unwrap().unwrap();
    assert_eq!(row,(2,"committed".into()));
    third.connection().exec_drop("UPDATE tensekai_pool_test SET value=? WHERE id=?",("updated",2)).await.unwrap();
    let value:String=third.connection().exec_first("SELECT value FROM tensekai_pool_test WHERE id=?",(2,)).await.unwrap().unwrap();
    assert_eq!(value,"updated");
    third.connection().exec_drop("DELETE FROM tensekai_pool_test WHERE id=?",(2,)).await.unwrap();
    third.connection().query_drop("DROP TABLE tensekai_pool_test").await.unwrap();
    third.discard().await.unwrap();
    // A discarded physical connection must not be reused.
    let mut fourth=pool.acquire().await.unwrap();
    let new_id:u64=fourth.connection().query_first("SELECT CONNECTION_ID()").await.unwrap().unwrap();
    assert_ne!(new_id,id);
    drop(fourth);
    pool.shutdown().await.unwrap();

    // Regression: cap waiting work, cancellation releases admission and no
    // abandoned checkout can monopolize a physical session.
    let cfg=PoolConfig{min:1,max:1,acquire_timeout:Duration::from_secs(5),..PoolConfig::default()};
    let bounded=ConnectionManager::new(&url,cfg).unwrap();
    let held=bounded.acquire().await.unwrap();
    // Drive each checkout to Pending on the same task while the sole
    // physical connection is held. This removes timing/scheduling races.
    let mut waiters=Vec::with_capacity(64);
    for _ in 0..64 {
        let mut waiter=Box::pin(bounded.acquire());
        poll_fn(|cx| {
            assert!(matches!(waiter.as_mut().poll(cx),Poll::Pending),
                "checkout must wait while the sole connection is leased");
            Poll::Ready(())
        }).await;
        waiters.push(waiter);
    }
    // Every future now owns an admission permit; the 65th must fail
    // immediately, not wait for a connection or silently bypass the cap.
    assert!(matches!(
        tokio::time::timeout(Duration::from_millis(100),bounded.acquire()).await,
        Ok(Err(PoolError::Overloaded))
    ),"65th checkout did not reject at bounded admission");
    // Cancelling all pending futures must return their permits.
    drop(waiters);
    let mut probe=Box::pin(bounded.acquire());
    poll_fn(|cx| {
        assert!(matches!(probe.as_mut().poll(cx),Poll::Pending),
            "cancelled waiters did not release admission");
        Poll::Ready(())
    }).await;
    drop(probe);
    drop(held);
    let mut next=bounded.acquire().await.unwrap();
    assert_eq!(next.connection().query_first::<u64,_>("SELECT 1").await.unwrap(),Some(1));
    drop(next);
    bounded.shutdown().await.unwrap();

    let cfg=PoolConfig{min:4,max:4,acquire_timeout:Duration::from_secs(10),..PoolConfig::default()};
    let pool=ConnectionManager::new(&url,cfg).unwrap();
    pool.warmup().await.unwrap();
    let start=Instant::now();
    let mut tasks=Vec::new();
    for client in 0..32u64 {
        let pool=pool.clone();
        tasks.push(tokio::spawn(async move {
            let mut ids=HashSet::new();
            for round in 0..250u64 {
                let mut lease=pool.acquire().await.unwrap();
                let c=lease.connection();
                let result:(u64,u64)=c.exec_first("SELECT CONNECTION_ID(), CAST(? AS UNSIGNED)",(client*250+round,)).await.unwrap().unwrap();
                assert_eq!(result.1,client*250+round);
                ids.insert(result.0);
                drop(lease);
            }
            ids
        }));
    }
    let mut ids=HashSet::new();
    for task in tasks { ids.extend(task.await.unwrap()); }
    assert!(ids.len()<=4 && !ids.is_empty(),"pool exceeded physical connection limit: {ids:?}");
    let elapsed=start.elapsed().as_secs_f64();
    println!("MYSQL_POOL_OK sessions=8000 physical_connections={} elapsed_s={elapsed:.3} sessions_per_s={:.2}",ids.len(),8000.0/elapsed);
    pool.shutdown().await.unwrap();
}

#[tokio::test(flavor="multi_thread",worker_threads=4)]
#[ignore = "requires disposable MySQL test database and TENSEKAI_TEST_MYSQL_URL"]
async fn concurrent_session_reset() {
    let url=std::env::var("TENSEKAI_TEST_MYSQL_URL").expect("test database URL required");
    let cfg=PoolConfig{min:4,max:4,acquire_timeout:Duration::from_secs(10),..PoolConfig::default()};
    let pool=ConnectionManager::new(&url,cfg).unwrap();
    pool.warmup().await.unwrap();
    let mut tasks=Vec::new();
    for client in 0..32u64 {
        let p=pool.clone();
        tasks.push(tokio::spawn(async move {
            for round in 0..100u64 {
                let mut lease=p.acquire().await.unwrap();
                let c=lease.connection();
                let prev:Option<String>=c.query_first::<Option<String>,_>("SELECT @tensekai_isolation_token").await.unwrap().unwrap();
                assert!(prev.is_none(),"session variable leaked");
                let token=client*100+round;
                c.exec_drop("SET @tensekai_isolation_token = ?",(token,)).await.unwrap();
                let own:u64=c.query_first("SELECT @tensekai_isolation_token").await.unwrap().unwrap();
                assert_eq!(own,token);
                c.query_drop("START TRANSACTION").await.unwrap();
                // Deliberately abandon the transaction. Check next lease is clean.
                drop(lease);
            }
        }));
    }
    for t in tasks {t.await.unwrap();}
    let mut l=pool.acquire().await.unwrap();
    let prev:Option<String>=l.connection().query_first::<Option<String>,_>("SELECT @tensekai_isolation_token").await.unwrap().unwrap();
    assert!(prev.is_none());
    drop(l);
    pool.shutdown().await.unwrap();
    println!("MYSQL_ISOLATION_OK sessions=3200 clients=32");
}
