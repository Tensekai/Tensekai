//! Per-instance configuration. Paths are relative to the TOML file, not cwd.
//! Experimental safety gate: loopback only, one trusted application/process.
use serde::Deserialize;
use std::{error::Error, net::SocketAddr, path::{Path,PathBuf}};

type Result<T> = std::result::Result<T, Box<dyn Error>>;
fn default_listen()->SocketAddr { "127.0.0.1:8080".parse().unwrap() }
fn default_threads()->usize { std::thread::available_parallelism().map(|v|v.get()).unwrap_or(4).min(128) }
fn default_public()->PathBuf { "public".into() }
fn default_ini()->PathBuf { "php.ini".into() }
fn default_true()->bool {true}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Server {
    #[serde(default="default_listen")] listen:SocketAddr,
    #[serde(default="default_threads")] php_threads:usize,
    max_inflight:Option<usize>,
    #[serde(default)] tls:Option<Tls>,
    #[serde(default)] hosts:Vec<String>,
    http2_max_streams:Option<u32>,
    http3:Option<crate::quic_transport::Limits>,
}
impl Default for Server {
    fn default()->Self { Self { listen:default_listen(), php_threads:default_threads(),max_inflight:None,tls:None,hosts:Vec::new(),http2_max_streams:None,http3:None } }
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Tls { certificate:PathBuf, private_key:PathBuf, #[serde(default)] reject_expired:bool }
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Application { root:PathBuf, #[serde(default="default_public")] public:PathBuf, #[serde(default)] observer_root:Option<PathBuf> }
fn default_isekai_count()->usize{32}
fn default_restore_verify_interval()->u64{1024}
fn default_restore_verify_step()->u64{1}
#[derive(Clone,Copy,Debug,Deserialize)]
#[serde(deny_unknown_fields)]
pub struct IsekaiConfig{
    #[serde(default="default_isekai_count")]
    pub count:usize,
    #[serde(default)]
    pub prewarm:Option<usize>,
    #[serde(default="default_true")]
    pub adaptive:bool,
}
impl IsekaiConfig{
    pub fn prewarm_count(self)->usize{self.prewarm.unwrap_or(self.count)}
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Php { #[serde(default)] isekai:Option<IsekaiConfig>, #[serde(default="default_restore_verify_interval")] restore_verify_interval:u64, #[serde(default="default_restore_verify_step")] restore_verify_step:u64, #[serde(default)] extensions:Vec<String>, #[serde(default)] required_extensions:Vec<String>, #[serde(default,rename="runtime_id")] _runtime_id:Option<String>, #[serde(default)] locked_ini:Vec<String>, #[serde(default="default_ini")] ini:PathBuf, #[serde(default)] entrypoints:Option<Vec<String>>, #[serde(default)] application_roots:std::collections::BTreeMap<String,PathBuf>, #[serde(default="default_true")] forward_authorization:bool, #[serde(default)] persistent_bootstrap:Option<PathBuf>, #[serde(default)] persistent:bool, #[serde(default)] persistent_auto:bool, #[serde(default="crate::persistent_watch::default_excludes")] persistent_watch_exclude:Vec<PathBuf> }
impl Default for Php { fn default()->Self { Self { isekai:None,restore_verify_interval:default_restore_verify_interval(),restore_verify_step:default_restore_verify_step(),extensions:Vec::new(),required_extensions:Vec::new(),_runtime_id:None,locked_ini:Vec::new(),ini:default_ini(),entrypoints:None,application_roots:Default::default(),forward_authorization:true,persistent_bootstrap:None,persistent:false,persistent_auto:false,persistent_watch_exclude:crate::persistent_watch::default_excludes() } } }
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct FileConfig {
    #[serde(default)] server:Server,
    application:Application,
    #[serde(default,rename="static")] static_policy:crate::static_http::Policy,
    #[serde(default)] php:Php,
    #[serde(default)] access:crate::access::Config,
    #[serde(default)] response:crate::response_policy::Config,
    logging:Option<crate::telemetry::Config>,
    proxy:Option<crate::reverse_proxy::Config>,
    private_delivery:Option<crate::private_delivery::Config>,
}
// Default public PHP discovery is automatic. Hidden/dependency trees and
// symlinks never become implicit entrypoints; an explicit administrator
// allowlist remains authoritative when supplied.
fn discover_public_php(public:&Path)->Result<Vec<String>>{
    let mut stack=vec![(PathBuf::new(),0usize)];let mut entries=0usize;
    let mut scripts=Vec::new();
    while let Some((relative,depth))=stack.pop(){
        if depth>32{return Err("public PHP discovery depth exceeded".into())}
        for entry in std::fs::read_dir(public.join(&relative))?{
            let entry=entry?;entries+=1;if entries>65536{return Err("public PHP discovery entry limit exceeded".into())}
            let name=entry.file_name();let Some(name)=name.to_str()else{continue};
            if name.starts_with('.')||matches!(name,"vendor"|"node_modules"){continue}
            let rel=relative.join(name);let ty=entry.file_type()?;
            if ty.is_dir(){stack.push((rel,depth+1));continue}
            if !ty.is_file()||!name.ends_with(".php"){continue}
            let Some(path)=rel.to_str().map(|v|format!("/{v}"))else{continue};
            if path.contains('%')||crate::routing::normalize(&path).as_deref()!=Some(path.as_str()){continue}
            scripts.push(path);if scripts.len()>4096{return Err("too many automatic public PHP entrypoints".into())}
        }
    }
    scripts.sort();Ok(scripts)
}
pub struct Config {
    pub listen:SocketAddr,
    pub threads:usize,
    pub inflight:usize,
    pub root:PathBuf,
    pub observer_root:PathBuf,
    pub public:PathBuf,
    pub entrypoints:Vec<(String,PathBuf)>,
    pub application_roots:std::collections::BTreeMap<String,PathBuf>,
    pub ini:Option<PathBuf>,
    pub forward_authorization:bool,
    pub locked_ini:Vec<String>,
    pub required_extensions:Vec<String>,
    pub extensions:Vec<String>,
    pub persistent_bootstrap:Option<PathBuf>,
    pub persistent:bool,
    pub persistent_auto:bool,
    pub isekai:Option<IsekaiConfig>,
    pub restore_verify_interval:u64,
    pub restore_verify_step:u64,
    pub persistent_watch_exclude:Vec<PathBuf>,
    pub tls:Option<(PathBuf,PathBuf)>,
    pub reject_expired:bool,
    pub static_policy:crate::static_http::Policy,
    pub hosts:Vec<String>,
    pub access:Option<crate::access::Policy>,
    pub connections:Option<std::sync::Arc<crate::connection_limit::Limit>>,
    pub requests:Option<std::sync::Arc<crate::connection_limit::Limit>>,
    pub basic_auth:Option<crate::basic_auth::Policy>,
    pub response:Option<std::sync::Arc<crate::response_policy::Policy>>,
    pub hotlink:Option<crate::hotlink::Policy>,
    pub bandwidth:Option<u64>,
    pub http2_max_streams:Option<u32>,
    pub http3:Option<crate::quic_transport::Limits>,
    pub logging:Option<crate::telemetry::Settings>,
    pub proxy:Option<crate::reverse_proxy::Policy>,
    pub private_delivery:Option<std::sync::Arc<crate::private_delivery::Policy>>,
}
fn verify_inflight(threads:usize,inflight:usize,worlds:Option<usize>,internal_ipc:bool)->Result<()> {
    if let Some(width)=worlds {
        let slots=threads.checked_mul(width).ok_or("Isekai world count overflow")?;
        // Only the private, inherited application IPC child may have
        // bounded queue headroom beyond the actual world count. Public
        // standalone and managed configuration keep their exact contract.
        if inflight!=slots&&(!internal_ipc||inflight<slots){
            return Err("server.max_inflight must equal php_threads * php.isekai.count".into());
        }
    }
    if inflight<threads||inflight>4096{return Err("in-flight PHP requests must be >= PHP threads and <=4096".into());}
    Ok(())
}
#[cfg(test)]
mod admission_headroom{
    use super::verify_inflight;
    #[test]fn internal_queue_and_public_contract(){
        assert!(verify_inflight(2,64,Some(32),false).is_ok());
        assert!(verify_inflight(2,128,Some(32),false).is_err());
        assert!(verify_inflight(2,128,Some(32),true).is_ok());
        assert!(verify_inflight(2,63,Some(32),true).is_err());
        assert!(verify_inflight(2,4097,Some(32),true).is_err());
    }
}
fn finish(base:&Path, raw:FileConfig, public_tls:bool,public_http:bool,pending_tls:bool,internal_ipc:bool)->Result<Config> {
    if internal_ipc&&(public_tls||public_http||pending_tls){return Err("internal IPC queue requires private transport".into());}
    let hosts=raw.server.hosts.iter().map(|name|name.to_ascii_lowercase()).collect::<Vec<_>>();
    if hosts.len()>128 || hosts.iter().any(|name|name.is_empty() || name.len()>253 || !name.split('.').all(|part|!part.is_empty() && part.len()<=63 && !part.starts_with('-') && !part.ends_with('-') && part.bytes().all(|b|b.is_ascii_alphanumeric() || b==b'-'))){return Err("server.hosts must contain valid DNS names or IPv4 literals".into())}
    let http2_max_streams=raw.server.http2_max_streams;
    let http3=raw.server.http3;
    if let Some(limits)=&http3{
        limits.validate()?;
        if raw.server.tls.is_none()||public_http||pending_tls||hosts.is_empty()||hosts.iter().any(|h|h.parse::<std::net::IpAddr>().is_ok()){
            return Err("HTTP/3 requires active TLS and explicit DNS hosts".into())
        }
    }
    if http2_max_streams.is_some_and(|n|!(1..=1024).contains(&n)){return Err("server.http2_max_streams must be 1..1024".into())}
    let threads=raw.server.php_threads;
    let listen=raw.server.listen;
    if listen.port()==0||(!public_tls&&!public_http&&!listen.ip().is_loopback())||
        (public_tls&&(public_http||(raw.server.tls.is_some()==pending_tls)||hosts.is_empty()||(listen.port()<1024&&listen.port()!=443)))||
        (public_http&&(raw.server.tls.is_some()||hosts.is_empty()||(listen.port()<1024&&listen.port()!=80))){
        return Err("nonzero loopback listener or explicitly managed public handoff required".into());
    }
    if !(1..=128).contains(&threads) {return Err("PHP threads must be 1..128".into());}
    if raw.php.restore_verify_interval==0||raw.php.restore_verify_step>raw.php.restore_verify_interval{
        return Err("restore_verify_interval must be positive and restore_verify_step must be 0..=restore_verify_interval".into())
    }
    if let Some(settings)=raw.php.isekai{
        if !(1..=32).contains(&settings.count)||settings.prewarm_count()>settings.count{
            return Err("php.isekai.count must be 1..32; prewarm must be 0..count".into());
        }
        if !raw.php.persistent||raw.php.persistent_auto||raw.php.persistent_bootstrap.is_some()||threads>4{
            return Err("php.isekai requires native php.persistent and 1..4 PHP owner threads".into());
        }
    }
    let native_default=cfg!(feature="core-default")&&raw.php.persistent
        &&!public_tls&&!public_http&&!pending_tls&&http3.is_none();
    let inflight=raw.server.max_inflight.unwrap_or_else(||raw.php.isekai.map_or_else(
        ||if native_default {threads*32}else{128.max(threads*4)},|v|threads*v.count));
    verify_inflight(threads,inflight,raw.php.isekai.map(|v|v.count),internal_ipc)?;
    let root=std::fs::canonicalize(base.join(raw.application.root))?;
    if !root.is_dir() {return Err("application root must be a directory".into());}
    let observer_root=match raw.application.observer_root {
        Some(path)=>std::fs::canonicalize(base.join(path))?,
        None=>root.clone(),
    };
    if !observer_root.is_dir() || !root.starts_with(&observer_root) || observer_root.parent().is_none() {
        return Err("application.observer_root must be a tenant directory containing the application root".into());
    }
    let public=std::fs::canonicalize(root.join(raw.application.public))?;
    // Separate private application root and public document root.
    if public==root || !public.starts_with(&root) || !public.is_dir() {
        return Err("public must be a strict subdirectory of application root".into());
    }
    let automatic=raw.php.entrypoints.is_none();
    let entrypoints=match raw.php.entrypoints{Some(paths)=>paths,None=>discover_public_php(&public)?};
    let limit=if automatic{4096}else{128};
    if entrypoints.len()>limit{return Err("too many PHP entrypoints".into())}
    let public_fd=std::fs::File::open(&public)?;
    let mut scripts=Vec::new();
    for name in entrypoints{
        if !name.ends_with(".php") || crate::routing::normalize(&name).as_deref()!=Some(name.as_str()) ||
            name.contains('%') || scripts.iter().any(|(n,_)|n==&name){
            return Err("invalid or duplicate PHP entrypoint".into())
        }
        // Validate using the same confined, no-symlink opener as static files.
        crate::routing::open_regular(&public_fd,&name)?;
        let script=public.join(name.trim_start_matches('/'));
        if script.to_str().is_none(){return Err("non-UTF8 script path".into())}
        scripts.push((name,script));
    }
    // Optional private application roots for explicitly approved nested front
    // controllers. No inherited Madosho and no user-controlled path discovery.
    let mut application_roots=std::collections::BTreeMap::new();
    let mut distinct_roots=std::collections::HashSet::new();
    let root_fd=std::fs::File::open(&root)?;
    for (mount,relative) in raw.php.application_roots{
        if mount=="/"||mount.ends_with('/')||mount.contains('%')||
            crate::routing::normalize(&mount).as_deref()!=Some(mount.as_str())||
            !scripts.iter().any(|(name,_)|name==&format!("{mount}/index.php")){
            return Err("application_roots requires an approved nested index.php mount".into())
        }
        if relative.as_os_str().is_empty()||
            !relative.components().all(|part|matches!(part,std::path::Component::Normal(_))){
            return Err("application_roots must be relative private directories".into())
        }
        let relative_text=relative.to_str().ok_or("non-UTF8 application root")?;
        crate::routing::open_directory(&root_fd,&format!("/{relative_text}"))?;
        let app_root=root.join(&relative);
        if app_root.starts_with(&public)||public.starts_with(&app_root)||!distinct_roots.insert(app_root.clone()){
            return Err("application roots must be distinct and outside the public directory".into())
        }
        application_roots.insert(mount,app_root);
    }
    let mut names=std::collections::HashSet::new();
    if raw.php.locked_ini.len()>128||raw.php.locked_ini.iter().any(|name|name.is_empty()||name.len()>128||!name.bytes().all(|b|b.is_ascii_alphanumeric()||matches!(b,b'_'|b'.'))||!names.insert(name)){
        return Err("invalid or duplicate locked_ini directive".into())
    }
    if scripts.is_empty()&&!raw.php.locked_ini.is_empty(){return Err("locked_ini requires PHP entrypoints".into())}
    let mut modules=std::collections::HashSet::new();
    if raw.php.required_extensions.len()>128||raw.php.required_extensions.iter().any(|name|name.is_empty()||name.len()>128||!name.bytes().all(|b|b.is_ascii_lowercase()||b.is_ascii_digit()||matches!(b,b'_'))||!modules.insert(name)){
        return Err("invalid or duplicate required PHP extension".into())
    }
    if scripts.is_empty()&&!raw.php.required_extensions.is_empty(){return Err("required_extensions requires PHP entrypoints".into())}
    let mut selected=std::collections::HashSet::new();
    if raw.php.extensions.len()>128||raw.php.extensions.iter().any(|name|name.is_empty()||name.len()>128||!name.bytes().all(|b|b.is_ascii_lowercase()||b.is_ascii_digit()||b==b'_')||!selected.insert(name)){return Err("invalid or duplicate managed extension selection".into())}
    if scripts.is_empty()&&!raw.php.extensions.is_empty(){return Err("managed extensions require PHP entrypoints".into())}
    let ini=if scripts.is_empty(){None}else{
        let ini=std::fs::canonicalize(base.join(raw.php.ini))?;
        if !ini.is_file() || ini.starts_with(&root){return Err("PHP ini must be a file outside application root".into())}
        Some(ini)
    };
    let reject_expired=raw.server.tls.as_ref().is_some_and(|tls|tls.reject_expired);
    let tls=if let Some(tls)=raw.server.tls{
        let certificate=std::fs::canonicalize(base.join(tls.certificate))?;
        let key=std::fs::canonicalize(base.join(tls.private_key))?;
        if !certificate.is_file() || !key.is_file() || certificate.starts_with(&root) || key.starts_with(&root){
            return Err("TLS certificate and key must be regular files outside the application root".into())
        }
        Some((certificate,key))
    }else{None};
    if raw.php.persistent_auto&&(raw.php.persistent||raw.php.persistent_bootstrap.is_some()||scripts.is_empty()){
        return Err("experimental automatic registration requires PHP entrypoints and no explicit persistent mode".into())
    }
    crate::persistent_watch::validate_excludes(&raw.php.persistent_watch_exclude)?;
    raw.static_policy.validate()?;
    let mut access_config=raw.access;
    let connections=access_config.connections.take().map(|c|c.compile()).transpose()?;
    let requests=access_config.requests.take().map(|c|c.compile()).transpose()?;
    let basic_auth=access_config.basic_auth.take().map(|c|c.compile()).transpose()?;
    if basic_auth.is_some()&&tls.is_none()&&!pending_tls{return Err("Basic auth requires TLS configuration".into())}
    let hotlink=access_config.hotlink.take().map(|c|c.compile()).transpose()?;
    let bandwidth=access_config.bandwidth.take().map(|c|c.compile()).transpose()?;
    let access=access_config.compile()?;
    let response=raw.response.compile(base,&root)?.map(std::sync::Arc::new);
    let logging=raw.logging.map(|c|c.compile(base,&root)).transpose()?;
    let proxy=raw.proxy.map(|c|c.compile(base,&root,listen)).transpose()?;
    let private_delivery=raw.private_delivery.map(|c|c.compile(&root,&public)).transpose()?;
    if bandwidth.is_some()&&proxy.as_ref().is_some_and(|p|p.has_websocket()){return Err("WebSocket routes cannot use HTTP response bandwidth policy".into())}
    Ok(Config{listen,threads,inflight,root,observer_root,public,entrypoints:scripts,application_roots,ini,locked_ini:raw.php.locked_ini,required_extensions:raw.php.required_extensions,extensions:raw.php.extensions,forward_authorization:raw.php.forward_authorization,persistent_bootstrap:raw.php.persistent_bootstrap,persistent:raw.php.persistent,persistent_auto:raw.php.persistent_auto,isekai:raw.php.isekai,restore_verify_interval:raw.php.restore_verify_interval,restore_verify_step:raw.php.restore_verify_step,persistent_watch_exclude:raw.php.persistent_watch_exclude,tls,reject_expired,static_policy:raw.static_policy,hosts,access,connections,requests,basic_auth,response,hotlink,bandwidth,http2_max_streams,http3,logging,proxy,private_delivery})
}
pub fn load(args:&[String])->Result<Config> {load_mode(args,false,false,false)}
pub fn load_mode(args:&[String],public_tls:bool,public_http:bool,pending_tls:bool)->Result<Config> {load_mode_internal(args,public_tls,public_http,pending_tls,false)}
pub(crate) fn load_mode_internal(args:&[String],public_tls:bool,public_http:bool,pending_tls:bool,internal_ipc:bool)->Result<Config> {
    if args.first().map(String::as_str)==Some("--config") {
        if args.len()!=2 {return Err("usage: tensekai-runtime --config PATH".into());}
        let path=std::fs::canonicalize(&args[1])?;
        let raw:FileConfig=toml::from_str(&std::fs::read_to_string(&path)?)
            .map_err(|_| "invalid Tensekai TOML (unknown/missing fields or invalid values)")?;
        return finish(path.parent().ok_or("configuration directory missing")?,raw,public_tls,public_http,pending_tls,internal_ipc);
    }
    if public_tls||public_http{return Err("public handoff requires explicit worker configuration".into())}
    if args.len()>4 || args.iter().any(|x|x.starts_with("--")) {return Err("invalid arguments; use --help".into());}
    let base=std::env::current_dir()?;
    let port:u16=args.get(1).map(|v|v.parse()).transpose()?.unwrap_or(8080);
    finish(&base,FileConfig {
        server:Server {
            listen:SocketAddr::from(([127,0,0,1],port)),
            php_threads:args.get(2).map(|v|v.parse()).transpose()?.unwrap_or_else(default_threads),
            max_inflight:args.get(3).map(|v|v.parse()).transpose()?,
            tls:None,
            hosts:Vec::new(),
            http2_max_streams:None,
            http3:None,
        },
        application:Application {root:args.first().map(PathBuf::from).unwrap_or_else(||"applications/demo".into()),public:default_public(),observer_root:None},
        static_policy:crate::static_http::Policy::default(),
        php:Php::default(),
        access:crate::access::Config::default(),
        response:crate::response_policy::Config::default(),
        logging:None,
        proxy:None,
        private_delivery:None,
    },false,false,false,false)
}
