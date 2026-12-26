//! Optional bounded local application health probes. TCP reachability is
//! distinct from process liveness; no DNS, external network or shell.
//! Each configured process owns at most one short-lived probe thread.
use serde::{Deserialize,Serialize};
use std::{io,net::{SocketAddr,TcpStream},sync::mpsc::{self,Receiver,TryRecvError},thread,time::Duration};
fn interval()->u64{5000}
fn timeout()->u64{1000}
fn grace()->u64{15000}
fn failures()->u32{3}
#[derive(Clone,Deserialize,Serialize)]
#[serde(deny_unknown_fields)]
pub struct Config{
    pub tcp:SocketAddr,
    #[serde(default="interval")] pub interval_ms:u64,
    #[serde(default="timeout")] pub timeout_ms:u64,
    #[serde(default="grace")] pub startup_grace_ms:u64,
    #[serde(default="failures")] pub failure_threshold:u32,
    #[serde(default)] pub restart_on_unhealthy:bool,
}
impl Config{
    pub fn validate(&self)->Result<(), &'static str>{
        if !self.tcp.ip().is_loopback()||self.tcp.port()==0||
            !(500..=3600000).contains(&self.interval_ms)||
            !(50..=5000).contains(&self.timeout_ms)||self.timeout_ms>self.interval_ms||
            self.startup_grace_ms>3600000||!(1..=100).contains(&self.failure_threshold){
            return Err("invalid local TCP health policy")
        }
        Ok(())
    }
}
#[derive(Clone,Copy,Debug,Serialize,PartialEq,Eq)]
#[serde(rename_all="snake_case")]
pub enum Status{Pending,Healthy,Unhealthy}
#[derive(Clone,Copy,Debug,PartialEq,Eq)]
pub enum Change{Healthy,Unhealthy}
pub struct Monitor{
    status:Status,
    consecutive_failures:u32,
    next_at:u64,
    in_flight:Option<Receiver<bool>>,
    last_checked_ms:Option<u64>,
    unhealthy_since_ms:Option<u64>,
    last_unhealthy_ms:Option<u64>,
}
impl Monitor{
    pub fn new(now:u64,p:&Config)->Self{
        Self{status:Status::Pending,consecutive_failures:0,next_at:now.saturating_add(p.startup_grace_ms),in_flight:None,last_checked_ms:None,unhealthy_since_ms:None,last_unhealthy_ms:None}
    }
    pub fn snapshot(&self,now:u64)->serde_json::Value{
        serde_json::json!({"status":self.status,"consecutive_failures":self.consecutive_failures,"last_checked_ms":self.last_checked_ms,"unhealthy_duration_ms":self.unhealthy_since_ms.map(|t|now.saturating_sub(t)),"last_unhealthy_ms":self.last_unhealthy_ms})
    }
    pub fn tick(&mut self,now:u64,p:&Config)->io::Result<Option<Change>>{
        if let Some(rx)=&self.in_flight{
            match rx.try_recv(){
                Ok(ok)=>{self.in_flight=None;self.next_at=now.saturating_add(p.interval_ms);return Ok(self.observe(now,p,ok))},
                Err(TryRecvError::Empty)=>return Ok(None),
                Err(TryRecvError::Disconnected)=>{self.in_flight=None;return Err(io::Error::other("health probe thread failed"))}
            }
        }
        if now<self.next_at{return Ok(None)}
        let(tx,rx)=mpsc::sync_channel(1);let address=p.tcp;let timeout=Duration::from_millis(p.timeout_ms);
        thread::Builder::new().name("tensekai-process-health".into()).spawn(move||{
            let ok=TcpStream::connect_timeout(&address,timeout).is_ok();let _=tx.send(ok);
        })?;
        self.in_flight=Some(rx);
        Ok(None)
    }
    fn observe(&mut self,now:u64,p:&Config,ok:bool)->Option<Change>{
        self.last_checked_ms=Some(now);
        if ok{
            self.consecutive_failures=0;
            if let Some(t)=self.unhealthy_since_ms.take(){self.last_unhealthy_ms=Some(now.saturating_sub(t));}
            if self.status!=Status::Healthy{self.status=Status::Healthy;return Some(Change::Healthy)}
        }else{
            self.consecutive_failures=self.consecutive_failures.saturating_add(1);
            if self.consecutive_failures>=p.failure_threshold&&self.status!=Status::Unhealthy{
                self.status=Status::Unhealthy;self.unhealthy_since_ms=Some(now);return Some(Change::Unhealthy)
            }
        }
        None
    }
}
#[cfg(test)]
mod tests{
    use super::*;
    fn policy()->Config{Config{tcp:"127.0.0.1:8080".parse().unwrap(),interval_ms:500,timeout_ms:100,startup_grace_ms:1000,failure_threshold:2,restart_on_unhealthy:false}}
    #[test]fn threshold_recovery_and_dedup(){
        let p=policy();let mut m=Monitor::new(0,&p);
        assert_eq!(m.observe(1000,&p,false),None);
        assert_eq!(m.observe(1500,&p,false),Some(Change::Unhealthy));
        assert_eq!(m.observe(2000,&p,false),None);
        assert_eq!(m.observe(2500,&p,true),Some(Change::Healthy));
        assert_eq!(m.snapshot(2500)["last_unhealthy_ms"],1000);
        assert_eq!(m.observe(3000,&p,true),None);
        assert_eq!(m.snapshot(3000)["last_unhealthy_ms"],1000);
    }
    #[test]fn real_local_socket_health_transition(){
        let listener=std::net::TcpListener::bind("127.0.0.1:0").unwrap();
        let mut p=policy();p.tcp=listener.local_addr().unwrap();p.startup_grace_ms=0;
        p.failure_threshold=1;
        let mut m=Monitor::new(0,&p);let clock=std::time::Instant::now();
        let wait=|monitor:&mut Monitor,expected:Change|{
            let end=std::time::Instant::now()+Duration::from_secs(4);
            while std::time::Instant::now()<end{
                if monitor.tick(clock.elapsed().as_millis() as u64,&p).unwrap()==Some(expected){return}
                thread::sleep(Duration::from_millis(10));
            }
            panic!("local health transition timeout");
        };
        wait(&mut m,Change::Healthy);
        drop(listener);
        wait(&mut m,Change::Unhealthy);
    }
    #[test]fn rejects_remote_and_bad_timeout(){
        let mut p=policy();assert!(p.validate().is_ok());
        p.tcp="192.0.2.1:8080".parse().unwrap();assert!(p.validate().is_err());
        p=policy();p.timeout_ms=1000;assert!(p.validate().is_err());
    }
}
