use tensekai_runtime::postgres::{Pool,PoolError};
use std::time::Duration;
fn pool(max:usize)->Pool {
    Pool::new("127.0.0.1:15432".parse().unwrap(),"tensekai_ci","tensekai-runtime-ci-test-only","tensekai_ci",max,Duration::from_secs(3)).unwrap()
}
#[tokio::test]
#[ignore = "requires disposable PostgreSQL"]
async fn native_reset_and_concurrency(){
    let p=pool(1);
    let lease=p.acquire().await.unwrap();
    let pid:i32=lease.client().query_one("SELECT pg_backend_pid()",&[]).await.unwrap().get(0);
    lease.client().batch_execute("CREATE TEMP TABLE tensekai_canary(value int); SET application_name='private_canary'; PREPARE tensekai_probe AS SELECT 1; SELECT pg_advisory_lock(913824); BEGIN; INSERT INTO tensekai_canary VALUES (1);").await.unwrap();
    lease.release().await.unwrap();
    let lease=p.acquire().await.unwrap();
    let row=lease.client().query_one("SELECT pg_backend_pid(), current_setting('application_name') <> 'private_canary', to_regclass('pg_temp.tensekai_canary') IS NULL, NOT EXISTS (SELECT 1 FROM pg_prepared_statements WHERE name='tensekai_probe'), NOT EXISTS (SELECT 1 FROM pg_locks WHERE locktype='advisory' AND pid=pg_backend_pid())",&[]).await.unwrap();
    assert_eq!(pid,row.get::<_,i32>(0));
    for i in 1..5 {assert!(row.get::<_,bool>(i));}
    lease.client().batch_execute("BEGIN; SELECT 1/0").await.unwrap_err();
    lease.release().await.unwrap();
    let lease=p.acquire().await.unwrap();
    assert_eq!(pid,lease.client().query_one("SELECT pg_backend_pid()",&[]).await.unwrap().get::<_,i32>(0));
    let hold=p.acquire().await;
    assert!(matches!(hold,Err(PoolError::Timeout)));
    // Abandoned lease is discarded, not returned without reset.
    drop(lease);
    let replacement=p.acquire().await.unwrap();
    assert_ne!(pid,replacement.client().query_one("SELECT pg_backend_pid()",&[]).await.unwrap().get::<_,i32>(0));
    replacement.release().await.unwrap();
    let p=pool(4);
    let mut tasks=vec![];
    for _ in 0..16 {
        let p=p.clone();
        tasks.push(tokio::spawn(async move {
            for _ in 0..10 {
                let l=p.acquire().await.unwrap();
                assert_eq!(l.client().query_one("SELECT 42",&[]).await.unwrap().get::<_,i32>(0),42);
                l.release().await.unwrap();
            }
        }));
    }
    for task in tasks {task.await.unwrap();}
    println!("POSTGRES_NATIVE_POOL_OK reuse rollback discard temp table prepared lock bounded checkout concurrent");
}
