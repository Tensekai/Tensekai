//! Administrator-owned, per-process native pool configuration. Static
//! partitioning bounds the SUM of physical limits, including idle/reset.
use std::{collections::HashSet,io,time::Duration};
pub const MAX_PROFILES:usize=16;
pub fn bad()->io::Error{io::Error::new(io::ErrorKind::InvalidInput,"invalid native database pool configuration")}
pub fn value(key:&str)->io::Result<String>{std::env::var(key).map_err(|_|bad())}
pub fn optional(key:&str)->io::Result<Option<String>>{match std::env::var(key){Ok(v)=>Ok(Some(v)),Err(std::env::VarError::NotPresent)=>Ok(None),Err(_)=>Err(bad())}}
pub fn number(key:&str,min:usize,max:usize,default:Option<usize>)->io::Result<usize>{
    match optional(key)?{Some(v) if !v.is_empty()&&v.bytes().all(|b|b.is_ascii_digit())=>v.parse::<usize>().ok().filter(|v|(min..=max).contains(v)).ok_or_else(bad),None=>default.ok_or_else(bad),_=>Err(bad())}
}
pub fn multi()->bool{["TENSEKAI_MYSQL_POOL_COUNT","TENSEKAI_PG_POOL_COUNT","TENSEKAI_DB_POOL_MAX_TOTAL"].iter().any(|k|std::env::var_os(k).is_some())||std::env::vars_os().any(|(k,_)|k.to_str().is_some_and(|k|k.starts_with("TENSEKAI_MYSQL_POOL_")||k.starts_with("TENSEKAI_PG_POOL_")&&k!="TENSEKAI_PG_POOL_DSN"&&k!="TENSEKAI_PG_POOL_SIZE"))}
pub fn key(engine:&str,i:usize,field:&str)->String{format!("TENSEKAI_{engine}_POOL_{i}_{field}")}
pub fn count(engine:&str)->io::Result<usize>{number(&format!("TENSEKAI_{engine}_POOL_COUNT"),0,MAX_PROFILES,Some(0))}
pub fn idle(engine:&str,i:usize)->io::Result<Duration>{Ok(Duration::from_secs(number(&key(engine,i,"IDLE_SECONDS"),1,3600,Some(60))? as u64))}
#[derive(Clone,Copy)]
pub struct KeepAlive{pub interval:Duration,pub deadline:Duration,pub warm:usize}
pub fn mysql_keepalive(index:Option<usize>,max:usize)->io::Result<Option<KeepAlive>>{
    keepalive("MYSQL",index,max)
}
pub fn pg_keepalive(index:Option<usize>,max:usize)->io::Result<Option<KeepAlive>>{
    keepalive("PG",index,max)
}
fn keepalive(engine:&str,index:Option<usize>,max:usize)->io::Result<Option<KeepAlive>>{
    let field=|name:&str|match index{Some(i)=>key(engine,i,name),None=>format!("TENSEKAI_NATIVE_{engine}_{name}")};
    let seconds=number(&field("KEEPALIVE_SECONDS"),0,3600,Some(30))?;
    let warm=number(&field("KEEPALIVE_WARM"),0,max,Some(usize::from(seconds!=0)))?;
    let ms=number(&field("KEEPALIVE_TIMEOUT_MS"),10,10000,Some(2000))?;
    if seconds==0{return if warm==0{Ok(None)}else{Err(bad())}}
    if ms>seconds*1000{return Err(bad())}
    Ok(Some(KeepAlive{interval:Duration::from_secs(seconds as u64),deadline:Duration::from_millis(ms as u64),warm}))
}
pub fn validate()->io::Result<()>{
    if !multi(){return Ok(())}
    // A distinct new mode; reject ambiguous mixing instead of silently
    // allowing old settings to bypass aggregate physical connection budget.
    if std::env::vars_os().any(|(k,_)|k.to_str().is_some_and(|k|k.starts_with("TENSEKAI_PROXY_")||k.starts_with("TENSEKAI_NATIVE_MYSQL_KEEPALIVE_")||k.starts_with("TENSEKAI_NATIVE_PG_KEEPALIVE_")||matches!(k,"TENSEKAI_NATIVE_MYSQL"|"TENSEKAI_PG_POOL_DSN"|"TENSEKAI_PG_POOL_SIZE"|"TENSEKAI_NATIVE_LEGACY_HANDSHAKE"|"TENSEKAI_EXPERIMENTAL_MYSQL_PROXY"))){return Err(bad())}
    let max=number("TENSEKAI_DB_POOL_MAX_TOTAL",1,256,None)?;
    let mut names=HashSet::new();let mut expected=HashSet::new();let mut total=0;
    for (engine,limit,fields) in [("MYSQL",64,&["NAME","MAX","IDLE_SECONDS","UPSTREAM","USER","DB","PASSWORD","RSA_PUBLIC_KEY","KEEPALIVE_SECONDS","KEEPALIVE_TIMEOUT_MS","KEEPALIVE_WARM"][..]),("PG",256,&["NAME","MAX","IDLE_SECONDS","DSN","KEEPALIVE_SECONDS","KEEPALIVE_TIMEOUT_MS","KEEPALIVE_WARM"][..])]{
        let n=count(engine)?;expected.insert(format!("TENSEKAI_{engine}_POOL_COUNT"));
        for i in 1..=n{
            for field in fields{expected.insert(key(engine,i,field));}
            let name=value(&key(engine,i,"NAME"))?;
            if name.is_empty()||name.len()>48||!name.bytes().all(|b|b.is_ascii_alphanumeric()||b==b'_'||b==b'-')||!names.insert(name){return Err(bad())}
            let capacity=number(&key(engine,i,"MAX"),1,limit,None)?;total+=capacity;idle(engine,i)?;keepalive(engine,Some(i),capacity)?;
            for field in fields.iter().copied().filter(|s|!matches!(*s,"NAME"|"MAX"|"IDLE_SECONDS"|"RSA_PUBLIC_KEY"|"KEEPALIVE_SECONDS"|"KEEPALIVE_TIMEOUT_MS"|"KEEPALIVE_WARM")){
                let v=value(&key(engine,i,field))?;
                if v.is_empty()||v.len()>8192{return Err(bad())}
            }
            if engine=="MYSQL"{if let Some(pem)=optional(&key(engine,i,"RSA_PUBLIC_KEY"))?{if pem.is_empty()||pem.len()>8192{return Err(bad())}}}
        }
    }
    if total==0||total>max{return Err(bad())}
    for (k,_) in std::env::vars_os(){
        if let Some(k)=k.to_str(){if (k.starts_with("TENSEKAI_MYSQL_POOL_")||k.starts_with("TENSEKAI_PG_POOL_"))&&!expected.contains(k){return Err(bad())}}
    }
    Ok(())
}
