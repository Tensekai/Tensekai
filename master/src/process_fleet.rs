//! Optional fleet owned by the native master. No thread or filesystem
//! access when the feature is disabled. Root provisions the state directory.
use crate::{cgroup::Limits,managed_process::ManagedProcess,process_manager::Definition,process_logs::private_dir};
use serde::{Deserialize,Serialize};
use crate::process_control::{Control,Entry,Operation,Response,SiteIdentity};
use std::{collections::HashMap,path::PathBuf};
use std::{collections::HashSet,fs::DirBuilder,io,os::unix::fs::DirBuilderExt,path::Path,sync::{Arc,atomic::{AtomicBool,Ordering}},thread::{self,JoinHandle},time::{Duration,Instant}};

#[derive(Clone,Deserialize,Serialize)]
#[serde(deny_unknown_fields)]
pub struct Spec{
    pub command:Definition,
    pub limits:Limits,
    #[serde(default)] pub auto_start:bool,
}
pub const MAX_PROCESSES:usize=64;
pub type Prepared=Vec<(ManagedProcess,bool)>;
fn invalid(s:&str)->io::Error{io::Error::new(io::ErrorKind::InvalidInput,s)}
pub fn prepare(root:&Path,parent:&Path,uid:u32,gid:u32,php_cli:Option<&crate::process_control::PhpCli>,specs:Vec<Spec>)->io::Result<Prepared>{
    private_dir(root)?;
    if specs.len()>MAX_PROCESSES{return Err(invalid("too many site processes"))}
    let mut names=HashSet::new();
    for s in &specs{
        s.command.validate().map_err(invalid)?;s.limits.validate()?;
        if !names.insert(&s.command.name){return Err(invalid("duplicate site process name"))}
    }
    drop(names);
    let mut out=Vec::new();
    for s in specs{
        let dir=root.join(format!("site-{uid}-{}",s.command.name));
        match DirBuilder::new().mode(0o700).create(&dir){
            Ok(())=>{std::fs::File::open(root)?.sync_all()?;},Err(e) if e.kind()==io::ErrorKind::AlreadyExists=>{},Err(e)=>return Err(e)
        }
        private_dir(&dir)?;
        let command=crate::process_control::PhpCli::resolve(&s.command,php_cli)?;
        let mut p=ManagedProcess::new(command,uid,gid,parent,s.limits,&dir)?;
        if s.command.executable==Path::new("php"){p.set_php_cli_version(php_cli.map(|c|c.version.clone()));}
        out.push((p,s.auto_start));
    }
    Ok(out)
}
fn find_site<'a>(sites:&'a HashMap<String,SiteIdentity>,host:&str)->io::Result<&'a SiteIdentity>{
    sites.get(&host.to_ascii_lowercase()).ok_or_else(||invalid("unknown managed site"))
}
fn find_process<'a>(processes:&'a mut Prepared,uid:u32,name:&str)->io::Result<&'a mut ManagedProcess>{
    processes.iter_mut().find(|(p,_)|p.uid()==uid&&p.name()==name).map(|(p,_)|p).ok_or_else(||invalid("unknown process"))
}
fn handle(root:&Path,parent:&Path,sites:&HashMap<String,SiteIdentity>,processes:&mut Prepared,registry:&mut Vec<Entry>,op:Operation)->io::Result<serde_json::Value>{
    match op{
        Operation::List=>Ok(serde_json::json!(processes.iter().map(|(p,_)|{
            let mut status=p.status();
            status["site"]=serde_json::json!(sites.values().find(|s|s.uid==p.uid()).map(|s|s.host.as_str()));
            status
        }).collect::<Vec<_>>())),
        Operation::Save=>{
            for (p,_) in processes.iter(){p.checkpoint()?;}
            crate::process_control::save(root,registry)?;
            Ok(serde_json::json!({"saved":true,"registered":registry.len(),"managed":processes.len()}))
        },
        Operation::Status{site,name}=>Ok(find_process(processes,find_site(sites,&site)?.uid,&name)?.status()),
        Operation::Start{site,name}=>{let p=find_process(processes,find_site(sites,&site)?.uid,&name)?;p.start()?;Ok(p.status())},
        Operation::Stop{site,name}=>{let p=find_process(processes,find_site(sites,&site)?.uid,&name)?;p.stop()?;Ok(p.status())},
        Operation::Restart{site,name}=>{let p=find_process(processes,find_site(sites,&site)?.uid,&name)?;p.restart()?;Ok(p.status())},
        Operation::Logs{site,name,stderr,bytes}=>find_process(processes,find_site(sites,&site)?.uid,&name)?.log_tail(stderr,bytes),
        Operation::Events{site,name,after}=>{
            let identity=find_site(sites,&site)?;
            let mut page=find_process(processes,identity.uid,&name)?.events(after)?;
            page["version"]=serde_json::json!(1);
            page["site"]=serde_json::json!(identity.host);
            page["uid"]=serde_json::json!(identity.uid);
            page["process"]=serde_json::json!(name);
            Ok(page)
        },
        Operation::Delete{site,name}=>{
            let uid=find_site(sites,&site)?.uid;
            let i=registry.iter().position(|e|e.uid==uid&&e.spec.command.name==name).ok_or_else(||invalid("only CLI registrations can be deleted; edit TOML for declarative definitions"))?;
            let index=processes.iter().position(|(p,_)|p.uid()==uid&&p.name()==name).ok_or_else(||invalid("unknown process"))?;
            processes[index].0.editable()?;
            let mut candidate=registry.clone();candidate.remove(i);
            crate::process_control::save(root,&candidate)?;
            *registry=candidate;
            processes.remove(index);
            Ok(serde_json::json!({"deleted":true,"history_retained":true,"name":name}))
        },
        Operation::Update{site,mut spec}=>{
            let identity=find_site(sites,&site)?;let uid=identity.uid;
            let command=crate::process_control::PhpCli::resolve(&spec.command,identity.php_cli.as_ref())?;
            spec.command.validate().map_err(invalid)?;spec.limits.validate()?;
            let i=registry.iter().position(|e|e.uid==uid&&e.spec.command.name==spec.command.name).ok_or_else(||invalid("only CLI registrations can be updated; edit TOML for declarative definitions"))?;
            let p=find_process(processes,uid,&spec.command.name)?;
            p.editable()?;
            spec.auto_start=false;
            let mut candidate=registry.clone();candidate[i].spec=spec.clone();
            crate::process_control::save(root,&candidate)?;
            *registry=candidate;
            p.replace_stopped(command,spec.limits)?;
            p.set_php_cli_version(if spec.command.executable==Path::new("php"){identity.php_cli.as_ref().map(|c|c.version.clone())}else{None});
            Ok(p.status())
        },
        Operation::Register{site,spec}=>{
            let site=find_site(sites,&site)?;
            if processes.len()>=MAX_PROCESSES{return Err(invalid("process capacity reached"))}
            if processes.iter().any(|(p,_)|p.uid()==site.uid&&p.name()==spec.command.name){return Err(invalid("process already exists; start it without argv"))}
            let entry=Entry{host:site.host.clone(),uid:site.uid,gid:site.gid,spec:spec.clone()};
            let mut p=prepare(root,parent,site.uid,site.gid,site.php_cli.as_ref(),vec![spec])?.pop().ok_or_else(||invalid("missing prepared process"))?.0;
            // Commit definition before execution. Keep it registered even
            // if launch fails; status will report fault/backoff/failed.
            registry.push(entry);
            if let Err(e)=crate::process_control::save(root,registry){registry.pop();return Err(e)}
            let result=p.start();let status=p.status();
            processes.push((p,true));
            result?;Ok(status)
        }
    }
}
pub struct Fleet{stop:Arc<AtomicBool>,thread:Option<JoinHandle<()>>}
impl Fleet{
    pub fn start(mut processes:Prepared,root:Option<PathBuf>,parent:Option<PathBuf>,sites:HashMap<String,SiteIdentity>)->io::Result<Option<Self>>{
        let Some(root)=root else{if !processes.is_empty(){return Err(invalid("missing process state directory"))}return Ok(None)};
        let parent=parent.ok_or_else(||invalid("missing process cgroup parent"))?;
        let control=Control::bind(&root)?;
        let mut registry=crate::process_control::load(&root)?;
        for e in &registry{
            let site=find_site(&sites,&e.host)?;
            if site.host!=e.host||site.uid!=e.uid||site.gid!=e.gid{return Err(invalid("registered process site identity changed"))}
            if processes.len()>=MAX_PROCESSES||processes.iter().any(|(p,_)|p.uid()==e.uid&&p.name()==e.spec.command.name){
                return Err(invalid("duplicate or excess CLI/TOML process definitions"))
            }
            processes.extend(prepare(&root,&parent,e.uid,e.gid,site.php_cli.as_ref(),vec![e.spec.clone()])?);
        }
        let stop=Arc::new(AtomicBool::new(false));let signal=stop.clone();
        let thread=thread::Builder::new().name("tensekai-process-manager".into()).spawn(move||{
            for (p,auto) in &mut processes{
                if signal.load(Ordering::Acquire){break}
                if p.boot(*auto).is_err(){eprintln!("TENSEKAI_PROCESS_BOOT_FAILED");}
            }
            while !signal.load(Ordering::Acquire){
                for (p,_) in &mut processes{
                    if !p.faulted(){let _=p.poll();}
                }
                match control.accept(){
                    Ok(Some((stream,req)))=>{
                        let response=match handle(&root,&parent,&sites,&mut processes,&mut registry,req.operation){
                            Ok(value)=>Response::ok(value),
                            Err(e)=>Response::error(if e.kind()==io::ErrorKind::InvalidInput{"invalid request, unknown site/process, conflict or process capacity reached"}else{"process operation failed; inspect protected server diagnostics"})
                        };
                        let _=Control::reply(stream,&response);
                    },
                    Ok(None)=>{},
                    Err(_)=>eprintln!("TENSEKAI_PROCESS_CONTROL_REQUEST_REJECTED"),
                }
                thread::sleep(Duration::from_millis(50));
            }
            for (p,_) in &mut processes{let _=p.shutdown();}
            let deadline=Instant::now()+Duration::from_secs(30);
            while Instant::now()<deadline&&processes.iter().any(|(p,_)|p.pid().is_some()){
                for (p,_) in &mut processes{if !p.faulted(){let _=p.poll();}}
                thread::sleep(Duration::from_millis(25));
            }
            for (p,_) in &mut processes{if p.pid().is_some(){let _=p.force_shutdown();}}
        })?;
        Ok(Some(Self{stop,thread:Some(thread)}))
    }
}
impl Drop for Fleet{
    fn drop(&mut self){
        self.stop.store(true,Ordering::Release);
        if let Some(t)=self.thread.take(){if t.join().is_err(){eprintln!("TENSEKAI_PROCESS_MANAGER_PANICKED");}}
    }
}

