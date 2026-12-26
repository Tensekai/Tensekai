//! Protected per-generation Prometheus scrape socket. Never an application route.
use crate::telemetry::Counters;
use std::{io,path::PathBuf,sync::{Arc,atomic::Ordering::Relaxed},time::Duration};
use tokio::{io::{AsyncReadExt,AsyncWriteExt},net::UnixListener,sync::Semaphore};
pub const BUCKETS:[u64;10]=[1000,5000,10000,25000,50000,100000,250000,1000000,5000000,30000000];
pub struct Endpoint{listener:std::os::unix::net::UnixListener,path:PathBuf}
impl Drop for Endpoint{fn drop(&mut self){let _=std::fs::remove_file(&self.path);}}
impl Endpoint{
    pub fn bind(path:PathBuf)->io::Result<Self>{
        use std::os::unix::fs::PermissionsExt;
        let listener=std::os::unix::net::UnixListener::bind(&path)?;
        let endpoint=Self{listener,path};
        std::fs::set_permissions(&endpoint.path,std::fs::Permissions::from_mode(0o600))?;
        endpoint.listener.set_nonblocking(true)?;
        Ok(endpoint)
    }
    pub async fn serve(self,counters:Arc<Counters>,admission:Arc<Semaphore>,inflight:usize){
        let listener=match self.listener.try_clone().and_then(UnixListener::from_std){Ok(l)=>l,Err(_)=>{eprintln!("TENSEKAI_METRICS_DISABLED listener initialization failed");return}};
        let slots=Arc::new(Semaphore::new(16));
        loop{
            let (mut stream,_)=match listener.accept().await{Ok(v)=>v,Err(_)=>{tokio::time::sleep(Duration::from_millis(100)).await;continue}};
            let Ok(permit)=slots.clone().try_acquire_owned()else{continue};
            let counters=counters.clone();let admission=admission.clone();
            tokio::spawn(async move{
                let _permit=permit;
                let _=tokio::time::timeout(Duration::from_secs(2),async{
                    let mut bytes=[0u8;4096];let mut len=0;
                    while len<bytes.len(){
                        let n=stream.read(&mut bytes[len..]).await?;
                        if n==0{return Ok::<(),io::Error>(())}
                        len+=n;
                        if bytes[..len].windows(4).any(|v|v==b"\r\n\r\n"){break}
                    }
                    let first=bytes[..len].split(|b|*b==b'\n').next().unwrap_or_default();
                    let valid=bytes[..len].windows(4).any(|v|v==b"\r\n\r\n")&&matches!(first,b"GET /metrics HTTP/1.1\r"|b"GET /metrics HTTP/1.0\r");
                    let (status,body)=if valid{("200 OK",render(&counters,inflight.saturating_sub(admission.available_permits())))}else{("404 Not Found",String::new())};
                    let head=format!("HTTP/1.1 {status}\r\nContent-Type: text/plain; version=0.0.4; charset=utf-8\r\nContent-Length: {}\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n",body.len());
                    stream.write_all(head.as_bytes()).await?;stream.write_all(body.as_bytes()).await?;stream.shutdown().await
                }).await;
            });
        }
    }
}
fn render(c:&Counters,admitted:usize)->String{
    use std::fmt::Write;
    let mut out=String::with_capacity(2048);
    for (name,value,kind) in [
        ("requests_started_total",c.started.load(Relaxed),"counter"),
        ("requests_finished_total",c.finished.load(Relaxed),"counter"),
        ("requests_cancelled_total",c.cancelled.load(Relaxed),"counter"),
        ("response_body_errors_total",c.body_errors.load(Relaxed),"counter"),
        ("response_body_bytes_total",c.bytes.load(Relaxed),"counter"),
        ("log_records_dropped_total",c.dropped.load(Relaxed),"counter"),
        ("log_write_errors_total",c.write_errors.load(Relaxed),"counter"),
        ("slow_requests_total",c.slow.load(Relaxed),"counter"),
        ("runtime_failures_total",c.runtime_failures.load(Relaxed),"counter"),
        ("php_diagnostics_total",c.php_diagnostics.load(Relaxed),"counter"),
        ("requests_active",c.active.load(Relaxed),"gauge"),
        ("native_admission_used",admitted as u64,"gauge"),
    ]{let _=writeln!(out,"# TYPE tensekai_{name} {kind}\ntensekai_{name} {value}");}
    out.push_str("# TYPE tensekai_responses_total counter\n");
    for (status,value) in [("2xx",c.status_2xx.load(Relaxed)),("3xx",c.status_3xx.load(Relaxed)),("4xx",c.status_4xx.load(Relaxed)),("5xx",c.status_5xx.load(Relaxed))]{
        let _=writeln!(out,"tensekai_responses_total{{class=\"{status}\"}} {value}");
    }
    out.push_str("# TYPE tensekai_request_duration_seconds histogram\n");
    let mut cumulative=0u64;
    for (i,bound) in BUCKETS.iter().enumerate(){
        cumulative=cumulative.saturating_add(c.duration_buckets[i].load(Relaxed));
        let _=writeln!(out,"tensekai_request_duration_seconds_bucket{{le=\"{}\"}} {cumulative}",*bound as f64/1_000_000.0);
    }
    cumulative=cumulative.saturating_add(c.duration_buckets[BUCKETS.len()].load(Relaxed));
    let _=writeln!(out,"tensekai_request_duration_seconds_bucket{{le=\"+Inf\"}} {cumulative}\ntensekai_request_duration_seconds_count {cumulative}\ntensekai_request_duration_seconds_sum {}",c.duration_us.load(Relaxed) as f64/1_000_000.0);
    out
}
#[cfg(test)]
mod tests{
    use super::*;
    #[test]fn bounded_labels(){
        let c=Counters::default();c.duration_buckets[2].store(1,Relaxed);c.duration_us.store(9000,Relaxed);
        let text=render(&c,2);assert!(text.contains("tensekai_native_admission_used 2"));
        assert!(text.contains("tensekai_request_duration_seconds_bucket{le=\"0.01\"} 1"));
        assert!(text.contains("tensekai_request_duration_seconds_count 1"));
    }
}
