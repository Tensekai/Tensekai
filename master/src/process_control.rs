//! Versioned root-only local control protocol and durable CLI definitions.
//! The daemon resolves site identities; requests never specify UID/GID.
use crate::{process_fleet::Spec,process_logs::private_dir,process_manager::{Definition,Policy,Restart,safe_name},cgroup::Limits};
use serde::{Deserialize,Serialize};
use std::{collections::HashMap,fs::{self,File,OpenOptions},io::{self,Read,Write},os::{fd::AsRawFd,unix::{fs::{FileTypeExt,MetadataExt,OpenOptionsExt,PermissionsExt},net::{UnixListener,UnixStream}}},path::{Path,PathBuf},time::Duration};
const MAX:usize=128*1024;
const REGISTRY_MAX:u64=8*1024*1024;
pub const SOCKET:&str="control.sock";
fn invalid(s:&str)->io::Error{io::Error::new(io::ErrorKind::InvalidInput,s)}
#[derive(Clone)]
pub struct SiteIdentity{pub host:String,pub uid:u32,pub gid:u32,pub php_cli:Option<PhpCli>}
#[derive(Clone)]
pub struct PhpCli{pub binary:PathBuf,pub version:String,pub args:Vec<String>}
impl PhpCli{
    pub fn resolve(def:&Definition,cli:Option<&Self>)->io::Result<Definition>{
        let mut resolved=def.clone();
        if def.executable!=Path::new("php"){return Ok(resolved)}
        let cli=cli.ok_or_else(||invalid("site has no approved PHP CLI companion"))?;
        // Administrator-controlled runtime, never the system PATH. Disable
        // implicit system ini scan; use the accepted site's ini and extensions.
        resolved.executable=cli.binary.clone();
        resolved.args=cli.args.iter().chain(&def.args).cloned().collect();
        resolved.env.remove("PHPRC");resolved.env.insert("PHP_INI_SCAN_DIR".into(),String::new());
        resolved.validate().map_err(invalid)?;Ok(resolved)
    }
}
#[derive(Clone,Deserialize,Serialize)]
#[serde(deny_unknown_fields)]
pub struct Entry{pub host:String,pub uid:u32,pub gid:u32,pub spec:Spec}
#[derive(Deserialize,Serialize)]
#[serde(deny_unknown_fields)]
struct Registry{version:u8,entries:Vec<Entry>}
fn checked(f:&File,limit:u64)->io::Result<()>{
    let m=f.metadata()?;
    if !m.is_file()||m.uid()!=0||m.nlink()!=1||m.mode()&0o777!=0o600||m.len()>limit{return Err(invalid("invalid private process registry file"))}
    Ok(())
}
pub fn load(root:&Path)->io::Result<Vec<Entry>>{
    private_dir(root)?;
    let f=match OpenOptions::new().read(true).custom_flags(libc::O_NOFOLLOW|libc::O_NONBLOCK).open(root.join("registry.json")){
        Ok(f)=>f,Err(e) if e.kind()==io::ErrorKind::NotFound=>return Ok(Vec::new()),Err(e)=>return Err(e)
    };
    checked(&f,REGISTRY_MAX)?;
    let mut data=Vec::new();f.take(REGISTRY_MAX+1).read_to_end(&mut data)?;
    if data.len() as u64>REGISTRY_MAX{return Err(invalid("process registry too large"))}
    let r:Registry=serde_json::from_slice(&data).map_err(io::Error::other)?;
    if r.version!=1||r.entries.len()>crate::process_fleet::MAX_PROCESSES{return Err(invalid("invalid process registry version or count"))}
    Ok(r.entries)
}
pub fn save(root:&Path,entries:&[Entry])->io::Result<()>{
    private_dir(root)?;
    if entries.len()>crate::process_fleet::MAX_PROCESSES{return Err(invalid("too many registered processes"))}
    let data=serde_json::to_vec(&Registry{version:1,entries:entries.to_vec()}).map_err(io::Error::other)?;
    if data.len() as u64>REGISTRY_MAX{return Err(invalid("process registry too large"))}
    let mut nonce=[0u8;16];getrandom::getrandom(&mut nonce).map_err(|_|invalid("registry nonce unavailable"))?;
    let hex:String=nonce.iter().map(|b|format!("{b:02x}")).collect();
    let tmp=root.join(format!(".registry-{hex}"));
    let mut f=OpenOptions::new().write(true).create_new(true).mode(0o600).custom_flags(libc::O_NOFOLLOW).open(&tmp)?;
    let r=(||{f.write_all(&data)?;f.sync_all()?;fs::rename(&tmp,root.join("registry.json"))?;File::open(root)?.sync_all()})();
    if r.is_err(){let _=fs::remove_file(tmp);}r
}
#[derive(Deserialize,Serialize)]
#[serde(deny_unknown_fields)]
pub struct Request{pub version:u8,pub operation:Operation}
#[derive(Deserialize,Serialize)]
#[serde(tag="op",rename_all="snake_case",deny_unknown_fields)]
pub enum Operation{
    List,
    Save,
    Status{site:String,name:String},
    Start{site:String,name:String},
    Stop{site:String,name:String},
    Restart{site:String,name:String},
    Register{site:String,spec:Spec},
    Delete{site:String,name:String},
    Update{site:String,spec:Spec},
    Logs{site:String,name:String,stderr:bool,bytes:usize},
    Events{site:String,name:String,after:u64},
}
#[derive(Deserialize,Serialize)]
#[serde(deny_unknown_fields)]
pub struct Response{pub version:u8,pub ok:bool,pub data:serde_json::Value}
impl Response{
    pub fn ok(data:serde_json::Value)->Self{Self{version:1,ok:true,data}}
    pub fn error(message:&str)->Self{Self{version:1,ok:false,data:serde_json::json!({"error":message})}}
}
fn root_peer(s:&UnixStream)->io::Result<()>{
    let mut cred:libc::ucred=unsafe{std::mem::zeroed()};
    let mut size=std::mem::size_of::<libc::ucred>() as libc::socklen_t;
    if unsafe{libc::getsockopt(s.as_raw_fd(),libc::SOL_SOCKET,libc::SO_PEERCRED,(&mut cred as *mut libc::ucred).cast(),&mut size)}!=0{return Err(io::Error::last_os_error())}
    if cred.uid!=0||size as usize!=std::mem::size_of::<libc::ucred>(){return Err(io::Error::new(io::ErrorKind::PermissionDenied,"process control requires root peer"))}
    Ok(())
}
fn read_frame<T:for<'a>Deserialize<'a>>(s:&mut UnixStream)->io::Result<T>{
    let mut header=[0u8;4];s.read_exact(&mut header)?;
    let n=u32::from_be_bytes(header) as usize;
    if n==0||n>MAX{return Err(invalid("invalid process control frame length"))}
    let mut data=vec![0;n];s.read_exact(&mut data)?;
    serde_json::from_slice(&data).map_err(io::Error::other)
}
fn write_frame<T:Serialize>(s:&mut UnixStream,v:&T)->io::Result<()>{
    let data=serde_json::to_vec(v).map_err(io::Error::other)?;
    if data.is_empty()||data.len()>MAX{return Err(invalid("process control frame too large"))}
    s.write_all(&(data.len() as u32).to_be_bytes())?;s.write_all(&data)
}
pub struct Control{listener:UnixListener,path:PathBuf,_lock:File}
impl Control{
    pub fn bind(root:&Path)->io::Result<Self>{
        private_dir(root)?;
        let lock=OpenOptions::new().read(true).write(true).create(true).mode(0o600).custom_flags(libc::O_NOFOLLOW|libc::O_NONBLOCK).open(root.join(".manager.lock"))?;
        checked(&lock,1024)?;
        if unsafe{libc::flock(lock.as_raw_fd(),libc::LOCK_EX|libc::LOCK_NB)}!=0{return Err(io::Error::last_os_error())}
        let path=root.join(SOCKET);
        // The exclusive manager lock is held, and the directory is root
        // private. Reclaim only a dead, root-owned socket, never a live one
        // or an unexpected filesystem entry.
        match fs::symlink_metadata(&path){
            Ok(m)=>{
                if !m.file_type().is_socket()||m.uid()!=0||m.mode()&0o077!=0{return Err(invalid("invalid existing control socket"))}
                match UnixStream::connect(&path){
                    Err(e) if e.raw_os_error()==Some(libc::ECONNREFUSED)=>fs::remove_file(&path)?,
                    _=>return Err(invalid("existing process control socket may be active"))
                }
            },
            Err(e) if e.kind()==io::ErrorKind::NotFound=>{},
            Err(e)=>return Err(e)
        }
        let listener=UnixListener::bind(&path)?;
        let control=Self{listener,path,_lock:lock};
        fs::set_permissions(&control.path,fs::Permissions::from_mode(0o600))?;
        control.listener.set_nonblocking(true)?;
        Ok(control)
    }
    pub fn accept(&self)->io::Result<Option<(UnixStream,Request)>>{
        let(mut stream,_)=match self.listener.accept(){Ok(x)=>x,Err(e) if e.kind()==io::ErrorKind::WouldBlock=>return Ok(None),Err(e)=>return Err(e)};
        root_peer(&stream)?;
        stream.set_nonblocking(false)?;
        stream.set_read_timeout(Some(Duration::from_millis(250)))?;
        stream.set_write_timeout(Some(Duration::from_millis(250)))?;
        let request:Request=read_frame(&mut stream)?;
        if request.version!=1{return Err(invalid("unsupported process control version"))}
        Ok(Some((stream,request)))
    }
    pub fn reply(mut s:UnixStream,response:&Response)->io::Result<()>{write_frame(&mut s,response)}
}
impl Drop for Control{fn drop(&mut self){let _=fs::remove_file(&self.path);}}
pub(crate) fn exchange(root:&Path,operation:Operation)->io::Result<Response>{
    if unsafe{libc::geteuid()}!=0{return Err(io::Error::new(io::ErrorKind::PermissionDenied,"process control requires root"))}
    private_dir(root)?;
    let mut stream=UnixStream::connect(root.join(SOCKET))?;
    root_peer(&stream)?;
    stream.set_read_timeout(Some(Duration::from_secs(15)))?;stream.set_write_timeout(Some(Duration::from_secs(2)))?;
    write_frame(&mut stream,&Request{version:1,operation})?;
    let r:Response=read_frame(&mut stream)?;
    if r.version!=1{return Err(invalid("unsupported process control response version"))}
    Ok(r)
}
fn take_flag(args:&[String],i:&mut usize)->io::Result<String>{
    *i+=1;let v=args.get(*i).ok_or_else(||invalid("missing option value"))?.clone();*i+=1;Ok(v)
}
fn parse(args:&[String])->io::Result<(PathBuf,Operation)>{
    let mut root=PathBuf::from("/var/lib/tensekai/processes");
    let mut i=0;
    if args.first().is_some_and(|x|x=="--state-dir"){root=PathBuf::from(take_flag(args,&mut i)?);}
    let op=args.get(i).ok_or_else(||invalid("process subcommand required"))?.as_str();i+=1;
    if i==args.len(){match op{"list"=>return Ok((root,Operation::List)),"save"=>return Ok((root,Operation::Save)),_=>{}}}
    let mut site=None;let mut name=None;let mut cwd=None;
    let mut limits=Limits{cpu_millis:1000,memory_mib:256,pids_max:64};
    let mut policy=Policy{restart:Restart::Always,..Policy::default()};
    let mut env=HashMap::from([("PATH".into(),"/usr/bin:/bin".into())]);
    let mut custom=false;let mut command=None;
    let mut logs=crate::process_logs::Policy::default();
    let mut health_tcp=None;let mut health_restart=false;
    let mut health_interval=5000u64;let mut health_timeout=1000u64;let mut health_grace=15000u64;let mut health_failures=3u32;let mut health_custom=false;
    let mut stderr=false;let mut bytes=8192usize;let mut after=0u64;let mut read_options=false;
    while i<args.len(){
        let key=args[i].as_str();
        if key=="--"{i+=1;command=Some(&args[i..]);break}
        match key{
            "--stderr" if op=="logs"=>{stderr=true;read_options=true;i+=1;},
            "--bytes" if op=="logs"=>{bytes=take_flag(args,&mut i)?.parse().map_err(io::Error::other)?;read_options=true;},
            "--after" if op=="watch"||op=="events"=>{after=take_flag(args,&mut i)?.parse().map_err(io::Error::other)?;read_options=true;},
            "--health-tcp" if health_tcp.is_none()=>{health_tcp=Some(take_flag(args,&mut i)?.parse().map_err(io::Error::other)?);custom=true;},
            "--health-restart"=>{health_restart=true;custom=true;i+=1;},
            "--health-interval-ms"=>{health_interval=take_flag(args,&mut i)?.parse().map_err(io::Error::other)?;custom=true;health_custom=true;},
            "--health-timeout-ms"=>{health_timeout=take_flag(args,&mut i)?.parse().map_err(io::Error::other)?;custom=true;health_custom=true;},
            "--health-grace-ms"=>{health_grace=take_flag(args,&mut i)?.parse().map_err(io::Error::other)?;custom=true;health_custom=true;},
            "--health-failures"=>{health_failures=take_flag(args,&mut i)?.parse().map_err(io::Error::other)?;custom=true;health_custom=true;},
            "--log-max-mib"=>{logs.max_mib=take_flag(args,&mut i)?.parse().map_err(io::Error::other)?;custom=true;},
            "--log-rotations"=>{logs.rotations=take_flag(args,&mut i)?.parse().map_err(io::Error::other)?;custom=true;},
            "--site" if site.is_none()=>site=Some(take_flag(args,&mut i)?),
            "--name" if name.is_none()=>name=Some(take_flag(args,&mut i)?),
            "--cwd" if cwd.is_none()=>{cwd=Some(PathBuf::from(take_flag(args,&mut i)?));custom=true;},
            "--cpu-millis"=>{limits.cpu_millis=take_flag(args,&mut i)?.parse().map_err(io::Error::other)?;custom=true;},
            "--memory-mib"=>{limits.memory_mib=take_flag(args,&mut i)?.parse().map_err(io::Error::other)?;custom=true;},
            "--pids-max"=>{limits.pids_max=take_flag(args,&mut i)?.parse().map_err(io::Error::other)?;custom=true;},
            "--downtime-alert-ms"=>{policy.downtime_alert_ms=take_flag(args,&mut i)?.parse().map_err(io::Error::other)?;custom=true;},
            "--max-retries"=>{policy.max_retries=take_flag(args,&mut i)?.parse().map_err(io::Error::other)?;custom=true;},
            "--restart"=>{policy.restart=match take_flag(args,&mut i)?.as_str(){"always"=>Restart::Always,"on_failure"=>Restart::OnFailure,"never"=>Restart::Never,_=>return Err(invalid("invalid restart policy"))};custom=true;},
            "--env"=>{let v=take_flag(args,&mut i)?;let(k,v)=v.split_once('=').ok_or_else(||invalid("expected KEY=VALUE"))?;env.insert(k.to_owned(),v.to_owned());custom=true;},
            _=>return Err(invalid("unknown or duplicate process option"))
        }
    }
    let site=site.ok_or_else(||invalid("--site required"))?;
    let name=name.ok_or_else(||invalid("--name required"))?;
    if !safe_name(&name){return Err(invalid("invalid process name"))}
    let operation=match (op,command){
        ("start"|"update",Some(argv)) if !read_options=>{
            let executable=argv.first().ok_or_else(||invalid("missing executable after --"))?;
            let executable=PathBuf::from(executable);
            if (health_restart||health_custom)&&health_tcp.is_none(){return Err(invalid("--health-restart requires --health-tcp"))}
            let health=health_tcp.map(|tcp|crate::process_health::Config{tcp,interval_ms:health_interval,timeout_ms:health_timeout,startup_grace_ms:health_grace,failure_threshold:health_failures,restart_on_unhealthy:health_restart});
            let spec=Spec{command:Definition{name,executable,args:argv[1..].to_vec(),cwd:cwd.ok_or_else(||invalid("--cwd required when registering"))?,env,policy,health,logs},limits,auto_start:true};
            spec.command.validate().map_err(invalid)?;spec.limits.validate()?;
            if op=="update"{Operation::Update{site,spec}}else{Operation::Register{site,spec}}
        }
        ("start",None) if !custom=>Operation::Start{site,name},
        ("stop",None) if !custom=>Operation::Stop{site,name},
        ("restart",None) if !custom=>Operation::Restart{site,name},
        ("status",None) if !custom=>Operation::Status{site,name},
        ("delete",None) if !custom=>Operation::Delete{site,name},
        ("logs",None) if !custom&&(1..=32768).contains(&bytes)=>Operation::Logs{site,name,stderr,bytes},
        ("watch"|"events",None) if !custom=>Operation::Events{site,name,after},
        _=>return Err(invalid("invalid process command/options"))
    };
    Ok((root,operation))
}
pub fn cli(args:&[String])->Result<(),Box<dyn std::error::Error>>{
    let(root,op)=parse(args)?;
    let sub=if args.first().is_some_and(|s|s=="--state-dir"){args.get(2)}else{args.first()};
    if let Operation::Events{site,name,after}= &op{
        let mut after=*after;
        loop{
            let r=exchange(&root,Operation::Events{site:site.clone(),name:name.clone(),after})?;
            if !r.ok{return Err("process events rejected".into())}
            if r.data["gap"].as_bool()==Some(true){eprintln!("TENSEKAI_PROCESS_EVENT_GAP: older events rotated away");}
            let next=r.data["next"].as_u64().ok_or("missing event cursor")?;
            if sub.is_some_and(|s|s=="events"){println!("{}",serde_json::to_string_pretty(&r.data)?);return Ok(())}
            let events=r.data["events"].as_array().ok_or("missing events")?;
            for e in events{println!("{}",serde_json::to_string(e)?);}
            std::io::stdout().flush()?;
            after=next;
            if after>=r.data["latest"].as_u64().unwrap_or(after){std::thread::sleep(Duration::from_secs(1));}
        }
    }
    let log_output=matches!(&op,Operation::Logs{..});
    let r=exchange(&root,op)?;
    if !r.ok{eprintln!("{}",serde_json::to_string_pretty(&r.data)?);return Err("process operation rejected".into())}
    if log_output{
        use base64::Engine;
        let raw=base64::engine::general_purpose::STANDARD.decode(r.data["data"].as_str().ok_or("missing process log data")?)?;
        // Never pass control characters from untrusted application output
        // directly to an administrator terminal.
        for c in String::from_utf8_lossy(&raw).chars(){
            if c.is_control()&&c!='\n'&&c!='\t'{print!("{}",c.escape_default());}else{print!("{c}");}
        }
        std::io::stdout().flush()?;
    }else{println!("{}",serde_json::to_string_pretty(&r.data)?);}
    Ok(())
}
#[cfg(test)]
mod tests{
    use super::*;
    #[test]fn cli_register_and_existing_start(){
        let args=["start","--site","ariel.test","--name","sync","--cwd","/srv/ariel","--","php","ariel","sync:run"].map(str::to_owned);
        let(_,op)=parse(&args).unwrap();
        match op{Operation::Register{site,spec}=>{assert_eq!(site,"ariel.test");assert_eq!(spec.command.executable,PathBuf::from("php"));assert_eq!(spec.command.args,vec!["ariel","sync:run"]);},_=>panic!("wrong operation")}
        let args=["start","--site","ariel.test","--name","sync"].map(str::to_owned);
        assert!(matches!(parse(&args).unwrap().1,Operation::Start{..}));
        let args=["stop","--site","ariel.test","--name","sync","--cpu-millis","500"].map(str::to_owned);
        assert!(parse(&args).is_err());
    }
    #[test]fn managed_php_is_resolved_only_from_approved_site(){
        let args=["start","--site","ariel.test","--name","sync","--cwd","/srv/ariel","--","php","ariel","sync:run"].map(str::to_owned);
        let Operation::Register{spec,..}=parse(&args).unwrap().1 else{panic!("expected registration")};
        assert!(PhpCli::resolve(&spec.command,None).is_err());
        let cli=PhpCli{binary:"/opt/runtime/php-cli".into(),version:"8.5.13".into(),args:vec!["-c".into(),"/etc/site/php.ini".into()]};
        let resolved=PhpCli::resolve(&spec.command,Some(&cli)).unwrap();
        assert_eq!(resolved.executable,cli.binary);assert_eq!(resolved.args,vec!["-c","/etc/site/php.ini","ariel","sync:run"]);
        assert_eq!(resolved.env.get("PHP_INI_SCAN_DIR").map(String::as_str),Some(""));
        assert_eq!(spec.command.executable,PathBuf::from("php"));
    }
    #[test]fn observation_and_mutation_parser(){
        let args=["watch","--site","ariel.test","--name","sync","--after","17"].map(str::to_owned);
        assert!(matches!(parse(&args).unwrap().1,Operation::Events{after:17,..}));
        let args=["logs","--site","ariel.test","--name","sync","--stderr","--bytes","32768"].map(str::to_owned);
        assert!(matches!(parse(&args).unwrap().1,Operation::Logs{stderr:true,bytes:32768,..}));
        let args=["logs","--site","ariel.test","--name","sync","--bytes","32769"].map(str::to_owned);
        assert!(parse(&args).is_err());
        let args=["delete","--site","ariel.test","--name","sync"].map(str::to_owned);
        assert!(matches!(parse(&args).unwrap().1,Operation::Delete{..}));
    }
    #[test]fn save_checkpoint_parser(){
        let args=["save"].map(str::to_owned);
        assert!(matches!(parse(&args).unwrap().1,Operation::Save));
        let args=["--state-dir","/var/lib/tensekai/custom","save"].map(str::to_owned);
        let (root,op)=parse(&args).unwrap();
        assert_eq!(root,PathBuf::from("/var/lib/tensekai/custom"));
        assert!(matches!(op,Operation::Save));
        let args=["save","--name","sync"].map(str::to_owned);
        assert!(parse(&args).is_err());
    }
}
