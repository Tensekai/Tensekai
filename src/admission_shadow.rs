//! Opt-in observer in the real standalone satellite. It publishes structural
//! candidates for diagnostics, never routing modes or neutral snapshots.
use crate::admission_watch::{Candidate, Disposition, Entrypoint, Observer, Publication};
use serde::Deserialize;
use sha2::{Digest,Sha256};
use std::{
    fs::{self, File},
    io::{self, Read, Seek, Write},
    os::{fd::{AsRawFd,FromRawFd,RawFd}, unix::fs::{MetadataExt, PermissionsExt}},
    path::{Path, PathBuf},
    process::{Command, Stdio},
    sync::{Arc, atomic::{AtomicBool, Ordering}},
    thread::{self, JoinHandle},
    time::{Duration, Instant},
};
const PHP_SOURCE:&str=include_str!("../adapters/runtime/tools/EntrypointInspector.php");
const POLL:Duration=Duration::from_millis(250);
const PHP_TIME:Duration=Duration::from_millis(750);
const PASS_TIME:Duration=Duration::from_secs(2);

fn run_tool(php:&Path,bytes:&[u8],stop:&AtomicBool,deadline:Instant,neutral_version:Option<&str>,snapshot:bool)->io::Result<Vec<u8>>{
    if stop.load(Ordering::Relaxed)||Instant::now()>=deadline{return Err(io::ErrorKind::Interrupted.into())}
    let fd=unsafe{libc::memfd_create(c"tensekai-source".as_ptr(),libc::MFD_CLOEXEC)};
    if fd<0{return Err(io::Error::last_os_error())}
    let mut input=unsafe{File::from_raw_fd(fd)};
    input.write_all(bytes)?;
    input.rewind()?;
    // Constant, embedded program; the observed PHP is stdin data only.
    let mut code=PHP_SOURCE.strip_prefix("<?php").ok_or_else(||io::Error::other("missing inspector prefix"))?.to_owned();
    if neutral_version.is_some(){
        code.push_str(r#"
if (!\PHP_ZTS || \PHP_VERSION !== $argv[1]) exit(12);
$source = stream_get_contents(\STDIN, EntrypointInspector::MAX_BYTES + 1);
$plan = \json_encode(\is_string($source) ? EntrypointInspector::neutralPlan($source) : null, \JSON_THROW_ON_ERROR);
echo \strlen($plan) <= 4096 ? $plan : 'null';
"#);
    }else if snapshot{
        code.push_str(r#"
$source = stream_get_contents(\STDIN, EntrypointInspector::MAX_BYTES + 1);
echo \is_string($source) ? EntrypointInspector::inspectSnapshot($source) : 'classic';
"#);
    }else{
        code.push_str(r#"
$source = stream_get_contents(\STDIN, EntrypointInspector::MAX_BYTES + 1);
echo \is_string($source) ? EntrypointInspector::inspect($source) : 'classic';
"#);
    }
    let mut command=Command::new(php);
    command.env_clear().current_dir("/").args(["-n","-d","memory_limit=32M","-r",&code]);
    if let Some(version)=neutral_version{command.args(["--",version]);}
    let mut child=command.stdin(Stdio::from(input)).stdout(Stdio::piped()).stderr(Stdio::null()).spawn()?;
    let expires=deadline.min(Instant::now()+PHP_TIME);
    loop{
        match child.try_wait(){
            Ok(Some(s))=>{
                if !s.success(){return Err(io::Error::other("inspector failed"))}
                let mut bytes=Vec::new();
                child.stdout.take().ok_or_else(||io::Error::other("missing inspector output"))?
                    .take(4097).read_to_end(&mut bytes)?;
                if bytes.len()>4096{return Err(io::Error::other("inspector output limit"))}
                return Ok(bytes);
            }
            Ok(None) if Instant::now()<expires&&!stop.load(Ordering::Relaxed)=>thread::sleep(Duration::from_millis(5)),
            _=>{let _=child.kill();let _=child.wait();return Err(io::ErrorKind::TimedOut.into())}
        }
    }
}

pub(crate) fn inspect_snapshot_adapter(php:&Path,source:&[u8])->io::Result<Option<&'static str>> {
    match run_tool(php,source,&AtomicBool::new(false),Instant::now()+PASS_TIME,None,true)?.as_slice() {
        b"laravel"=>Ok(Some("laravel")),
        b"symfony"=>Ok(Some("symfony")),
        b"php"=>Ok(Some("php")),
        b"classic"=>Ok(None),
        _=>Err(io::Error::other("invalid snapshot inspector output")),
    }
}

fn run(php:&Path,bytes:&[u8],stop:&AtomicBool,deadline:Instant)->io::Result<Candidate>{
    match run_tool(php,bytes,stop,deadline,None,false)?.as_slice(){
        b"combined-candidate"=>Ok(Candidate::Combined),
        b"split-candidate"=>Ok(Candidate::Split),
        b"classic"=>Ok(Candidate::Classic),
        _=>Err(io::Error::other("invalid inspector output")),
    }
}

// Manager has opened a protected runtime-catalog executable. Keep its exact
// descriptor rather than resolving a user-controlled program name or PATH.
pub(crate) fn pinned_cli(value:&str,protected_fds:&[RawFd])->io::Result<File>{
    let fd:RawFd=value.parse().ok().filter(|n|*n>=3&&!protected_fds.contains(n))
        .ok_or_else(||io::Error::other("invalid approved CLI descriptor"))?;
    if unsafe{libc::fcntl(fd,libc::F_SETFD,libc::FD_CLOEXEC)}!=0{return Err(io::Error::last_os_error())}
    let f=unsafe{File::from_raw_fd(fd)};
    let m=f.metadata()?;
    if !m.is_file()||m.uid()!=0||m.mode()&0o6022!=0||m.mode()&0o111==0{
        return Err(io::Error::other("approved CLI must be a protected executable"))
    }
    Ok(f)
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct LiteralPlan{schema:u8,shape:String,state:serde_json::Value}

fn valid_literal(value:&serde_json::Value,depth:usize,nodes:&mut usize)->bool{
    *nodes+=1;
    if *nodes>128||depth>6{return false}
    match value{
        serde_json::Value::Null|serde_json::Value::Bool(_)=>true,
        serde_json::Value::Number(n)=>n.as_u64().is_some_and(|v|v<=999_999_999),
        serde_json::Value::String(s)=>s.len()<=256&&s.bytes().all(|b|(32..=126).contains(&b)&&b!=39&&b!=92),
        serde_json::Value::Array(a)=>a.iter().all(|v|valid_literal(v,depth+1,nodes)),
        serde_json::Value::Object(_)=>false,
    }
}

pub(crate) fn bind_neutral_plan(cli:&File,version:&str,source:&[u8],scope:[u8;32])->Option<crate::managed_plan_wire::Offer>{
    let executable=PathBuf::from(format!("/proc/self/fd/{}",cli.as_raw_fd()));
    let out=run_tool(&executable,source,&AtomicBool::new(false),Instant::now()+PASS_TIME,Some(version),false).ok()?;
    let plan:LiteralPlan=serde_json::from_slice(&out).ok()?;
    let mut nodes=0;
    if plan.schema!=1||!matches!(plan.shape.as_str(),"combined-candidate"|"split-candidate")||
        !valid_literal(&plan.state,0,&mut nodes){
        return None
    }
    Some(crate::managed_plan_wire::Offer{scope,source:Sha256::digest(source).into(),plan:out})
}

pub(crate) struct Shadow{stop:Arc<AtomicBool>,worker:Option<JoinHandle<()>>,
    #[cfg(feature="experimental-ci-snapshot-bridge")]
    pub(crate) publication:Publication,
}
impl Shadow{
    pub(crate) fn start(php:PathBuf,root:&Path,groups:std::collections::BTreeMap<PathBuf,Vec<Entrypoint>>)->io::Result<Self>{
        // Operator-supplied tool path, never from a tenant file. The shadow
        // experimental path is standalone and unprivileged only.
        let uid=unsafe{libc::geteuid()};
        if uid==0||!php.is_absolute()||fs::canonicalize(&php)?!=php||php.starts_with(root){
            return Err(io::Error::other("use an unprivileged standalone satellite and trusted canonical PHP CLI outside the deploy root"))
        }
        let m=fs::metadata(&php)?;
        if !m.is_file()||!matches!(m.uid(),0)&&m.uid()!=uid||m.permissions().mode()&0o022!=0{
            return Err(io::Error::other("unsafe inspector PHP CLI"))
        }
        if groups.is_empty()||groups.len()>32{return Err(io::Error::other("invalid observer scope count"))}
        let root_fd=File::open(root)?;
        // Each application has its own generation and publication, even when
        // sharing a satellite. The legacy root fixture can only bind root.
        let bridge_publication=Publication::default();
        let mut observers=Vec::with_capacity(groups.len());
        for (mode_path,routes) in groups{
            let publication=if mode_path.as_path()==Path::new("Madosho"){bridge_publication.clone()}else{Publication::default()};
            let observer=Observer::new_at(root_fd.try_clone()?,mode_path.clone(),routes,publication.clone())?;
            observers.push((mode_path,publication,observer));
        }
        let stop=Arc::new(AtomicBool::new(false));let signal=stop.clone();
        let worker=thread::Builder::new().name("tensekai-admission-observer".into()).spawn(move||{
            while !signal.load(Ordering::Acquire){
                for (mode_path,publication,observer) in &mut observers{
                if signal.load(Ordering::Acquire){break}
                let deadline=Instant::now()+PASS_TIME;
                let changed=observer.reconcile(|bytes|run(&php,bytes,&signal,deadline).unwrap_or(Candidate::Classic));
                if changed{
                    if let Some(snapshot)=publication.snapshot(){
                        let candidates=snapshot.candidates.values().filter(|v|**v!=Candidate::Classic).count();
                        let classic_no_split=snapshot.candidates.keys().filter(|script|
                            snapshot.disposition(script)==Disposition::ClassicNoSupportedSplit).count();
                        eprintln!("TENSEKAI_ADMISSION_SHADOW epoch={} candidates={} routes={} requested_isekai={} classic_no_supported_split={} scope={:?}",
                            snapshot.epoch,candidates,snapshot.candidates.len(),snapshot.requested_isekai,classic_no_split,mode_path);
                    }
                }
                }
                thread::park_timeout(POLL);
            }
        })?;
        Ok(Self{stop,worker:Some(worker),
            #[cfg(feature="experimental-ci-snapshot-bridge")]
            publication:bridge_publication,
        })
    }
}
impl Drop for Shadow{
    fn drop(&mut self){
        self.stop.store(true,Ordering::Release);
        if let Some(t)=self.worker.take(){t.thread().unpark();let _=t.join();}
    }
}
