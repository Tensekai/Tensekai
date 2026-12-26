//! Supervises one administrator-approved process. The outer manager serializes
//! control requests and calls poll regularly on a dedicated management thread.
use crate::{cgroup::Limits,process_events::{Event,Journal,Kind},process_executor::Running,process_logs::Logs,process_intent::Intent,process_owner::Owner,process_manager::{Action,Definition,Outcome,Phase,State}};
use std::{io,path::{Path,PathBuf},time::{Instant,SystemTime,UNIX_EPOCH}};
pub struct ManagedProcess{
    def:Definition,
    uid:u32,gid:u32,
    parent:PathBuf,limits:Limits,
    journal:Journal,logs:Logs,intent:Intent,owner:Owner,
    state:State,running:Option<Running>,
    clock:Instant,
    faulted:bool,
    health:Option<crate::process_health::Monitor>,
    incident:crate::process_alerts::Incident,
    resources:crate::process_alerts::Resources,
    next_metrics_ms:u64,
    php_cli_version:Option<String>,
}
fn invalid(msg:&str)->io::Error{io::Error::new(io::ErrorKind::InvalidInput,msg)}
impl ManagedProcess{
    pub fn new(def:Definition,uid:u32,gid:u32,parent:&Path,limits:Limits,dir:&Path)->io::Result<Self>{
        def.validate().map_err(invalid)?;
        limits.validate()?;
        if unsafe{libc::geteuid()}!=0||uid<1000||gid<1000||uid==65534||gid==65534||uid==u32::MAX||gid==u32::MAX{return Err(invalid("invalid process manager identity"))}
        let parent=crate::cgroup::parent(parent)?;
        // Lock the per-process history before opening writable output files.
        let journal=Journal::open(dir)?;let logs=Logs::open(dir,&def.logs)?;let intent=Intent::open(dir)?;
        let _=intent.read()?;
        let owner=Owner::open(dir,&parent,uid,&def.name)?;
        owner.recover()?;
        Ok(Self{def,uid,gid,parent,limits,journal,logs,intent,owner,state:State::default(),running:None,clock:Instant::now(),faulted:false,health:None,incident:Default::default(),resources:Default::default(),next_metrics_ms:0,php_cli_version:None})
    }
    pub fn boot(&mut self,auto_start:bool)->io::Result<()>{
        let result=(||{
            match self.intent.snapshot()?{
                Some(saved)=>{
                    let now=self.now();let a=self.state.restore(now,saved.desired_running,saved.terminal,saved.consecutive_failures,saved.last_outcome,&self.def.policy);
                    if a==Action::Spawn{self.record(Kind::StartRequested,None,None)?;self.apply(a)?;}
                    else if saved.desired_running{self.persist_state()?;}
                    Ok(())
                },
                None if auto_start=>self.start(),None=>self.intent.write(false)
            }
        })();
        self.guard(result)
    }
    pub fn shutdown(&mut self)->io::Result<()>{
        // Do not replace the saved operator intent on a master shutdown.
        if self.faulted||self.pid().is_none()&&self.state.phase!=Phase::Backoff{return Ok(())}
        self.incident.clear();
        let now=self.now();let a=self.state.stop(now,&self.def.policy);
        let r=(||{self.record(Kind::StopRequested,self.pid(),None)?;self.apply(a)})();self.guard(r)
    }
    pub fn force_shutdown(&mut self)->io::Result<()>{
        let r=(||{if self.running.is_some(){self.apply(Action::Kill)?;self.poll_inner()?;}Ok(())})();self.guard(r)
    }
    pub fn editable(&self)->io::Result<()>{
        if self.faulted||self.running.is_some()||self.state.desired_running||self.intent.read()?!=Some(false){
            return Err(invalid("stop process and wait for cleanup before update/delete"))
        }
        self.owner.recover()
    }
    pub fn replace_stopped(&mut self,def:Definition,limits:Limits)->io::Result<()>{
        let result=self.logs.reconfigure(&def.logs);self.guard(result)?;
        // Caller validates and durably commits the replacement first.
        self.def=def;self.limits=limits;self.health=None;Ok(())
    }
    pub fn events(&self,after:u64)->io::Result<serde_json::Value>{self.journal.since(after)}
    pub fn log_tail(&self,stderr:bool,bytes:usize)->io::Result<serde_json::Value>{self.logs.tail(stderr,bytes)}
    pub fn checkpoint(&self)->io::Result<()>{
        // Already durable on every transition. Do not rewrite operator
        // intent from transient runtime state (including shutdown/fault).
        if self.intent.read()?.is_none(){return Err(invalid("missing process intent"))}
        self.logs.sync()
    }
    pub fn set_php_cli_version(&mut self,version:Option<String>){self.php_cli_version=version;}
    pub fn uid(&self)->u32{self.uid}
    pub fn name(&self)->&str{&self.def.name}
    pub fn status(&self)->serde_json::Value{
        let now=self.now();
        let metrics=self.running.as_ref().map(|r|r.metrics());
        let metrics_unavailable=metrics.as_ref().is_some_and(|m|m.is_err());
        serde_json::json!({"name":self.name(),"uid":self.uid,"pid":self.pid(),"faulted":self.faulted,"state":self.state(),"uptime_ms":self.state.started_ms.map(|t|now.saturating_sub(t)),"downtime_ms":self.state.down_since_ms.map(|t|now.saturating_sub(t)),"metrics":metrics.and_then(Result::ok),"metrics_unavailable":metrics_unavailable,"health":self.health.as_ref().map(|h|h.snapshot(now)),"incident_downtime_ms":self.incident.duration(now),"event_cursor":self.journal.latest(),"php_cli_version":self.php_cli_version})
    }
    pub fn state(&self)->&State{&self.state}
    pub fn pid(&self)->Option<u32>{self.running.as_ref().map(Running::pid)}
    pub fn faulted(&self)->bool{self.faulted}
    fn now(&self)->u64{self.clock.elapsed().as_millis().min(u64::MAX as u128) as u64}
    fn record(&mut self,kind:Kind,pid:Option<u32>,outcome:Option<Outcome>)->io::Result<()>{
        let unix_ms=SystemTime::now().duration_since(UNIX_EPOCH).map_err(io::Error::other)?.as_millis().min(u64::MAX as u128) as u64;
        let event=Event{version:1,sequence:0,unix_ms,kind,phase:self.state.phase,pid,outcome,
            uptime_ms:self.state.last_uptime_ms,downtime_ms:self.incident.duration(self.now()).or(self.state.last_downtime_ms),
            retry_delay_ms:self.state.retry_at_ms.map(|t|t.saturating_sub(self.now()))};
        self.journal.append(event)?;Ok(())
    }
    fn guard(&mut self,result:io::Result<()>)->io::Result<()>{
        if result.is_err(){
            // Fail closed rather than silently run an unobservable child or
            // start a new generation after a cgroup/log persistence fault.
            if !self.faulted{let now=self.now();self.incident.begin(now);let _=self.record(Kind::SupervisionFault,self.pid(),None);}
            self.faulted=true;self.running.take();self.health=None;
            eprintln!("TENSEKAI_PROCESS_SUPERVISION_FAULT uid={} process={}",self.uid,self.def.name);
        }
        result
    }
    pub fn start(&mut self)->io::Result<()>{
        if self.faulted{return Err(invalid("process supervision fault; administrator recovery required"))}
        let now=self.now();let a=self.state.start(now);
        let r=(||{if a==Action::Spawn{self.intent.write(true)?;self.record(Kind::StartRequested,None,None)?;self.apply(a)?;}Ok(())})();
        self.guard(r)
    }
    pub fn stop(&mut self)->io::Result<()>{
        if self.faulted{return Err(invalid("process supervision fault; administrator recovery required"))}
        self.incident.clear();
        let now=self.now();let a=self.state.stop(now,&self.def.policy);
        let r=(||{self.intent.write(false)?;self.record(Kind::StopRequested,self.pid(),None)?;self.apply(a)?;
            if self.state.phase==Phase::Stopped{self.record(Kind::Stopped,None,None)?;}Ok(())})();
        self.guard(r)
    }
    pub fn restart(&mut self)->io::Result<()>{
        if self.faulted{return Err(invalid("process supervision fault; administrator recovery required"))}
        let now=self.now();let a=self.state.restart(now,&self.def.policy);
        let r=(||{self.intent.write(true)?;self.record(if a==Action::Spawn{Kind::StartRequested}else{Kind::StopRequested},self.pid(),None)?;self.apply(a)})();
        self.guard(r)
    }
    fn apply(&mut self,action:Action)->io::Result<()>{
        match action{
            Action::None=>Ok(()),
            Action::Spawn=>{
                if self.running.is_some(){return Err(invalid("process already running"))}
                let nonce=self.owner.reserve()?;
                match Running::launch(&self.def,self.uid,self.gid,&self.parent,&self.limits,&nonce){
                    Ok(run)=>{
                        let pid=run.pid();let recovered=self.incident.active();
                        self.resources=Default::default();self.next_metrics_ms=self.now();
                        self.running=Some(run);self.state.spawned(self.now()).map_err(invalid)?;
                        self.health=self.def.health.as_ref().map(|p|crate::process_health::Monitor::new(self.now(),p));
                        self.record(Kind::Started,Some(pid),None)?;
                        if recovered{self.record(Kind::Recovered,Some(pid),None)?;self.incident.clear();}Ok(())
                    }
                    Err(_)=>{
                        // Never put argv, env, cwd or command error text into
                        // externally consumable lifecycle events.
                        let incident_now=self.now();self.incident.begin(incident_now);
                        let a=self.state.exited(self.now(),Outcome::SpawnFailed,&self.def.policy).map_err(invalid)?;
                        if matches!(self.state.phase,Phase::Failed|Phase::Completed|Phase::Backoff){self.persist_state()?;}
                        self.record(Kind::SpawnFailed,None,Some(Outcome::SpawnFailed))?;
                        self.after_exit(a)
                    }
                }
            }
            Action::Terminate=>self.running.as_mut().ok_or_else(||invalid("missing running process"))?.terminate(),
            Action::Kill=>{
                self.record(Kind::KillRequested,self.pid(),None)?;
                self.running.as_ref().ok_or_else(||invalid("missing running process"))?.kill()
            }
        }
    }
    fn persist_state(&self)->io::Result<()>{
        let terminal=if matches!(self.state.phase,Phase::Stopped|Phase::Failed|Phase::Completed){Some(self.state.phase)}else{None};
        self.intent.persist(self.state.desired_running,terminal,self.state.consecutive_failures,self.state.last_outcome)
    }
    fn after_exit(&mut self,a:Action)->io::Result<()>{
        // Shutdown leaves operator intent unchanged; terminal and backoff
        // transitions from unexpected exits are durable before relaunch.
        if matches!(self.state.phase,Phase::Failed|Phase::Completed|Phase::Backoff){self.persist_state()?;}
        match self.state.phase{
            Phase::Backoff=>self.record(Kind::RestartScheduled,None,self.state.last_outcome)?,
            Phase::Failed if self.state.consecutive_failures>self.def.policy.max_retries=>self.record(Kind::RestartLimit,None,self.state.last_outcome)?,
            Phase::Stopped=>self.record(Kind::Stopped,None,self.state.last_outcome)?,
            _=>{}
        }
        self.apply(a)
    }
    pub fn poll(&mut self)->io::Result<()>{
        if self.faulted{return Err(invalid("process supervision fault; administrator recovery required"))}
        let r=self.poll_inner();self.guard(r)
    }
    fn sample_resources(&mut self)->io::Result<()>{
        if let Some(metrics)=self.running.as_ref().and_then(|r|r.metrics().ok()){
            let (memory,pids)=self.resources.observe(&metrics);
            if memory{self.record(Kind::MemoryLimit,self.pid(),None)?;}
            if pids{self.record(Kind::PidLimit,self.pid(),None)?;}
        }
        Ok(())
    }
    fn poll_inner(&mut self)->io::Result<()>{
        let now=self.now();
        if now>=self.next_metrics_ms&&self.running.is_some(){self.next_metrics_ms=now.saturating_add(1000);self.sample_resources()?;}
        if let Some(run)=self.running.as_mut(){
            let pid=run.pid();
            if let Some(outcome)=run.poll(&mut self.logs)?{
                // Capture final counters before the old cgroup is removed.
                self.sample_resources()?;
                let unexpected=self.state.unexpected_exit(outcome,&self.def.policy);
                if unexpected{let incident_now=self.now();self.incident.begin(incident_now);}
                // Drop the old owned cgroup before attempting another launch.
                self.running.take();self.health=None;
                let now=self.now();let a=self.state.exited(now,outcome,&self.def.policy).map_err(invalid)?;
                if matches!(self.state.phase,Phase::Failed|Phase::Completed|Phase::Backoff){self.persist_state()?;}
                self.record(Kind::Exited,Some(pid),Some(outcome))?;
                if unexpected{self.record(Kind::UnexpectedExit,Some(pid),Some(outcome))?;}
                self.after_exit(a)?;
            }
        }
        let now=self.now();
        if self.state.phase==Phase::Running{
            if let (Some(m),Some(p))=(&mut self.health,&self.def.health){
                let change=m.tick(now,p)?;let restart=p.restart_on_unhealthy;
                match change{
                    Some(crate::process_health::Change::Healthy)=>self.record(Kind::HealthHealthy,self.pid(),None)?,
                    Some(crate::process_health::Change::Unhealthy)=>{
                        self.record(Kind::HealthUnhealthy,self.pid(),None)?;
                        if restart{let a=self.state.unhealthy(now,&self.def.policy);self.apply(a)?;}
                    },None=>{}
                }
            }
        }
        if self.incident.threshold(now,self.def.policy.downtime_alert_ms){self.record(Kind::DowntimeExceeded,self.pid(),self.state.last_outcome)?;}
        let a=self.state.tick(now);self.apply(a)
    }
}