#[cfg(test)]
mod integration{
    use super::*;
    use crate::process_control::exchange;
    use crate::process_manager::{Policy,Restart};
    use std::{fs,os::unix::fs::PermissionsExt};
    struct Fixture{root:PathBuf,parent:PathBuf}
    impl Drop for Fixture{
        fn drop(&mut self){
            if let Err(e)=fs::remove_dir(&self.parent){eprintln!("test cgroup cleanup: {e}")}
            let _=fs::remove_dir_all(&self.root);
        }
    }
    fn wait(mut condition:impl FnMut()->bool){
        let end=Instant::now()+Duration::from_secs(20);
        while Instant::now()<end{
            if condition(){return}
            thread::sleep(Duration::from_millis(100));
        }
        panic!("process fixture condition timeout")
    }
    #[test]
    #[ignore="requires root and delegated Linux cgroup v2"]
    fn live_cli_registry_and_restore(){
        assert_eq!(unsafe{libc::geteuid()},0);
        let name=format!("tensekai-process-ci-{}",std::process::id());
        let root=Path::new("/var/lib").join(&name);
        let parent=Path::new("/sys/fs/cgroup").join(&name);
        DirBuilder::new().mode(0o700).create(&root).unwrap();
        fs::create_dir(&parent).unwrap();
        let fixture=Fixture{root,parent};
        fs::write(fixture.parent.join("cgroup.subtree_control"),"+cpu +memory +pids").unwrap();
        let sites=HashMap::from([("a.test".into(),SiteIdentity{host:"a.test".into(),uid:24501,gid:24501,php_cli:None}),("b.test".into(),SiteIdentity{host:"b.test".into(),uid:24502,gid:24502,php_cli:None})]);
        let start=||Fleet::start(Vec::new(),Some(fixture.root.clone()),Some(fixture.parent.clone()),sites.clone()).unwrap().unwrap();
        let call=|op|{let r=exchange(&fixture.root,op).unwrap();assert!(r.ok,"{:?}",r.data);r.data};
        let status=||call(Operation::Status{site:"a.test".into(),name:"sync".into()});
        let fleet=start();
        let spec=Spec{
            command:Definition{name:"sync".into(),executable:"/bin/sh".into(),args:vec!["-c".into(),"printf 'fixture stdout\\n'; printf 'fixture stderr\\n' >&2; exec /bin/sleep 60".into()],cwd:"/".into(),env:HashMap::new(),policy:Policy{restart:Restart::Always,initial_delay_ms:100,stop_timeout_ms:1000,..Policy::default()},health:None,logs:Default::default()},
            limits:Limits{cpu_millis:500,memory_mib:64,pids_max:16},auto_start:true
        };
        call(Operation::Register{site:"a.test".into(),spec});
        wait(||status()["state"]["phase"]=="running");
        let pid=status()["pid"].as_u64().unwrap();
        let denied=exchange(&fixture.root,Operation::Status{site:"b.test".into(),name:"sync".into()}).unwrap();assert!(!denied.ok);
        let denied=exchange(&fixture.root,Operation::Start{site:"b.test".into(),name:"sync".into()}).unwrap();assert!(!denied.ok);
        wait(||fs::read_to_string(fixture.root.join("site-24501-sync/stdout.log")).unwrap_or_default().contains("fixture stdout"));
        let data=call(Operation::Logs{site:"a.test".into(),name:"sync".into(),stderr:true,bytes:4096});
        use base64::Engine;
        assert!(String::from_utf8(base64::engine::general_purpose::STANDARD.decode(data["data"].as_str().unwrap()).unwrap()).unwrap().contains("fixture stderr"));
        assert_eq!(fs::metadata(fixture.root.join("registry.json")).unwrap().permissions().mode()&0o777,0o600);
        call(Operation::Save);
        call(Operation::Restart{site:"a.test".into(),name:"sync".into()});
        wait(||{let s=status();s["state"]["phase"]=="running"&&s["pid"].as_u64().is_some_and(|n|n!=pid)});
        let page=call(Operation::Events{site:"a.test".into(),name:"sync".into(),after:0});
        assert!(page["events"].as_array().unwrap().iter().any(|v|v["kind"]=="exited"));
        assert_eq!(page["site"],"a.test");
        assert!(!page["events"].as_array().unwrap().iter().any(|v|v["kind"]=="unexpected_exit"||v["kind"]=="recovered"));

        assert!(status()["metrics"]["memory_current_bytes"].is_number());
        drop(fleet);
        let fleet=start();
        wait(||status()["state"]["phase"]=="running");
        call(Operation::Stop{site:"a.test".into(),name:"sync".into()});
        wait(||status()["state"]["phase"]=="stopped");
        drop(fleet);
        let fleet=start();
        wait(||status()["state"]["phase"]=="stopped");
        call(Operation::Delete{site:"a.test".into(),name:"sync".into()});
        assert_eq!(call(Operation::List).as_array().unwrap().len(),0);
        drop(fleet);
        let fleet=start();
        assert_eq!(call(Operation::List).as_array().unwrap().len(),0);
        drop(fleet);
        let fleet=start();
        let spec=Spec{
            command:Definition{name:"fails".into(),executable:"/bin/false".into(),args:Vec::new(),cwd:"/".into(),env:HashMap::new(),policy:Policy{restart:Restart::OnFailure,max_retries:1,initial_delay_ms:200,downtime_alert_ms:50,..Policy::default()},health:None,logs:Default::default()},
            limits:Limits{cpu_millis:500,memory_mib:64,pids_max:16},auto_start:true
        };
        call(Operation::Register{site:"a.test".into(),spec});
        let failed=||call(Operation::Status{site:"a.test".into(),name:"fails".into()});
        wait(||failed()["state"]["phase"]=="failed");
        let events=call(Operation::Events{site:"a.test".into(),name:"fails".into(),after:0});
        let records=events["events"].as_array().unwrap();
        assert!(records.iter().any(|v|v["kind"]=="unexpected_exit"));
        assert!(records.iter().any(|v|v["kind"]=="restart_limit"));
        assert!(records.iter().any(|v|v["kind"]=="downtime_exceeded"));
        drop(fleet);
        let fleet=start();
        wait(||failed()["state"]["phase"]=="failed");
        assert_eq!(failed()["state"]["consecutive_failures"],2);
        assert!(failed()["pid"].is_null());
        drop(fleet);
        let fleet=start();
        let spec=Spec{
            command:Definition{name:"rotate".into(),executable:"/bin/sh".into(),args:vec!["-c".into(),"head -c 3145728 /dev/zero; printf ROTATION_END".into()],cwd:"/".into(),env:HashMap::from([("PATH".into(),"/usr/bin:/bin".into())]),policy:Policy{restart:Restart::Never,..Policy::default()},health:None,logs:crate::process_logs::Policy{max_mib:1,rotations:1}},
            limits:Limits{cpu_millis:500,memory_mib:64,pids_max:16},auto_start:true
        };
        call(Operation::Register{site:"b.test".into(),spec});
        wait(||call(Operation::Status{site:"b.test".into(),name:"rotate".into()})["state"]["phase"]=="completed");
        let dir=fixture.root.join("site-24502-rotate");
        assert!(fs::metadata(dir.join("stdout.log")).unwrap().len()<=1024*1024);
        assert!(fs::metadata(dir.join("stdout.log.1")).unwrap().len()<=1024*1024);
        assert!(!dir.join("stdout.log.2").exists());
        let data=call(Operation::Logs{site:"b.test".into(),name:"rotate".into(),stderr:false,bytes:64});
        assert!(base64::engine::general_purpose::STANDARD.decode(data["data"].as_str().unwrap()).unwrap().ends_with(b"ROTATION_END"));
        drop(fleet);
        println!("TENSEKAI_PROCESS_FLEET_OK");
    }
}
