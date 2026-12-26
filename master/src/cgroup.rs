//! Linux cgroup v2 resource envelope for one site's HTTP worker and descendants.
//! Administrator supplies a dedicated, delegated, root-owned parent. No fallback.
use serde::{Deserialize,Serialize};
use std::{fs::{self,File,OpenOptions},io::{self,Write},os::unix::{ffi::OsStrExt,fs::MetadataExt},path::{Path,PathBuf},time::{Duration,Instant}};
#[derive(Clone,Deserialize,Serialize)]
#[serde(deny_unknown_fields)]
pub struct Limits{pub cpu_millis:u64,pub memory_mib:u64,pub pids_max:u64}
impl Limits{
    pub fn validate(&self)->io::Result<()>{
        if !(10..=128000).contains(&self.cpu_millis)||!(64..=1048576).contains(&self.memory_mib)||!(16..=4096).contains(&self.pids_max){
            return Err(io::Error::new(io::ErrorKind::InvalidInput,"invalid cgroup resource limits"))
        }
        Ok(())
    }
}
fn invalid(s:&str)->io::Error{io::Error::new(io::ErrorKind::InvalidInput,s)}
fn write(path:&Path,value:&str)->io::Result<()>{
    OpenOptions::new().write(true).open(path)?.write_all(value.as_bytes())
}
pub fn parent(path:&Path)->io::Result<PathBuf>{
    let path=fs::canonicalize(path)?;
    if path==Path::new("/sys/fs/cgroup")||!path.starts_with("/sys/fs/cgroup"){return Err(invalid("dedicated cgroup v2 parent required"))}
    for p in path.ancestors(){
        let m=fs::symlink_metadata(p)?;
        if !m.is_dir()||m.uid()!=0||m.mode()&0o022!=0{return Err(invalid("unprotected cgroup parent"))}
    }
    let cpath=std::ffi::CString::new(path.as_os_str().as_bytes()).map_err(|_|invalid("invalid cgroup path"))?;
    let mut stat:libc::statfs=unsafe{std::mem::zeroed()};
    if unsafe{libc::statfs(cpath.as_ptr(),&mut stat)}!=0{return Err(io::Error::last_os_error())}
    if stat.f_type as i64!=0x63677270{return Err(invalid("cgroup v2 required"))}
    if !fs::read_to_string(path.join("cgroup.procs"))?.trim().is_empty(){return Err(invalid("cgroup parent must have no direct processes"))}
    let enabled=fs::read_to_string(path.join("cgroup.subtree_control"))?;
    if !["cpu","memory","pids"].iter().all(|c|enabled.split_whitespace().any(|v|v==*c)){
        return Err(invalid("enable cpu memory pids in delegated parent first"))
    }
    Ok(path)
}
// systemd delegates only this unit's subtree. Move the master into its
// own leaf before enabling domain controllers (no internal processes).
pub const SERVICE_GROUP:&str="/sys/fs/cgroup/system.slice/tensekai.service";
pub fn service_parent()->PathBuf{Path::new(SERVICE_GROUP).join("sites")}
pub fn prepare_service()->io::Result<PathBuf>{
    if unsafe{libc::geteuid()}!=0{return Err(invalid("delegated service requires root"))}
    let root=Path::new(SERVICE_GROUP);
    if fs::canonicalize(root)?!=root{return Err(invalid("noncanonical service cgroup"))}
    let membership=fs::read_to_string("/proc/self/cgroup")?;
    let expected="0::/system.slice/tensekai.service";
    if !membership.lines().any(|l|l==expected){return Err(invalid("must run in the dedicated delegated systemd unit"))}
    for p in root.ancestors(){
        let m=fs::symlink_metadata(p)?;
        if !m.is_dir()||m.uid()!=0||m.mode()&0o022!=0{return Err(invalid("unprotected delegated service cgroup"))}
    }
    let pid=std::process::id().to_string();
    let members=fs::read_to_string(root.join("cgroup.procs"))?;
    if members.split_whitespace().any(|p|p!=pid){return Err(invalid("unexpected direct service cgroup members"))}
    let available=fs::read_to_string(root.join("cgroup.controllers"))?;
    if !["cpu","memory","pids"].iter().all(|c|available.split_whitespace().any(|v|v==*c)){return Err(invalid("missing delegated controllers"))}
    let leaf=root.join("supervisor");
    let sites=service_parent();
    for dir in [&leaf,&sites]{
        match fs::create_dir(dir){Ok(())=>{},Err(e) if e.kind()==io::ErrorKind::AlreadyExists=>{},Err(e)=>return Err(e)}
        let m=fs::symlink_metadata(dir)?;
        if !m.is_dir()||m.uid()!=0||m.mode()&0o022!=0{return Err(invalid("invalid service subgroup"))}
        if !fs::read_to_string(dir.join("cgroup.procs"))?.trim().is_empty(){return Err(invalid("unexpected existing service subgroup processes"))}
    }
    write(&leaf.join("cgroup.procs"),&pid)?;
    write(&root.join("cgroup.subtree_control"),"+cpu +memory +pids")?;
    write(&sites.join("cgroup.subtree_control"),"+cpu +memory +pids")?;
    parent(&sites)
}
pub struct Group{path:PathBuf}
impl Group{
    pub fn create(parent:&Path,uid:u32,limits:&Limits)->io::Result<Self>{
        Self::create_named(parent,&format!("tensekai-site-{uid}"),limits)
    }
    fn http_name(uid:u32,nonce:&str)->io::Result<String>{
        if uid<1000||uid==65534||uid==u32::MAX||nonce.len()!=32||!nonce.bytes().all(|b|b.is_ascii_digit()||matches!(b,b'a'..=b'f')){
            return Err(invalid("invalid HTTP ownership identity"))
        }
        Ok(format!("tensekai-http-{uid}-{nonce}"))
    }
    pub fn create_owned_http(parent:&Path,uid:u32,nonce:&str,limits:&Limits)->io::Result<Self>{
        Self::create_named(parent,&Self::http_name(uid,nonce)?,limits)
    }
    pub fn recover_http(parent:&Path,uid:u32,nonce:&str)->io::Result<()>{
        let path=parent.join(Self::http_name(uid,nonce)?);
        match fs::symlink_metadata(&path){
            Ok(m) if m.is_dir()&&m.uid()==0&&m.mode()&0o022==0=>{},
            Ok(_)=>return Err(invalid("unprotected HTTP recovery group")),
            Err(e) if e.kind()==io::ErrorKind::NotFound=>return Ok(()),
            Err(e)=>return Err(e)
        }
        // Only the recorded owned group and its recognized generation
        // leaves. Validate all children before issuing a recursive kill.
        let mut leaves=Vec::new();
        for item in fs::read_dir(&path)?{
            let item=item?;let m=fs::symlink_metadata(item.path())?;
            if m.file_type().is_symlink(){return Err(invalid("unexpected HTTP recovery symlink"))}
            if !m.is_dir(){continue}
            let name=item.file_name();
            if m.uid()!=0||m.mode()&0o022!=0||!name.to_str().and_then(|s|s.strip_prefix("generation-")).is_some_and(|n|n.parse::<u64>().is_ok()){
                return Err(invalid("unexpected HTTP recovery generation"))
            }
            for child in fs::read_dir(item.path())?{
                let m=fs::symlink_metadata(child?.path())?;
                if m.is_dir()||m.file_type().is_symlink(){return Err(invalid("unexpected nested HTTP recovery group"))}
            }
            leaves.push(item.path());if leaves.len()>64{return Err(invalid("too many HTTP recovery generations"))}
        }
        Self::clear_path(&path)?;
        for leaf in leaves{fs::remove_dir(leaf)?;}
        fs::remove_dir(path)
    }
    // Independent process envelope; no impact on HTTP generation groups.
    fn process_name(uid:u32,name:&str,nonce:&str)->io::Result<String>{
        if uid<1000||uid==65534||uid==u32::MAX||!crate::process_manager::safe_name(name)||
            nonce.len()!=32||!nonce.bytes().all(|b|b.is_ascii_digit()||matches!(b,b'a'..=b'f')){
            return Err(invalid("invalid process cgroup identity"))
        }
        Ok(format!("tensekai-process-{uid}-{name}-{nonce}"))
    }
    pub fn create_process(parent:&Path,uid:u32,name:&str,nonce:&str,limits:&Limits)->io::Result<Self>{
        Self::create_named(parent,&Self::process_name(uid,name,nonce)?,limits)
    }
    // Called only while holding the matching private process journal lock,
    // with an unpredictable name recovered from its durable owner record.
    pub fn recover_process(parent:&Path,uid:u32,name:&str,nonce:&str)->io::Result<()>{
        let path=parent.join(Self::process_name(uid,name,nonce)?);
        match fs::symlink_metadata(&path){
            Ok(m) if m.is_dir()&&m.uid()==0&&m.mode()&0o022==0=>{},
            Ok(_)=>return Err(invalid("unprotected process recovery group")),
            Err(e) if e.kind()==io::ErrorKind::NotFound=>return Ok(()),
            Err(e)=>return Err(e)
        }
        let m=fs::symlink_metadata(path.join("cgroup.procs"))?;
        if !m.is_file()||m.uid()!=0||m.mode()&0o022!=0{return Err(invalid("unprotected process recovery migration interface"))}
        Self::clear_path(&path)?;
        fs::remove_dir(path)
    }
    fn create_named(parent:&Path,name:&str,limits:&Limits)->io::Result<Self>{
        limits.validate()?;
        let path=parent.join(name);
        // Never reuse or kill preexisting groups, including a previous crashed master.
        fs::create_dir(&path)?;
        let group=Self{path};
        write(&group.path.join("cpu.max"),&format!("{} 100000",limits.cpu_millis*100))?;
        write(&group.path.join("memory.max"),&(limits.memory_mib*1024*1024).to_string())?;
        write(&group.path.join("memory.swap.max"),"0")?;
        write(&group.path.join("memory.oom.group"),"1")?;
        write(&group.path.join("pids.max"),&limits.pids_max.to_string())?;
        // Require the kernel cleanup interface before launching anything.
        OpenOptions::new().write(true).open(group.path.join("cgroup.kill"))?;
        let m=fs::metadata(group.path.join("cgroup.procs"))?;
        if m.uid()!=0||m.mode()&0o022!=0{return Err(invalid("worker migration interface not protected"))}
        Ok(group)
    }
    pub fn prepare_generations(&self)->io::Result<()>{
        // The site's parent retains the aggregate memory/CPU/PID caps.
        // OOM grouping is per leaf, not across both old and new workers.
        write(&self.path.join("memory.oom.group"),"0")?;
        write(&self.path.join("cgroup.subtree_control"),"+cpu +memory +pids")
    }
    pub fn generation(&self,id:u64,memory_mib:u64,pids_max:u64)->io::Result<Self>{
        let path=self.path.join(format!("generation-{id}"));
        fs::create_dir(&path)?;
        let g=Self{path};
        write(&g.path.join("memory.max"),&(memory_mib*1024*1024).to_string())?;
        write(&g.path.join("memory.swap.max"),"0")?;
        write(&g.path.join("memory.oom.group"),"1")?;
        write(&g.path.join("pids.max"),&pids_max.to_string())?;
        OpenOptions::new().write(true).open(g.path.join("cgroup.kill"))?;
        Ok(g)
    }
    pub fn process_metrics(&self)->io::Result<serde_json::Value>{
        let number=|file:&str|->io::Result<u64>{fs::read_to_string(self.path.join(file))?.trim().parse().map_err(|_|invalid("invalid cgroup counter"))};
        let counters=|file:&str|->io::Result<std::collections::BTreeMap<String,u64>>{
            let data=fs::read_to_string(self.path.join(file))?;let mut result=std::collections::BTreeMap::new();
            for line in data.lines(){let mut p=line.split_whitespace();let k=p.next().ok_or_else(||invalid("missing counter name"))?;let v=p.next().ok_or_else(||invalid("missing counter value"))?.parse().map_err(|_|invalid("invalid counter value"))?;result.insert(k.to_owned(),v);}
            Ok(result)
        };
        Ok(serde_json::json!({"memory_current_bytes":number("memory.current")?,"pids_current":number("pids.current")?,"cpu_stat":counters("cpu.stat")?,"memory_events":counters("memory.events")?,"pids_events":counters("pids.events")?}))
    }
    pub fn attach_file(&self)->io::Result<File>{OpenOptions::new().write(true).open(self.path.join("cgroup.procs"))}
    pub fn clear(&self)->io::Result<()>{Self::clear_path(&self.path)}
    fn clear_path(path:&Path)->io::Result<()>{
        write(&path.join("cgroup.kill"),"1")?;
        let deadline=Instant::now()+Duration::from_secs(5);
        loop{
            let events=fs::read_to_string(path.join("cgroup.events"))?;
            if events.lines().any(|l|l=="populated 0"){return Ok(())}
            if Instant::now()>=deadline{return Err(io::Error::new(io::ErrorKind::TimedOut,"cgroup still populated"))}
            std::thread::sleep(Duration::from_millis(25));
        }
    }
}
impl Drop for Group{
    fn drop(&mut self){
        if let Err(e)=self.clear().and_then(|_|fs::remove_dir(&self.path)){
            eprintln!("TENSEKAI_CGROUP_CLEANUP_FAILED: {e}");
        }
    }
}
