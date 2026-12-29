//! Trusted loopback-only prototype supervisor. Optional distinct Linux UID/GID, no public bind or hot reload yet.
use crate::{handoff,cgroup,observer,madosho_rules_state,download_broker::SiteBroker,quic_relay::{Relay,GenerationHandle}};
use serde::{Deserialize,Serialize};
use std::{collections::HashMap,io,net::SocketAddr,os::{fd::AsRawFd,unix::{fs::MetadataExt,net::{UnixDatagram,UnixStream},process::CommandExt}},path::{Path,PathBuf},process::{Child,Command},sync::{Arc,RwLock,atomic::{AtomicBool,Ordering}},time::{Duration,Instant}};
type Result<T>=std::result::Result<T,Box<dyn std::error::Error>>;
type Catalog=HashMap<String,Runtime>;
#[derive(Deserialize,Serialize,Clone,PartialEq,Eq)]
#[serde(deny_unknown_fields)]
struct Extension{path:PathBuf,version:String,sha256:String,#[serde(default)] requires:Vec<String>}
fn safe_module_name(s:&str)->bool{!s.is_empty()&&s.len()<=128&&s.bytes().all(|b|b.is_ascii_lowercase()||b.is_ascii_digit()||b==b'_')}
fn safe_module_version(s:&str)->bool{!s.is_empty()&&s.len()<=64&&s.bytes().all(|b|b.is_ascii_alphanumeric()||matches!(b,b'.'|b'-'|b'_'|b'+'))}
// Resolve a deterministic transitive closure in dependency-first order.
fn extension_order(runtime:&Runtime,roots:&[String])->Result<Vec<String>>{
    fn visit(runtime:&Runtime,name:&str,visiting:&mut std::collections::HashSet<String>,done:&mut std::collections::HashSet<String>,ordered:&mut Vec<String>)->Result<()>{
        if done.contains(name){return Ok(())}
        if !visiting.insert(name.to_owned()){return Err("extension dependency cycle".into())}
        let module=runtime.extensions.get(name).ok_or("extension not approved for selected PHP runtime")?;
        for dep in &module.requires{visit(runtime,dep,visiting,done,ordered)?;}
        visiting.remove(name);done.insert(name.to_owned());ordered.push(name.to_owned());Ok(())
    }
    let mut visiting=std::collections::HashSet::new();let mut done=std::collections::HashSet::new();let mut ordered=Vec::new();
    for name in roots{visit(runtime,name,&mut visiting,&mut done,&mut ordered)?;}
    Ok(ordered)
}
fn validate_dependencies(runtime:&Runtime)->Result<()>{
    for (name,e) in &runtime.extensions{
        let mut seen=std::collections::HashSet::new();
        if e.requires.len()>128||e.requires.iter().any(|d|!safe_module_name(d)||!seen.insert(d)||d==name){return Err("invalid extension dependencies".into())}
    }
    let mut roots:Vec<_>=runtime.extensions.keys().cloned().collect();roots.sort();
    extension_order(runtime,&roots)?;Ok(())
}
fn verify_extension(e:&Extension)->Result<()>{
    use sha2::{Sha256,Digest};
    use std::io::Read;
    protected(&e.path,false)?;
    let mut file=std::fs::File::open(&e.path)?;
    if file.metadata()?.len()>128*1024*1024{return Err("extension artifact too large".into())}
    let mut hash=Sha256::new();let mut buf=[0u8;65536];let mut total=0usize;
    loop{let n=file.read(&mut buf)?;if n==0{break}total+=n;if total>128*1024*1024{return Err("extension artifact too large".into())}hash.update(&buf[..n]);}
    if format!("{:x}",hash.finalize())!=e.sha256{return Err("extension artifact checksum mismatch".into())}Ok(())
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Config{database_pools:Option<crate::db_budget::OperatorPolicy>,process_state_dir:Option<PathBuf>,#[serde(default)] http3:bool,#[serde(default)] audit_log:bool,tls_notifications:Option<crate::tls_notifications::Policy>,#[serde(default)] acme_renewal:crate::acme_policy::Policy,listen:SocketAddr,http_listen:Option<SocketAddr>,sites:Vec<Site>,#[serde(default)] tls:bool,#[serde(default)] public_tls:bool,#[serde(default)] public_http:bool,#[serde(default)] isolate_users:bool,#[serde(default)] restart_workers:bool,cgroup_parent:Option<PathBuf>,#[serde(default)] runtimes:HashMap<String,Runtime>,catalog_marker:Option<PathBuf>}
#[derive(Deserialize,Serialize,Clone,PartialEq,Eq)]
#[serde(deny_unknown_fields)]
struct Runtime{binary:PathBuf,php_version:String,#[serde(default,skip_serializing_if="Option::is_none")] cli:Option<CliPin>,#[serde(default,skip_serializing_if="Option::is_none")] isekai_owner:Option<IsekaiOwnerPin>,#[serde(default,skip_serializing_if="Option::is_none")] package:Option<RuntimePackagePin>,#[serde(default)] extensions:HashMap<String,Extension>}
#[derive(Deserialize,Serialize,Clone,PartialEq,Eq)]
#[serde(deny_unknown_fields)]
struct RuntimePackagePin{manifest:PathBuf,sha256:String}
#[derive(Deserialize,Serialize,Clone,PartialEq,Eq)]
#[serde(deny_unknown_fields)]
struct CliPin{binary:PathBuf,sha256:String}
#[derive(Deserialize,Serialize,Clone,PartialEq,Eq)]
#[serde(deny_unknown_fields)]
struct IsekaiOwnerPin{binary:PathBuf,sha256:String,protocol:IsekaiOwnerProtocol}
#[derive(Deserialize,Serialize,Clone,Copy,PartialEq,Eq)]
enum IsekaiOwnerProtocol{
    #[serde(rename="wordpress-frontend-v1")]
    WordPressFrontendV1,
}
impl IsekaiOwnerPin{
    fn verify(&self)->Result<()>{self.open_verified().map(drop)}
    // A future launcher can retain (and exec) the exact descriptor whose
    // digest was measured instead of opening the executable path again.
    fn open_verified(&self)->Result<std::fs::File>{
        if !digest_valid(&self.sha256){return Err("invalid ISEKAI owner digest".into())}
        open_verified_runtime_binary(&self.binary,&self.sha256)
    }
    fn scope_identity(&self)->String{
        let protocol=match self.protocol{IsekaiOwnerProtocol::WordPressFrontendV1=>"wordpress-frontend-v1"};
        format!("pinned-isekai-owner={protocol}:{}\n",self.sha256)
    }
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct RuntimePackageManifest{schema:u32,php_version:String,architecture:String,binary_sha256:String,defaults_sha256:String,#[serde(default)] cli_sha256:Option<String>,#[serde(default)] opcache_sha256:Option<String>}
impl RuntimePackageManifest{
    fn cli_pin(&self,manifest:&Path)->Option<CliPin>{self.cli_sha256.as_ref().map(|sha256|CliPin{binary:manifest.with_file_name("php-cli"),sha256:sha256.clone()})}
    fn opcache_path(&self,manifest:&Path)->Option<PathBuf>{self.opcache_sha256.as_ref().map(|_|manifest.with_file_name("opcache.so"))}
}
fn digest_valid(s:&str)->bool{s.len()==64&&s.bytes().all(|b|b.is_ascii_digit()||matches!(b,b'a'..=b'f'))}
fn verify_runtime_binary(path:&Path,digest:&str)->Result<()>{open_verified_runtime_binary(path,digest).map(drop)}
fn open_verified_runtime_binary(path:&Path,digest:&str)->Result<std::fs::File>{
    use sha2::{Digest,Sha256};
    use std::io::{Read,Seek,SeekFrom};
    use std::os::unix::fs::OpenOptionsExt;
    protected(path,false)?;
    let mut file=std::fs::OpenOptions::new().read(true).custom_flags(libc::O_NOFOLLOW|libc::O_NONBLOCK).open(path)?;
    let m=file.metadata()?;
    if !m.is_file()||m.uid()!=0||m.mode()&0o6222!=0||m.mode()&0o111==0||m.len()>512*1024*1024{
        return Err("invalid immutable runtime executable".into())
    }
    let mut header=[0u8;64];file.read_exact(&mut header)?;
    let machine=if cfg!(target_arch="x86_64"){62}else if cfg!(target_arch="aarch64"){183}else{return Err("unsupported runtime package architecture".into())};
    if &header[..4]!=b"\x7fELF"||header[4]!=2||header[5]!=1||header[6]!=1||
        !matches!(u16::from_le_bytes([header[16],header[17]]),2|3)||u16::from_le_bytes([header[18],header[19]])!=machine{
        return Err("runtime package requires native ELF executable".into())
    }
    let mut hash=Sha256::new();hash.update(header);let mut total=64usize;let mut buf=[0u8;65536];
    loop{let n=file.read(&mut buf)?;if n==0{break}total+=n;if total>512*1024*1024{return Err("runtime package binary too large".into())}hash.update(&buf[..n]);}
    if format!("{:x}",hash.finalize())!=digest{return Err("runtime package binary checksum mismatch".into())}
    file.seek(SeekFrom::Start(0))?;
    Ok(file)
}
fn read_runtime_package(pin:&RuntimePackagePin)->Result<(RuntimePackageManifest,PathBuf,PathBuf)>{
    if !pin.manifest.is_absolute()||pin.manifest.file_name().and_then(|x|x.to_str())!=Some("manifest.toml")||
        std::fs::canonicalize(&pin.manifest)?!=pin.manifest||!digest_valid(&pin.sha256){
        return Err("invalid canonical runtime package manifest or digest".into())
    }
    protected(&pin.manifest,false)?;
    let text=read_toml(&pin.manifest)?;
    if text.len()>65536||stage_digest(&text)!=pin.sha256{return Err("runtime package manifest checksum mismatch".into())}
    let package:RuntimePackageManifest=toml::from_str(&text)?;
    let parts:Vec<_>=package.php_version.split('.').collect();
    if !matches!((package.schema,package.cli_sha256.as_deref(),package.opcache_sha256.as_deref()),(1,None,None)|(2,Some(_),None)|(3,Some(_),Some(_)))||package.architecture!=std::env::consts::ARCH||parts.len()!=3||
        parts.iter().any(|p|p.is_empty()||p.len()>3||!p.bytes().all(|b|b.is_ascii_digit()))||
        !digest_valid(&package.binary_sha256)||!digest_valid(&package.defaults_sha256){
        return Err("unsupported runtime package schema, version, architecture or digest".into())
    }
    let binary=pin.manifest.with_file_name("runtime");
    let defaults=pin.manifest.with_file_name("defaults.ini");
    verify_runtime_binary(&binary,&package.binary_sha256)?;
    if let Some(cli)=package.cli_pin(&pin.manifest){
        if !digest_valid(&cli.sha256)||cli.sha256==package.binary_sha256{return Err("invalid runtime CLI companion digest".into())}
        verify_runtime_binary(&cli.binary,&cli.sha256)?;
    }
    if let Some(digest)=package.opcache_sha256.as_deref(){
        use std::io::Read;
        if !matches!((parts[0],parts[1]),("8","1"|"2"|"3"|"4"))||
            !digest_valid(digest)||digest==package.binary_sha256||package.cli_sha256.as_deref()==Some(digest){
            return Err("invalid legacy OPcache companion digest or PHP minor".into())
        }
        let module=pin.manifest.with_file_name("opcache.so");
        let mut file=open_verified_runtime_binary(&module,digest)?;
        let mut header=[0u8;20];file.read_exact(&mut header)?;
        if u16::from_le_bytes([header[16],header[17]])!=3{return Err("OPcache companion requires native ELF shared module".into())}
    }
    if protected_digest(&defaults,false)?!=package.defaults_sha256{return Err("runtime package defaults checksum mismatch".into())}
    let values=crate::ini_portable::parse(&read_toml(&defaults)?)?;
    if values.is_empty()||values.keys().any(|k|matches!(k.as_str(),"extension"|"zend_extension"|"extension_dir"))||
        values.iter().any(|(k,v)|crate::ini_portable::portable(k)&&!crate::ini_portable::valid(k,v)){
        return Err("invalid runtime package defaults".into())
    }
    Ok((package,binary,defaults))
}
fn pinned_package(runtime:&Runtime)->Result<Option<(RuntimePackageManifest,PathBuf)>>{
    let Some(pin)=runtime.package.as_ref()else{return Ok(None)};
    let (package,binary,defaults)=read_runtime_package(pin)?;
    if package.php_version!=runtime.php_version||binary!=runtime.binary||
        (package.schema>=2&&package.cli_pin(&pin.manifest)!=runtime.cli){
        return Err("catalog runtime does not match pinned package".into())
    }
    Ok(Some((package,defaults)))
}
fn pinned_defaults(runtime:&Runtime)->Result<Option<PathBuf>>{
    Ok(pinned_package(runtime)?.map(|(_,path)|path))
}
fn require_pinned_opcache_ini(package:&RuntimePackageManifest,pin:&RuntimePackagePin,config:&Path,php:Option<&toml::Value>)->Result<()>{
    let Some(module)=package.opcache_path(&pin.manifest)else{return Ok(())};
    let ini=config.parent().ok_or("missing worker config directory")?.join(php.and_then(|p|p.get("ini")).and_then(|v|v.as_str()).unwrap_or("php.ini"));
    // A missing PHP INI remains allowed for static-only sites; the
    // worker independently refuses PHP dispatch without it.
    match std::fs::symlink_metadata(&ini){
        Err(e) if e.kind()==io::ErrorKind::NotFound=>return Ok(()),
        Err(e)=>return Err(e.into()),Ok(_)=>{}
    }
    protected(&ini,false)?;
    let values=crate::ini_portable::parse(&read_toml(&ini)?)?;
    let expected=module.to_str().ok_or("invalid package OPcache path")?;
    if values.get("zend_extension").map(String::as_str)!=Some(expected)||values.contains_key("extension_dir"){
        return Err("legacy runtime requires its exact protected OPcache companion in the administrator INI".into())
    }
    Ok(())
}
// Read-only committed runtime inventory; not a list of remote releases.
pub fn list_runtimes(args:&[String])->Result<()>{
    if args.len()!=1{return Err("usage: tensekai versions MASTER_TOML".into())}
    let path=std::fs::canonicalize(&args[0])?;
    let cfg:Config=toml::from_str(&read_toml(&path)?)?;
    if cfg.isolate_users{
        if unsafe{libc::geteuid()}!=0{return Err("isolated catalog listing requires administrator".into())}
        protected(&path,true)?;
    }
    let base=path.parent().ok_or("missing master directory")?;
    let base_catalog=validate_catalog(cfg.runtimes,base,cfg.isolate_users)?;
    let snapshot=committed_catalog_snapshot(base,cfg.catalog_marker.as_deref())?;
    let catalog=if let Some((_,r))=snapshot{load_catalog_revision(&r,&base_catalog)?}else{base_catalog};
    let mut ids:Vec<_>=catalog.keys().collect();ids.sort();
    for id in ids{
        let runtime=&catalog[id];
        println!("{}\t{}\t{}",id,runtime.php_version,if runtime.package.is_some(){"pinned"}else{"legacy"});
    }
    Ok(())
}

// Install a previously acquired, checksum-pinned native runtime package.
pub fn install_runtime_package(args:&[String])->Result<()>{
    use std::{fs::{self,File,OpenOptions,DirBuilder},io::{Read,Write},os::unix::fs::{OpenOptionsExt,DirBuilderExt}};
    if unsafe{libc::geteuid()}!=0||args.len()!=5{
        return Err("usage (root): tensekai install MASTER_TOML RUNTIME_ID MANIFEST_TOML STORE_DIR MANIFEST_SHA256".into())
    }
    let id=&args[1];
    if id.is_empty()||id.len()>64||!id.bytes().all(|b|b.is_ascii_alphanumeric()||matches!(b,b'-'|b'_'|b'.')){
        return Err("invalid runtime id".into())
    }
    let master=Path::new(&args[0]);
    if !master.is_absolute()||fs::canonicalize(master)?!=master{return Err("master config must be canonical absolute path".into())}
    protected(master,true)?;
    let master_text=read_toml(master)?;
    let cfg:Config=toml::from_str(&master_text)?;
    if !cfg.isolate_users{return Err("runtime install requires isolated administrator mode".into())}
    let base=master.parent().ok_or("missing master directory")?;
    let marker=base.join(cfg.catalog_marker.as_ref().ok_or("live catalog marker required")?);
    let dir=marker.parent().ok_or("missing catalog directory")?;
    if fs::canonicalize(dir)?!=dir{return Err("catalog directory must be canonical".into())}
    observer::check_dir(dir)?;
    let name=local_name(&marker)?;
    if name.is_empty()||name.len()>128||name.starts_with('.')||!name.bytes().all(|b|b.is_ascii_alphanumeric()||matches!(b,b'-'|b'_'|b'.')){
        return Err("invalid catalog marker name".into())
    }
    let lock=OpenOptions::new().read(true).write(true).create(true).mode(0o600)
        .custom_flags(libc::O_NOFOLLOW|libc::O_NONBLOCK).open(dir.join(format!(".{name}.publish-lock")))?;
    let m=lock.metadata()?;
    if !m.is_file()||m.uid()!=0||m.mode()&0o077!=0||m.nlink()!=1{return Err("invalid catalog publication lock".into())}
    if unsafe{libc::flock(lock.as_raw_fd(),libc::LOCK_EX|libc::LOCK_NB)}!=0{return Err("catalog publication busy".into())}
    let state=dir.join(format!(".{name}.last-good"));
    let accepted=observer::revision(&state)?;
    if observer::revision(&marker)?!=accepted{return Err("catalog publication pending or rejected; restore accepted marker first".into())}
    let accepted_hash=protected_digest(&accepted,true)?;
    let base_catalog=validate_catalog(cfg.runtimes,base,true)?;
    let mut catalog=load_catalog_revision(&accepted,&base_catalog)?;
    if catalog.contains_key(id){return Err("runtime already registered; use new runtime identity".into())}
    if catalog.len()>=64{return Err("too many registered PHP runtimes".into())}

    let source=RuntimePackagePin{manifest:PathBuf::from(&args[2]),sha256:args[4].clone()};
    let (package,source_binary,source_defaults)=read_runtime_package(&source)?;
    let store=Path::new(&args[3]);
    if !store.is_absolute()||fs::canonicalize(store)?!=store{return Err("runtime store must be canonical absolute path".into())}
    observer::check_dir(store)?;
    let destination=store.join(&source.sha256);
    // A directory is reserved exclusively. A crash can leave an unreferenced
    // incomplete package; never replace or recursively remove an existing one.
    match DirBuilder::new().mode(0o755).create(&destination){
        Ok(())=>{
            fs::set_permissions(&destination,std::os::unix::fs::PermissionsExt::from_mode(0o755))?;
            fn copy_new(source:&Path,dest:&Path,limit:u64,mode:u32)->Result<()>{
                protected(source,false)?;
                let input=OpenOptions::new().read(true).custom_flags(libc::O_NOFOLLOW|libc::O_NONBLOCK).open(source)?;
                let metadata=input.metadata()?;
                if !metadata.is_file()||metadata.uid()!=0||metadata.mode()&0o022!=0||metadata.len()>limit{return Err("invalid runtime package input".into())}
                let mut output=OpenOptions::new().write(true).create_new(true).mode(0o600).custom_flags(libc::O_NOFOLLOW).open(dest)?;
                if io::copy(&mut input.take(limit+1),&mut output)?>limit{return Err("runtime package input exceeds size limit".into())}
                if unsafe{libc::fchmod(output.as_raw_fd(),mode)}!=0{return Err(io::Error::last_os_error().into())}
                output.sync_all()?;Ok(())
            }
            copy_new(&source_binary,&destination.join("runtime"),512*1024*1024,0o555)?;
            if let Some(cli)=package.cli_pin(&source.manifest){copy_new(&cli.binary,&destination.join("php-cli"),512*1024*1024,0o555)?;}
            if let Some(module)=package.opcache_path(&source.manifest){copy_new(&module,&destination.join("opcache.so"),512*1024*1024,0o555)?;}
            copy_new(&source_defaults,&destination.join("defaults.ini"),1024*1024,0o444)?;
            copy_new(&source.manifest,&destination.join("manifest.toml"),65536,0o444)?;
            File::open(&destination)?.sync_all()?;
            File::open(store)?.sync_all()?;
        },
        Err(e) if e.kind()==io::ErrorKind::AlreadyExists=>{},
        Err(e)=>return Err(e.into())
    }
    observer::check_dir(&destination)?;
    let installed=RuntimePackagePin{manifest:destination.join("manifest.toml"),sha256:source.sha256};
    let (verified,binary,defaults)=read_runtime_package(&installed)?;
    if verified.php_version!=package.php_version{return Err("runtime package copy version mismatch".into())}
    let cli=verified.cli_pin(&installed.manifest);
    if let Some(pin)=&cli{verify_php_cli_version_with_opcache(&pin.binary,&verified.php_version,65534,65534,verified.opcache_path(&installed.manifest).as_deref())?;}
    let runtime=Runtime{binary,php_version:verified.php_version,package:Some(installed),cli,isekai_owner:None,extensions:HashMap::new()};
    // Native startup probe under the reserved unprivileged identity; also
    // rejects defaults for directives absent from this exact build.
    let names=crate::php_ini_migration::catalog(&discover_ini_inventory(&runtime,"")?)?;
    let values=crate::ini_portable::parse(&read_toml(&defaults)?)?;
    if values.keys().any(|k|!names.contains(k)){return Err("runtime package defaults contain unregistered directives".into())}
    catalog.insert(id.clone(),runtime);
    let serialized=toml::to_string(&CatalogRevision{runtimes:catalog})?;
    if serialized.len()>1024*1024{return Err("catalog revision too large".into())}
    let stamp=std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH)?.as_nanos();
    let revision_name=format!("catalog-runtime-{}-{stamp}.toml",std::process::id());
    let revision=dir.join(&revision_name);
    let mut file=OpenOptions::new().write(true).create_new(true).mode(0o600).custom_flags(libc::O_NOFOLLOW).open(&revision)?;
    file.write_all(serialized.as_bytes())?;file.sync_all()?;drop(file);
    load_catalog_revision(&revision,&base_catalog)?;
    File::open(dir)?.sync_all()?;
    let unchanged=||->Result<()>{
        if observer::revision(&marker)?!=accepted||observer::revision(&state)?!=accepted||
            protected_digest(&accepted,true)?!=accepted_hash||protected_digest(master,true)?!=stage_digest(&master_text){
            return Err("catalog publication changed during runtime install".into())
        }
        Ok(())
    };
    unchanged()?;
    let tmp=dir.join(format!(".catalog-runtime-publish-{}-{stamp}",std::process::id()));
    let mut file=OpenOptions::new().write(true).create_new(true).mode(0o600).custom_flags(libc::O_NOFOLLOW).open(&tmp)?;
    let result=(||->Result<()>{writeln!(file,"{revision_name}")?;file.sync_all()?;unchanged()?;fs::rename(&tmp,&marker)?;Ok(())})();
    if result.is_err(){let _=fs::remove_file(&tmp);}result?;
    if let Err(e)=File::open(dir).and_then(|f|f.sync_all()){eprintln!("TENSEKAI_RUNTIME_INSTALL_DURABILITY_WARNING: {e}");}
    println!("TENSEKAI_RUNTIME_INSTALL_REQUESTED runtime={id} revision={revision_name}");
    Ok(())
}

// Offline administrator check; no installation or catalog publication.
pub fn check_runtime_package(args:&[String])->Result<()>{
    if unsafe{libc::geteuid()}!=0||args.len()!=2{return Err("usage (root): tensekai package check MANIFEST_TOML MANIFEST_SHA256".into())}
    let pin=RuntimePackagePin{manifest:PathBuf::from(&args[0]),sha256:args[1].clone()};
    let (package,binary,defaults)=read_runtime_package(&pin)?;
    let cli=package.cli_pin(&pin.manifest);
    if let Some(companion)=&cli{verify_php_cli_version_with_opcache(&companion.binary,&package.php_version,65534,65534,package.opcache_path(&pin.manifest).as_deref())?;}
    let runtime=Runtime{binary,php_version:package.php_version,package:Some(pin),cli,isekai_owner:None,extensions:HashMap::new()};
    let names=crate::php_ini_migration::catalog(&discover_ini_inventory(&runtime,"")?)?;
    let values=crate::ini_portable::parse(&read_toml(&defaults)?)?;
    if values.keys().any(|k|!names.contains(k)){return Err("runtime package defaults contain unregistered directives".into())}
    println!("TENSEKAI_RUNTIME_PACKAGE_VERIFIED php={} cli={}",runtime.php_version,runtime.cli.is_some());
    Ok(())
}
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Site{database_limits:Option<crate::db_budget::Capacity>,#[serde(skip)] database_env:HashMap<String,String>,#[serde(skip)] restart_snapshot:bool,#[serde(default)] processes:Vec<crate::process_fleet::Spec>,#[serde(skip)] quic_relay:Option<Arc<Relay>>,#[serde(skip)] quic_site:u32,hosts:Vec<String>,transport:Option<String>,#[serde(default)] initial_tls:bool,#[serde(default)] redirect_https:bool,acme_webroot:Option<PathBuf>,acme_email:Option<String>,acme_fallback:Option<crate::tls_failover::Policy>,#[serde(default)] acme_renewal:crate::acme_policy::Policy,#[serde(skip)] active_listener:Option<SocketAddr>,#[serde(skip)] secondary_http:Option<SocketAddr>,#[serde(default)] runtime:PathBuf,runtime_id:Option<String>,#[serde(skip)] expected_php:Option<String>,#[serde(skip)] public_tls:bool,#[serde(skip)] public_http:bool,config:PathBuf,#[serde(default)] env:HashMap<String,String>,uid:Option<u32>,gid:Option<u32>,limits:Option<cgroup::Limits>,deploy:Option<observer::DeployConfig>,#[serde(default)] persist_madosho_rules:bool,#[serde(default)] shared_downloads:bool,#[serde(default)] validate_portable_ini:bool}
fn site_endpoint(site:&Site,listen:SocketAddr,tls:bool,http_listen:Option<SocketAddr>)->Result<(SocketAddr,bool)>{
    if site.initial_tls&&(!tls||http_listen.is_none()||site.transport.as_deref()!=Some("both")||site.acme_webroot.is_none()||site.redirect_https){return Err("initial_tls requires dual application transport with protected ACME webroot".into())}
    match (http_listen,site.transport.as_deref()){
        (None,None)=>Ok((listen,tls)),
        (Some(_),Some("https"|"both"))=>Ok((listen,true)),
        (Some(http),Some("http"))=>Ok((http,false)),
        _=>Err("explicit http, https or both site transport required only in dual-listener mode".into())
    }
}
// Each satellite launch owns its own single-use mailbox. It follows the
// active child, not the deployment sequence (which also counts failed
// attempts). It is control-plane only and cannot publish an HTTP route.
struct PendingOwnerInput {
    _receiver: std::sync::mpsc::Receiver<std::fs::File>,
    // The launch owns the exact verified file, not a path to reopen. Drops
    // with the per-launch mailbox on failure, replacement or retirement.
    _owner_binary: Option<std::fs::File>,
}
impl PendingOwnerInput {
    fn channel() -> (std::sync::mpsc::SyncSender<std::fs::File>, Self) {
        let (sender, receiver) = std::sync::mpsc::sync_channel(1);
        (sender, Self { _receiver: receiver, _owner_binary: None })
    }
}
// Shared control-plane path; a successful send only buffers sealed input.
fn buffer_owner_offer(
    channel:UnixDatagram,scope:[u8;32],source:[u8;32],profile:crate::admission_scope::OwnerProfile,
    send:std::sync::mpsc::SyncSender<std::fs::File>,
)->io::Result<()>{
    let offer=crate::managed_plan_wire::Offer::receive(channel,scope,source)?;
    if !profile.accepts_offer(&offer.plan){return Err(io::Error::other("owner offer does not match approved profile"))}
    send.try_send(offer.seal_for_owner()?)
        .map_err(|_|io::Error::other("owner mailbox not available"))
}
struct Managed {
    site:Site, slot:handoff::RouteSlot, child:Option<Child>,generation:Option<cgroup::Group>,retired:Option<Retired>,group:Option<cgroup::Group>,watch:Option<observer::Observer>,source:Option<crate::source_deploy::Source>,sequence:u64,
    owner_input:Option<PendingOwnerInput>,quic:Option<GenerationHandle>,started:Instant, retry_at:Instant, attempts:u32, downloads:Option<Arc<SiteBroker>>, download_cleanup:Instant,
}
struct Retired{child:Child,group:Option<cgroup::Group>,deadline:Instant,_quic:Option<GenerationHandle>}
impl Drop for Retired{fn drop(&mut self){terminate(&mut self.child);self.group.take();}}
fn terminate(child:&mut Child){
    if matches!(child.try_wait(),Ok(None)){
        unsafe{libc::kill(child.id() as i32,libc::SIGTERM);}
        let deadline=Instant::now()+Duration::from_secs(10);
        while matches!(child.try_wait(),Ok(None))&&Instant::now()<deadline{
            std::thread::sleep(Duration::from_millis(25));
        }
        if !matches!(child.try_wait(),Ok(Some(_))){let _=child.kill();let _=child.wait();}
    }
}
impl Drop for Managed {
    fn drop(&mut self){
        if let Ok(mut slot)=self.slot.write(){*slot=None;}
        self.owner_input.take();
        if let Some(mut child)=self.child.take(){terminate(&mut child);}
        self.retired.take();self.generation.take();
    }
}
fn read_toml(path:&Path)->Result<String>{
    let m=std::fs::metadata(path)?;
    if !m.is_file()||m.len()>1024*1024{return Err("invalid configuration file".into())}
    Ok(std::fs::read_to_string(path)?)
}
// Privileged mode trusts only administrator-owned immutable paths. Canonical
// target and each ancestor must be protected against tenant replacement.
fn protected(path:&Path,private:bool)->Result<()>{
    for (i,p) in path.ancestors().enumerate(){
        let m=std::fs::symlink_metadata(p)?;
        if m.uid()!=0||m.mode()&0o022!=0||m.file_type().is_symlink()||
            (i==0&&(!m.is_file()||m.mode()&0o6000!=0||private&&m.mode()&0o077!=0))||
            (i>0&&!m.is_dir()){
            return Err("isolated mode requires protected root-owned paths and private master config".into())
        }
    }
    Ok(())
}
#[derive(Deserialize,Serialize)]
#[serde(deny_unknown_fields)]
struct CatalogRevision{runtimes:Catalog}
fn validate_catalog(entries:Catalog,base:&Path,isolated:bool)->Result<Catalog>{
    let mut runtimes=HashMap::new();
    if entries.len()>64{return Err("too many registered PHP runtimes".into())}
    for (id,mut entry) in entries{
        if id.is_empty()||id.len()>64||!id.bytes().all(|b|b.is_ascii_alphanumeric()||matches!(b,b'-'|b'_'|b'.')){return Err("invalid runtime id".into())}
        let parts:Vec<_>=entry.php_version.split('.').collect();
        if parts.len()!=3||parts.iter().any(|p|p.is_empty()||p.len()>3||!p.bytes().all(|b|b.is_ascii_digit())){return Err("runtime requires exact numeric PHP version".into())}
        let binary=std::fs::canonicalize(base.join(&entry.binary))?;
        if !binary.is_file()||std::fs::metadata(&binary)?.mode()&0o111==0{return Err("invalid registered runtime executable".into())}
        if isolated{protected(&binary,false)?;}
        entry.binary=binary;
        if let Some(cli)=entry.cli.as_mut(){
            if !isolated||!digest_valid(&cli.sha256){return Err("PHP CLI companion requires isolated catalog and SHA256".into())}
            let path=base.join(&cli.binary);protected(&path,false)?;
            cli.binary=std::fs::canonicalize(path)?;verify_runtime_binary(&cli.binary,&cli.sha256)?;
            if cli.binary==entry.binary{return Err("CLI companion must be a separate PHP CLI executable".into())}
        }
        if let Some(owner)=entry.isekai_owner.as_mut(){
            if !isolated{return Err("ISEKAI owner requires an isolated administrator catalog".into())}
            owner.binary=base.join(&owner.binary);
            owner.verify()?;
            owner.binary=std::fs::canonicalize(&owner.binary)?;
            if owner.binary==entry.binary||entry.cli.as_ref().is_some_and(|cli|cli.binary==owner.binary){
                return Err("ISEKAI owner must be a separate executable".into())
            }
        }
        if entry.package.is_some(){
            if !isolated{return Err("pinned runtime packages require isolated administrator mode".into())}
            pinned_defaults(&entry)?;
        }
        if entry.extensions.len()>128{return Err("too many registered extensions".into())}
        if !entry.extensions.is_empty()&&!isolated{return Err("managed extensions require isolated root launcher".into())}
        for (name,e) in &mut entry.extensions{
            if !safe_module_name(name)||!safe_module_version(&e.version)||e.sha256.len()!=64||!e.sha256.bytes().all(|b|b.is_ascii_digit()||matches!(b,b'a'..=b'f')){return Err("invalid extension catalog metadata".into())}
            let path=base.join(&e.path);
            protected(&path,false)?;
            e.path=std::fs::canonicalize(path)?;
            let p=e.path.to_str().ok_or("invalid extension path")?;
            if p.len()>512||!p.ends_with(".so")||!p.bytes().all(|b|b.is_ascii_alphanumeric()||matches!(b,b'/'|b'_'|b'-'|b'.')){return Err("invalid extension path".into())}
            verify_extension(e)?;
        }
        runtimes.insert(id,entry);
    }
    Ok(runtimes)
}
fn load_catalog_revision(path:&Path,base:&Catalog)->Result<Catalog>{
    protected(path,true)?;
    let revision:CatalogRevision=toml::from_str(&read_toml(path)?)?;
    let additions=validate_catalog(revision.runtimes,path.parent().ok_or("missing catalog parent")?,true)?;
    let mut combined=base.clone();
    for (id,entry) in additions{
        if let Some(old)=combined.get_mut(&id){
            if old.binary!=entry.binary||old.php_version!=entry.php_version||old.package!=entry.package{return Err("catalog runtime identity cannot change".into())}
            if let Some(cli)=entry.cli{if old.cli.as_ref().is_some_and(|c|c!=&cli){return Err("catalog CLI identity cannot change".into())}old.cli=Some(cli);}
            if let Some(owner)=entry.isekai_owner{
                if old.isekai_owner.as_ref().is_some_and(|p|p!=&owner){return Err("catalog ISEKAI owner identity cannot change".into())}
                old.isekai_owner=Some(owner);
            }
            for (name,module) in entry.extensions{
                if old.extensions.get(&name).is_some_and(|existing|existing!=&module){return Err("catalog extension identity cannot change".into())}
                old.extensions.insert(name,module);
            }
            if old.extensions.len()>128{return Err("too many registered extensions".into())}
        }else{combined.insert(id,entry);}
    }
    if combined.len()>64{return Err("too many registered PHP runtimes".into())}
    for entry in combined.values(){validate_dependencies(entry)?;}
    Ok(combined)
}
// Additive-only revisions: old runtime/extension identities are retained
// so committed site revisions can always restart and roll back.
fn retains_catalog(old:&Catalog,new:&Catalog)->bool{
    old.iter().all(|(id,e)|new.get(id).is_some_and(|n|n.binary==e.binary&&n.php_version==e.php_version&&n.package==e.package&&e.cli.as_ref().is_none_or(|cli|n.cli.as_ref()==Some(cli))&&e.isekai_owner.as_ref().is_none_or(|owner|n.isekai_owner.as_ref()==Some(owner))&&e.extensions.iter().all(|(name,x)|n.extensions.get(name)==Some(x))))
}
pub fn audit_enabled(path:&Path)->bool{
    let result=(||->Result<bool>{
        let path=std::fs::canonicalize(path)?;
        if unsafe{libc::geteuid()}==0{protected(&path,true)?;}
        let cfg:Config=toml::from_str(&read_toml(&path)?)?;
        Ok(cfg.audit_log)
    })();
    result.unwrap_or(false)
}
pub fn check_systemd_config(path:&Path)->Result<()>{
    // Basic schema and managed layout check, not full live validation.
    // Actual serve() still validates all site/runtime/transport constraints.
    protected(path,true)?;
    let cfg:Config=toml::from_str(&read_toml(path)?)?;
    if !cfg.isolate_users||cfg.sites.is_empty()||cfg.sites.len()>64||cfg.listen.port()==0||
        cfg.cgroup_parent.as_ref()!=Some(&crate::cgroup::service_parent())||
        cfg.process_state_dir.as_deref()!=Some(Path::new("/var/lib/tensekai/processes")){
        return Err("systemd host requires isolated sites, dedicated cgroup and installed private process state".into())
    }
    crate::process_logs::private_dir(Path::new("/var/lib/tensekai/processes"))?;
    Ok(())
}
fn notify_systemd_ready()->io::Result<()>{
    let address=std::env::var_os("NOTIFY_SOCKET").ok_or_else(||io::Error::other("missing systemd notify socket"))?;
    send_systemd_ready(&address)
}
fn send_systemd_ready(address:&std::ffi::OsStr)->io::Result<()>{
    use std::os::{linux::net::SocketAddrExt,unix::ffi::OsStrExt};
    let bytes=address.as_bytes();
    let socket=UnixDatagram::unbound()?;
    socket.set_write_timeout(Some(Duration::from_secs(2)))?;
    let message=b"READY=1\nSTATUS=Workers and ingress bound";
    let sent=if let Some(name)=bytes.strip_prefix(b"@"){
        let addr=std::os::unix::net::SocketAddr::from_abstract_name(name)?;
        socket.send_to_addr(message,&addr)?
    }else{
        if !Path::new(address).is_absolute(){return Err(io::Error::other("invalid systemd notify socket"))}
        socket.send_to(message,Path::new(address))?
    };
    if sent!=message.len(){return Err(io::Error::other("incomplete systemd notification"))}
    Ok(())
}
pub fn serve_systemd(path:&Path)->Result<()>{
    check_systemd_config(path)?;
    crate::cgroup::prepare_service()?;
    serve_inner(path,true)
}
pub fn serve(path:&Path)->Result<()>{serve_inner(path,false)}
fn serve_inner(path:&Path,notify:bool)->Result<()>{
    let path=std::fs::canonicalize(path)?;
    let base=path.parent().ok_or("missing config directory")?;
    let root=unsafe{libc::geteuid()}==0;
    if root{protected(&path,true)?;}
    let cfg:Config=toml::from_str(&read_toml(&path)?)?;
    if root!=cfg.isolate_users{return Err("root requires isolate_users=true; isolated mode requires root launcher".into())}
    if cfg.isolate_users{protected(&path,true)?;}
    let cgroup_parent=match cfg.cgroup_parent.as_ref(){
        Some(p) if cfg.isolate_users=>Some(cgroup::parent(p)?),
        Some(_)=>return Err("cgroups require isolated root launcher".into()),
        None=>None,
    };
    if cfg.listen.port()==0||cfg.sites.is_empty()||cfg.sites.len()>64||
        (!cfg.public_tls&&!cfg.public_http&&!cfg.listen.ip().is_loopback())||
        (cfg.public_tls&&(!cfg.tls||cfg.public_http||!cfg.isolate_users||cgroup_parent.is_none()||
            (cfg.listen.port()<1024&&cfg.listen.port()!=443)))||
        (cfg.public_http&&(cfg.tls||!cfg.isolate_users||cgroup_parent.is_none()||
            (cfg.listen.port()<1024&&cfg.listen.port()!=80))){
        return Err("loopback or isolated cgroup-managed public handoff and 1..64 sites required".into())
    }
    if let Some(http)=cfg.http_listen{
        if !cfg.public_tls||!cfg.tls||cfg.public_http||http==cfg.listen||http.port()==0||
            http.port()==cfg.listen.port()||(http.port()<1024&&http.port()!=80){
            return Err("dual ingress requires primary public TLS and distinct secondary HTTP port".into())
        }
        if !cfg.sites.iter().any(|s|matches!(s.transport.as_deref(),Some("https"|"both")))||
            !cfg.sites.iter().any(|s|matches!(s.transport.as_deref(),Some("http"|"both"))||s.redirect_https||s.acme_webroot.is_some()){
            return Err("dual ingress requires TLS sites and at least one HTTP application or policy".into())
        }
    }
    if cfg.http3&&(!cfg.public_tls||!cfg.tls||!cfg.isolate_users||cgroup_parent.is_none()||cfg.listen.ip().is_unspecified()){return Err("HTTP/3 requires isolated public TLS and concrete listen IP".into())}
    if let Some(dir)=cfg.process_state_dir.as_ref(){
        if !cfg.isolate_users||cgroup_parent.is_none(){return Err("process manager requires isolated root launcher and cgroups".into())}
        crate::process_logs::private_dir(dir)?;
    }
    // Serialize ownership recovery before preparing any processes or HTTP
    // generations. This lock is kept until all supervisor threads stop.
    let _recovery_lock=cfg.process_state_dir.as_ref().map(|dir|crate::process_owner::lock_master(dir)).transpose()?;
    let mut prepared_processes=crate::process_fleet::Prepared::new();
    let mut process_sites=HashMap::new();
    let quic_relay=if cfg.http3{Some(Relay::start(cfg.listen)?)}else{None};
    let mut http_policies=HashMap::new();
    let mut challenge_dirs=std::collections::HashSet::new();
    let mut known=std::collections::HashSet::new();
    let mut sites=Vec::new();
    let mut source_roots=std::collections::HashSet::new();let mut markers=std::collections::HashSet::new();
    let mut uids=std::collections::HashSet::new();let mut gids=std::collections::HashSet::new();
    let base_catalog=validate_catalog(cfg.runtimes,base,cfg.isolate_users)?;
    for entry in base_catalog.values(){validate_dependencies(entry)?;}
    let mut runtimes=base_catalog.clone();
    let mut catalog_watch=None;
    let mut catalog_initial=None;
    if let Some(marker)=cfg.catalog_marker.as_ref(){
        if !cfg.isolate_users{return Err("live catalog requires isolated root launcher".into())}
        let marker=base.join(marker);
        let dir=std::fs::canonicalize(marker.parent().ok_or("missing catalog directory")?)?;
        let marker=dir.join(marker.file_name().ok_or("missing catalog marker name")?);
        markers.insert(marker.clone());
        let (watch,initial)=observer::Observer::new(marker)?;
        runtimes=load_catalog_revision(&initial,&base_catalog)?;
        catalog_initial=Some(initial);
        catalog_watch=Some(watch);
    }
    // Opt-in qualification of the actual isolated Kami-controlled local path.
    // No credentials in Kamisho and no per-tenant environment override.
    if let Some(policy)=cfg.database_pools.as_ref(){
        if !cfg.isolate_users||!root||!cfg.listen.ip().is_loopback()||cfg.public_http||cfg.public_tls||cfg.tls||cfg.http3{
            return Err("automatic managed database qualification requires isolated root loopback".into())
        }
        let reservations:Vec<_>=cfg.sites.iter().map(|site|crate::db_budget::Reservation{
            per_generation:site.database_limits.unwrap_or_default(),
            overlapping_generations:site.deploy.is_some(),
        }).collect();
        policy.plan(&reservations)?;
        if let Some(mysql)=policy.mysql.as_ref(){
            if !mysql.rsa_public_key.is_absolute(){return Err("database RSA public key requires an absolute protected path".into())}
            protected(&mysql.rsa_public_key,false)?;
            let pem=read_toml(&mysql.rsa_public_key)?;
            if pem.len()>8192||pem.as_bytes().contains(&0)||!pem.starts_with("-----BEGIN PUBLIC KEY-----"){return Err("invalid database RSA public key".into())}
        }
    }else if cfg.sites.iter().any(|site|site.database_limits.is_some()){
        return Err("database limits require operator pool policy".into())
    }
    // Validate the entire configuration before starting any worker.
    for mut site in cfg.sites{
        if let Some(cap)=site.database_limits{
            let policy=cfg.database_pools.as_ref().ok_or("missing operator database policy")?;
            if cap.mysql>0||cap.postgres>0{
                if site.deploy.as_ref().is_some_and(|d|d.require_k128){return Err("automatic managed database qualification excludes staged K128 deployments".into())}
                if site.env.keys().any(|k|k.starts_with("TENSEKAI_DB_POOL")||k.starts_with("TENSEKAI_MYSQL_POOL")||k.starts_with("TENSEKAI_PG_POOL")||k.starts_with("TENSEKAI_NATIVE_")||k.starts_with("TENSEKAI_PROXY_")){
                    return Err("automatic pool cannot mix configured native profiles".into())
                }
                site.database_env.insert("TENSEKAI_MANAGED_DB".into(),"1".into());
                if cap.mysql>0{
                    let mysql=policy.mysql.as_ref().ok_or("missing MySQL operator policy")?;
                    site.database_env.insert("TENSEKAI_EXPERIMENTAL_DYNAMIC_MYSQL".into(),"1".into());
                    site.database_env.insert("TENSEKAI_DYNAMIC_MYSQL_UPSTREAM".into(),mysql.upstream.to_string());
                    site.database_env.insert("TENSEKAI_DYNAMIC_MYSQL_MAX".into(),cap.mysql.to_string());
                    site.database_env.insert("TENSEKAI_DYNAMIC_MYSQL_RSA_PUBLIC_KEY".into(),read_toml(&mysql.rsa_public_key)?);
                }
                if cap.postgres>0{
                    let pg=policy.postgres.as_ref().ok_or("missing PostgreSQL operator policy")?;
                    site.database_env.insert("TENSEKAI_EXPERIMENTAL_DYNAMIC_PG".into(),"1".into());
                    site.database_env.insert("TENSEKAI_DYNAMIC_PG_UPSTREAM_HOST".into(),pg.upstream.ip().to_string());
                    site.database_env.insert("TENSEKAI_DYNAMIC_PG_UPSTREAM_PORT".into(),pg.upstream.port().to_string());
                    site.database_env.insert("TENSEKAI_DYNAMIC_PG_MAX".into(),cap.postgres.to_string());
                }
            }
        }
        site.restart_snapshot=cfg.restart_workers;
        site.quic_relay=quic_relay.clone();site.quic_site=sites.len() as u32+1;
        let (address,uses_tls)=site_endpoint(&site,cfg.listen,cfg.tls,cfg.http_listen)?;
        site.active_listener=Some(address);
        if site.transport.as_deref()==Some("both"){site.secondary_http=cfg.http_listen;}
        site.public_tls=cfg.public_tls&&uses_tls;
        site.public_http=cfg.public_http||(cfg.http_listen.is_some()&&!uses_tls);
        if (cfg.public_tls||cfg.public_http)&&(site.runtime_id.is_none()||site.deploy.is_none()){
            return Err("public handoff requires catalog runtime and hot-deploy resource reserve for every site".into())
        }
        if site.hosts.is_empty()||site.hosts.len()>128{return Err("invalid site hosts".into())}
        for h in &mut site.hosts{
            if !handoff::valid_host(h){return Err("invalid site host".into())}
            *h=h.to_ascii_lowercase();
            if !known.insert(h.clone()){return Err("duplicate site host".into())}
        }
        if known.len()>256{return Err("too many hosts".into())}
        cfg.acme_renewal.effective(site.acme_renewal)?;
        validate_fallback_site(&site,cfg.isolate_users,cfg.public_tls,cfg.listen,cfg.http_listen,uses_tls)?;
        if let Some(email)=site.acme_email.as_ref(){
            validate_acme_email(email)?;
            if !cfg.isolate_users||!cfg.public_tls||cfg.http_listen.map(|a|a.port())!=Some(80)||cfg.listen.port()!=443||!uses_tls||site.acme_webroot.is_none()||site.runtime_id.is_none()||site.deploy.is_none()||site.hosts.iter().any(|h|!dns_name(h)){
                return Err("scheduled ACME requires isolated public TLS site with ACME webroot and hot deploy".into())
            }
        }
        if site.redirect_https||site.acme_webroot.is_some(){
            if site.secondary_http.is_some()&&site.redirect_https{return Err("redirect policy requires HTTPS-only application transport".into())}
            if cfg.http_listen.is_none()||!uses_tls{
                return Err("HTTP redirect/ACME policy requires a TLS site in dual ingress mode".into())
            }
            let challenge_dir=site.acme_webroot.as_ref().map(|p|crate::acme_http01::challenge_dir(p)).transpose()?;
            if let Some(dir)=challenge_dir.as_ref(){if !challenge_dirs.insert(dir.clone()){return Err("ACME webroot must be unique per site".into())}}
            if site.secondary_http.is_none(){for host in &site.hosts{
                http_policies.insert(host.clone(),crate::http_ingress::Policy{redirect:site.redirect_https,challenge_dir:challenge_dir.clone()});
            }}
        }
        if let Some(id)=site.runtime_id.as_ref(){
            if !site.runtime.as_os_str().is_empty(){return Err("choose runtime or runtime_id, not both".into())}
            let entry=runtimes.get(id).ok_or("unknown PHP runtime id")?;
            site.runtime=entry.binary.clone();site.expected_php=Some(entry.php_version.clone());
        }else{
            if site.runtime.as_os_str().is_empty(){return Err("site runtime or runtime_id required".into())}
            site.runtime=std::fs::canonicalize(base.join(site.runtime))?;
        }
        site.config=std::fs::canonicalize(base.join(site.config))?;
        if !site.runtime.is_file(){return Err("invalid runtime executable".into())}
        if cfg.isolate_users{
            let uid=site.uid.ok_or("isolated site uid required")?;let gid=site.gid.ok_or("isolated site gid required")?;
            if uid<1000||gid<1000||uid==65534||gid==65534||uid==u32::MAX||gid==u32::MAX||!uids.insert(uid)||!gids.insert(gid){return Err("distinct nonprivileged site uid/gid required".into())}
            protected(&site.runtime,false)?;protected(&site.config,false)?;
            let m=std::fs::metadata(&site.config)?;
            if m.gid()!=gid||m.mode()&0o007!=0{return Err("worker config must be root-owned and private to its site group".into())}
        }else if site.uid.is_some()||site.gid.is_some(){return Err("uid/gid require isolated mode".into())}
        match (&cgroup_parent,&site.limits){
            (Some(_),Some(limits))=>limits.validate()?,
            (None,None)=>{},
            _=>return Err("cgroup parent and every site resource limit must be configured together".into()),
        }
        if site.validate_portable_ini&&(!cfg.isolate_users||site.runtime_id.is_none()){
            return Err("portable INI guard requires isolated catalog-managed site".into())
        }
        if site.shared_downloads&&(!cfg.isolate_users||cgroup_parent.is_none()){return Err("shared downloads require isolated cgroups".into())}
        if site.persist_madosho_rules&&(!cfg.isolate_users||cgroup_parent.is_none()){return Err("protected Madosho.rules persistence requires isolated cgroups".into())}
        if site.env.keys().any(|k|!approved_worker_env(k)){return Err("invalid worker env key".into())}
        site.hosts.sort();
        let watch=if let Some(d)=site.deploy.as_mut(){
            if d.source_owner_uid.is_some_and(|u|u<1000||u==65534||u==u32::MAX)||d.source_owner_uid.is_some()&&d.source_root.is_none(){return Err("invalid authorized source owner".into())}
            if let Some(root)=d.source_root.as_ref(){if !source_roots.insert(std::fs::canonicalize(root)?){return Err("duplicate automatic source root".into())}}
            if d.source_observer_root.is_some()&&d.source_root.is_none(){return Err("source observer root requires automatic source deployment".into())}
            if d.source_root.is_some()&&!d.require_k128{return Err("automatic source deployment requires the protected K128 profile".into())}
            let lim=site.limits.as_ref().ok_or("hot deploy requires cgroup limits")?;
            if d.generation_memory_mib<64||d.generation_memory_mib>lim.memory_mib/2||
                d.generation_pids_max<16||d.generation_pids_max>lim.pids_max/2{
                return Err("reserve resource capacity for two generations".into())
            }
            let marker=base.join(&d.marker);
            let dir=std::fs::canonicalize(marker.parent().ok_or("missing marker directory")?)?;
            d.marker=dir.join(marker.file_name().ok_or("missing marker name")?);
            if !markers.insert(d.marker.clone()){return Err("duplicate deployment marker".into())}
            let (watch,initial)=observer::Observer::new(d.marker.clone())?;
            site.config=initial;
            Some(watch)
        }else{None};
        validate_worker(&site,&site.config,address,uses_tls)?;
        resolve_runtime(&site,&site.config,&runtimes)?;
        if cfg.process_state_dir.is_some(){
            let identity=crate::process_control::SiteIdentity{host:site.hosts[0].clone(),uid:site.uid.ok_or("process manager requires site uid")?,gid:site.gid.ok_or("process manager requires site gid")?,php_cli:process_php_cli(&site,&runtimes)?};
            for host in &site.hosts{process_sites.insert(host.clone(),identity.clone());}
        }
        if !site.processes.is_empty(){
            let dir=cfg.process_state_dir.as_ref().ok_or("process manager requires process_state_dir")?;
            let parent=cgroup_parent.as_ref().ok_or("process manager requires cgroups")?;
            let uid=site.uid.ok_or("process manager requires site uid")?;
            let gid=site.gid.ok_or("process manager requires site gid")?;
            if prepared_processes.len()+site.processes.len()>crate::process_fleet::MAX_PROCESSES{return Err("too many supervised processes per master".into())}
            let identity=process_sites.get(&site.hosts[0]).ok_or("missing process site identity")?;
            prepared_processes.extend(crate::process_fleet::prepare(dir,parent,uid,gid,identity.php_cli.as_ref(),std::mem::take(&mut site.processes))?);
        }
        sites.push((site,watch));

    }
    let audit=crate::audit::Audit::start(cfg.audit_log)?;
    let audit_sink=audit.sink();
    if let Some(a)=&audit_sink{a.emit("master_starting",None,Some(std::process::id()),None,None);}
    // Commit catalog before any site revision referencing it can be committed.
    if let (Some(w),Some(initial))=(&catalog_watch,&catalog_initial){w.commit(initial)?;}
    let stop=Arc::new(AtomicBool::new(false));
    let mut routes=HashMap::new();
    let mut http_routes=HashMap::new();
    let mut managed=Vec::new();
    for (site,watch) in sites{
        let source=if let Some((root,marker,scope,owner))=site.deploy.as_ref().and_then(|d|d.source_root.as_ref().map(|r|(r,d.marker.as_path(),d.source_observer_root.as_deref(),d.source_owner_uid))){
            Some(crate::source_deploy::Source::new(root.clone(),scope,marker,owner.or(site.uid).ok_or("source site uid required")?,site.gid.ok_or("source site gid required")?)?)
        }else{None};
        let slot=Arc::new(RwLock::new(None));
        let group=match (&cgroup_parent,&site.limits){
            (Some(parent),Some(limits))=>{
                let uid=site.uid.ok_or("site uid required")?;
                if let Some(root)=cfg.process_state_dir.as_ref(){
                    let nonce=crate::process_owner::reserve_http(root,parent,uid)?;
                    Some(cgroup::Group::create_owned_http(parent,uid,&nonce,limits)?)
                }else{Some(cgroup::Group::create(parent,uid,limits)?)}
            },
            _=>None,
        };
        let generation=if let Some(d)=site.deploy.as_ref(){
            let parent=group.as_ref().ok_or("missing deployment cgroup")?;
            parent.prepare_generations()?;
            Some(parent.generation(0,d.generation_memory_mib,d.generation_pids_max)?)
        }else{None};
        let downloads=if site.shared_downloads{Some(SiteBroker::new(256).map_err(|_|"download broker initialization")?)}else{None};
        let (mut child,channel,quic,owner_input)=launch(&site,&site.config,&runtimes,&stop,generation.as_ref().or(group.as_ref()),downloads.as_ref())?;
        if let Some(w)=watch.as_ref(){
            if let Err(e)=w.commit(&site.config){terminate(&mut child);return Err(e.into())}
        }
        *slot.write().map_err(|_|"route lock poisoned")?=Some(channel);
        if let Some(q)=&quic{q.publish();}
        let table=if cfg.http_listen.is_some()&&site.public_http{&mut http_routes}else{&mut routes};
        for h in &site.hosts{table.insert(h.clone(),slot.clone());}
        if site.secondary_http.is_some(){for h in &site.hosts{http_routes.insert(h.clone(),slot.clone());}}
        if let Some(a)=&audit_sink{a.emit("worker_started",Some(&site.hosts[0]),Some(child.id()),Some(0),Some(true));}
        managed.push(Managed{site,slot,child:Some(child),generation,retired:None,group,watch,source,sequence:0,owner_input,quic,started:Instant::now(),retry_at:Instant::now(),attempts:0,downloads,download_cleanup:Instant::now()});
    }
    println!("TENSEKAI_MASTER_WORKERS_READY count={}",managed.len());
    let rt=tokio::runtime::Builder::new_multi_thread().worker_threads(2).enable_all().build()?;
    let process_fleet=crate::process_fleet::Fleet::start(prepared_processes,cfg.process_state_dir.clone(),cgroup_parent.clone(),process_sites)?;
    if let Some(a)=&audit_sink{a.emit("master_ready",None,Some(std::process::id()),None,Some(true));}
    let monitor_audit=audit_sink.clone();
    let stop_worker=stop.clone();
    let restart=cfg.restart_workers;let listen=cfg.listen;let tls=cfg.tls;
    // Dedicated monitoring thread: readiness waits never block listener I/O.
    let monitor=std::thread::Builder::new().name("tensekai-supervisor".into()).spawn(move||{
        while !stop_worker.load(Ordering::Acquire){
            if let Some(w)=catalog_watch.as_mut(){
                if let Some(next)=w.changed(){
                    let result=(||->Result<Catalog>{
                        let candidate=load_catalog_revision(&next,&base_catalog)?;
                        if !retains_catalog(&runtimes,&candidate){return Err("live catalog must retain all previous identities".into())}
                        w.commit(&next)?;
                        Ok(candidate)
                    })();
                    match result{
                        Ok(candidate)=>{runtimes=candidate;if let Some(a)=&monitor_audit{a.emit("catalog_activated",None,None,None,Some(true));}println!("TENSEKAI_CATALOG_ACTIVATED runtimes={}",runtimes.len());},
                        Err(e)=>{if let Some(a)=&monitor_audit{a.emit("catalog_rejected",None,None,None,Some(false));}eprintln!("TENSEKAI_CATALOG_REJECTED: {e}");},
                    }
                }
            }
            for m in &mut managed{
                if stop_worker.load(Ordering::Acquire){break}
                if m.download_cleanup.elapsed()>=Duration::from_secs(15){
                    if let Some(b)=&m.downloads{b.cleanup();}
                    m.download_cleanup=Instant::now();
                }
                if let Some(r)=m.retired.as_mut(){
                    let status=r.child.try_wait().ok().flatten();let done=status.is_some();
                    if !done&&Instant::now()>=r.deadline{eprintln!("TENSEKAI_DEPLOY_DRAIN_TIMEOUT host={} pid={}",m.site.hosts[0],r.child.id());let _=r.child.kill();let _=r.child.wait();}
                    if done||Instant::now()>=r.deadline{
                        if let Some(status)=status{if status.success(){println!("TENSEKAI_DEPLOY_DRAINED host={} pid={}",m.site.hosts[0],r.child.id());}else{eprintln!("TENSEKAI_DEPLOY_DRAIN_FAILED host={} pid={} status={status}",m.site.hosts[0],r.child.id());}}
                        m.retired.take();
                        if let Some(source)=m.source.as_ref(){
                            if let Some(w)=m.watch.as_ref(){if let Ok(_lock)=w.source_lock(){
                                let desired=w.desired().ok();
                                if let Err(e)=source.prune(&m.site.config,desired.as_deref()){eprintln!("TENSEKAI_SOURCE_PRUNE_FAILED: {e}");}
                            }}
                        }
                    }
                }
                if let Some(child)=m.child.as_mut(){
                    match child.try_wait(){
                        Ok(None)=>{
                            if m.retired.is_none(){
                                if let Some(next)=m.watch.as_mut().and_then(|w|w.changed()){
                                    if next!=m.site.config{
                                        let address=m.site.active_listener.unwrap_or(listen);
                                        let uses_tls=if m.site.public_http{false}else{tls};
                                        if let Err(e)=deploy(m,next,&runtimes,&stop_worker,address,uses_tls){
                                            if let Some(a)=&monitor_audit{a.emit("deploy_rejected",Some(&m.site.hosts[0]),None,Some(m.sequence),Some(false));}
                                            eprintln!("TENSEKAI_DEPLOY_REJECTED host={} error={e}",m.site.hosts[0]);
                                        }else if let Some(a)=&monitor_audit{a.emit("deploy_activated",Some(&m.site.hosts[0]),m.child.as_ref().map(|c|c.id()),Some(m.sequence),Some(true));}
                                    }
                                }else if m.watch.as_ref().and_then(|w|w.desired().ok()).as_ref()==Some(&m.site.config)
                                    &&m.source.as_mut().is_some_and(|s|s.ready()){
                                    let address=m.site.active_listener.unwrap_or(listen);
                                    let uses_tls=if m.site.public_http{false}else{tls};
                                    match deploy_source(m,&runtimes,&stop_worker,address,uses_tls){
                                        Ok(true)=>{if let Some(a)=&monitor_audit{a.emit("deploy_activated",Some(&m.site.hosts[0]),m.child.as_ref().map(|c|c.id()),Some(m.sequence),Some(true));}},
                                        Ok(false)=>{},
                                        Err(e)=>{if e.downcast_ref::<io::Error>().is_none_or(|e|e.kind()!=io::ErrorKind::Interrupted){
                                            if let Some(a)=&monitor_audit{a.emit("deploy_rejected",Some(&m.site.hosts[0]),None,Some(m.sequence),Some(false));}
                                            eprintln!("TENSEKAI_SOURCE_DEPLOY_REJECTED host={} error={e}",m.site.hosts[0]);
                                        }},
                                    }
                                }
                            }
                            continue
                        },
                        Ok(Some(_))=>{
                            if let Some(a)=&monitor_audit{a.emit("worker_exit",Some(&m.site.hosts[0]),Some(child.id()),Some(m.sequence),None);}
                            eprintln!("TENSEKAI_WORKER_EXIT pid={} (other sites remain active)",child.id());
                            if let Ok(mut slot)=m.slot.write(){*slot=None;}
                            m.child.take();m.quic.take();m.owner_input.take();
                            if let Some(g)=m.generation.as_ref().or(m.group.as_ref()){
                                if let Err(e)=g.clear(){eprintln!("TENSEKAI_CGROUP_CLEAR_FAILED: {e}");}
                            }
                            if m.started.elapsed()>=Duration::from_secs(60){m.attempts=0;}
                            m.retry_at=Instant::now()+Duration::from_millis(250u64<<m.attempts.min(5));
                        }
                        Err(_)=>continue,
                    }
                }
                if !restart||m.attempts>=5||Instant::now()<m.retry_at{continue}
                m.attempts+=1;
                match launch(&m.site,&m.site.config,&runtimes,&stop_worker,m.generation.as_ref().or(m.group.as_ref()),m.downloads.as_ref()){
                    Ok((child,channel,quic,owner_input))=>{
                        let pid=child.id();m.child=Some(child);m.owner_input=owner_input;m.started=Instant::now();
                        if let Ok(mut slot)=m.slot.write(){*slot=Some(channel);}
                         if let Some(q)=&quic{q.publish();}m.quic=quic;
                        if let Some(a)=&monitor_audit{a.emit("worker_restarted",Some(&m.site.hosts[0]),Some(pid),Some(m.sequence),Some(true));}
                        println!("TENSEKAI_WORKER_RESTART pid={pid} attempt={}",m.attempts);
                    }
                    Err(_)=>{
                        m.retry_at=Instant::now()+Duration::from_millis(250u64<<m.attempts.min(5));
                        if let Some(a)=&monitor_audit{a.emit("worker_restart_failed",Some(&m.site.hosts[0]),None,Some(m.sequence),Some(false));}
                        eprintln!("TENSEKAI_WORKER_RESTART_FAILED attempt={} circuit_open={}",m.attempts,m.attempts>=5);
                    }
                }
            }
            std::thread::sleep(Duration::from_millis(100));
        }
        // Signal all live children before bounded cleanup.
        for m in &mut managed{
            if let Ok(mut slot)=m.slot.write(){*slot=None;}
            if let Some(relay)=&m.site.quic_relay{relay.deactivate(m.site.quic_site);}
            if let Some(c)=m.child.as_mut(){if matches!(c.try_wait(),Ok(None)){unsafe{libc::kill(c.id() as i32,libc::SIGTERM);}}}
        }
        // A shared deadline prevents shutdown duration growing per site.
        let deadline=Instant::now()+Duration::from_secs(10);
        while Instant::now()<deadline{
            if managed.iter_mut().all(|m|m.child.as_mut().is_none_or(|c|matches!(c.try_wait(),Ok(Some(_))))){break}
            std::thread::sleep(Duration::from_millis(25));
        }
        for m in &mut managed{if let Some(mut c)=m.child.take(){if !matches!(c.try_wait(),Ok(Some(_))){let _=c.kill();let _=c.wait();}}}
    })?;
    let result=rt.block_on(async{
        if let Some(http)=cfg.http_listen{
            // Bind both before publishing either readiness event. A failure
            // on either listener stops the entire ingress, not a partial host.
            let https_listener=tokio::net::TcpListener::bind(cfg.listen).await?;
            let http_listener=tokio::net::TcpListener::bind(http).await?;
            if notify{notify_systemd_ready()?;}
            tokio::select!{
                result=handoff::dispatch_bound(https_listener,cfg.listen,routes,true)=>result,
                result=crate::http_ingress::dispatch(http_listener,http,http_routes,http_policies,cfg.listen.port(),audit_sink.clone())=>result
            }
        }else if notify{
            let standard_port=if cfg.tls{443}else{80};
            if routes.is_empty()||routes.len()>256||(!cfg.public_tls&&!cfg.public_http&&!cfg.listen.ip().is_loopback())||
                ((cfg.public_tls||cfg.public_http)&&cfg.listen.port()<1024&&cfg.listen.port()!=standard_port){
                return Err(io::Error::other("invalid systemd dispatcher configuration"))
            }
            let listener=tokio::net::TcpListener::bind(cfg.listen).await?;
            notify_systemd_ready()?;
            handoff::dispatch_bound(listener,cfg.listen,routes,cfg.tls).await
        }else{
            handoff::dispatch_live_mode(cfg.listen,routes,cfg.tls,cfg.public_tls||cfg.public_http).await
        }
    });
    stop.store(true,Ordering::Release);
    drop(process_fleet);
    monitor.join().map_err(|_|"supervisor panicked")?;
    if let Some(a)=&audit_sink{a.emit("master_stopped",None,Some(std::process::id()),None,Some(result.is_ok()));}
    drop(rt);drop(audit_sink);drop(audit);
    result?;
    Ok(())
}

fn resolve_runtime(site:&Site,config:&Path,catalog:&Catalog)->Result<(PathBuf,Option<String>,String)>{
    if site.uid.is_some(){protected(config,false)?;}
    let worker:toml::Value=toml::from_str(&read_toml(config)?)?;
    let php=worker.get("php");
    let requested=php.and_then(|p|p.get("runtime_id"));
    let id=if let Some(value)=requested{
        if site.runtime_id.is_none()||site.deploy.is_none(){return Err("revision runtime_id requires a catalog-managed deploy site".into())}
        Some(value.as_str().ok_or("invalid revision runtime_id")?)
    }else{site.runtime_id.as_deref()};
    let entry=id.map(|id|catalog.get(id).ok_or("unknown revision PHP runtime id")).transpose()?;
    let (binary,version)=match entry{Some(e)=>(e.binary.clone(),Some(e.php_version.clone())),None=>(site.runtime.clone(),site.expected_php.clone())};
    if site.uid.is_some(){protected(&binary,false)?;}
    if let Some(e)=entry{if let Some((package,_))=pinned_package(e)?{require_pinned_opcache_ini(&package,e.package.as_ref().ok_or("missing runtime package pin")?,config,php)?;}}
    let selected=selected_extensions(entry,php)?;
    Ok((binary,version,selected))
}
// Probe only the administrator-pinned CLI, never site scripts, with the
// site's real identity and no loaded ini or inherited environment.
fn verify_php_cli_version(binary:&Path,version:&str,uid:u32,gid:u32)->Result<()>{
    verify_php_cli_version_with_opcache(binary,version,uid,gid,None)
}
fn verify_php_cli_version_with_opcache(binary:&Path,version:&str,uid:u32,gid:u32,opcache:Option<&Path>)->Result<()>{
    use std::process::Stdio;
    let mut cmd=Command::new(binary);
    cmd.arg("-n");
    let program=if let Some(module)=opcache{
        cmd.args(["-d",&format!("zend_extension={}",module.to_str().ok_or("invalid OPcache path")?)]);
        "exit(PHP_SAPI === 'cli' && PHP_ZTS && PHP_VERSION === $argv[1] && extension_loaded('Zend OPcache') && phpversion('Zend OPcache') === PHP_VERSION ? 0 : 1);"
    }else{"exit(PHP_SAPI === 'cli' && PHP_ZTS && PHP_VERSION === $argv[1] ? 0 : 1);"};
    cmd.args(["-r",program,"--",version])
        .env_clear().current_dir("/").stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());
    let parent=std::process::id() as i32;
    unsafe{cmd.pre_exec(move||{
        if libc::setgroups(0,std::ptr::null())!=0||libc::setresgid(gid,gid,gid)!=0||libc::setresuid(uid,uid,uid)!=0||
            libc::prctl(libc::PR_SET_NO_NEW_PRIVS,1,0,0,0)!=0||
            libc::prctl(libc::PR_SET_PDEATHSIG,libc::SIGKILL)!=0||libc::getppid()!=parent{
            return Err(io::Error::from_raw_os_error(libc::EPERM))
        }
        for (resource,limit) in [(libc::RLIMIT_CORE,0),(libc::RLIMIT_CPU,5),(libc::RLIMIT_AS,1024*1024*1024),(libc::RLIMIT_NOFILE,64),(libc::RLIMIT_NPROC,32),(libc::RLIMIT_FSIZE,0)]{
            let r=libc::rlimit{rlim_cur:limit,rlim_max:limit};
            if libc::setrlimit(resource,&r)!=0{return Err(io::Error::last_os_error())}
        }
        Ok(())
    });}
    let mut child=cmd.spawn()?;
    let deadline=Instant::now()+Duration::from_secs(10);
    loop{
        match child.try_wait(){
            Ok(Some(status))=>return if status.success(){Ok(())}else{Err("PHP CLI version, SAPI or ZTS mismatch".into())},
            Ok(None) if Instant::now()<deadline=>std::thread::sleep(Duration::from_millis(25)),
            _=>break
        }
    }
    let _=child.kill();let _=child.wait();
    Err("PHP CLI version probe failed or timed out".into())
}
fn process_php_cli(site:&Site,catalog:&Catalog)->Result<Option<crate::process_control::PhpCli>>{
    let worker:toml::Value=toml::from_str(&read_toml(&site.config)?)?;
    let php=worker.get("php");
    let id=php.and_then(|p|p.get("runtime_id")).and_then(|v|v.as_str()).or(site.runtime_id.as_deref());
    let Some(entry)=id.and_then(|id|catalog.get(id))else{return Ok(None)};
    let Some(cli)=&entry.cli else{return Ok(None)};
    let ini=site.config.parent().ok_or("missing worker config directory")?.join(php.and_then(|p|p.get("ini")).and_then(|v|v.as_str()).unwrap_or("php.ini"));
    // A static-only site without a PHP ini remains valid. Reject managed
    // CLI requests later instead of falling back to the system ini.
    if !ini.exists(){return Ok(None)}
    protected(&ini,false)?;
    verify_php_cli_version(&cli.binary,&entry.php_version,site.uid.ok_or("missing CLI uid")?,site.gid.ok_or("missing CLI gid")?)?;
    let extensions=selected_extensions(Some(entry),php)?;
    let mut args=vec!["-c".to_owned(),ini.to_str().ok_or("invalid CLI ini path")?.to_owned()];
    for line in extensions.lines(){let path=line.split('\t').nth(2).ok_or("invalid CLI extension selection")?;args.push("-d".into());args.push(format!("extension={path}"));}
    Ok(Some(crate::process_control::PhpCli{binary:cli.binary.clone(),version:entry.php_version.clone(),args}))
}
fn selected_extensions(entry:Option<&Runtime>,php:Option<&toml::Value>)->Result<String>{
    let mut selected=String::new();
    if let Some(value)=php.and_then(|p|p.get("extensions")){
        let names=value.as_array().ok_or("extensions must be an array")?;
        if names.len()>128{return Err("too many selected extensions".into())}
        let mut seen=std::collections::HashSet::new();let mut roots=Vec::new();
        for v in names{
            let name=v.as_str().filter(|n|safe_module_name(n)).ok_or("invalid extension selection")?;
            if !seen.insert(name){return Err("duplicate selected extension".into())}
            roots.push(name.to_owned());
        }
        if !roots.is_empty(){
            let runtime=entry.ok_or("extension not approved for selected PHP runtime")?;
            for name in extension_order(runtime,&roots)?{
                let ext=&runtime.extensions[&name];verify_extension(ext)?;
                selected.push_str(&format!("{}\t{}\t{}\n",name,ext.version,ext.path.to_str().ok_or("invalid extension path")?));
            }
        }
    }
    Ok(selected)
}
fn worker_has_tls(config:&Path)->Result<bool>{
    let worker:toml::Value=toml::from_str(&read_toml(config)?)?;
    Ok(worker.get("server").ok_or("missing worker server")?.get("tls").is_some())
}
// Scope preparation is optional and out of the request path. The privileged
// launcher only reads protected admin files, never the entrypoint/dependencies
// listed in the manifest. Their expected hashes are not execution licenses.
struct PreparedManagedScope {
    descriptor: std::fs::File,
    scope: [u8;32],
    source: [u8;32],
    profile: crate::admission_scope::OwnerProfile,
    owner_binary: Option<std::fs::File>,
}

fn prepare_managed_scope(site:&Site,config:&Path,catalog:&Catalog,worker:&toml::Value,
    runtime:&Path,version:Option<&str>,extensions:&str)->Result<Option<PreparedManagedScope>>{
    if site.deploy.is_none()||site.uid.is_none()||site.gid.is_none(){return Ok(None)}
    let manifest_path=config.with_extension("isekai-scope.toml");
    match std::fs::symlink_metadata(&manifest_path){
        Err(e) if e.kind()==io::ErrorKind::NotFound=>return Ok(None),
        Err(e)=>return Err(e.into()),
        Ok(_)=>{}
    }
    protected(&manifest_path,true)?;
    let manifest_text=read_toml(&manifest_path)?;
    let manifest=crate::admission_scope::Manifest::parse(&manifest_text)?;
    verify_runtime_binary(runtime,manifest.runtime_digest())?;
    let version=version.ok_or("managed admission scope requires exact catalog PHP identity")?;
    let application=worker.get("application").ok_or("missing managed application")?;
    let base=config.parent().ok_or("missing worker revision directory")?;
    let root=std::fs::canonicalize(base.join(application.get("root").and_then(|v|v.as_str()).ok_or("missing private application root")?))?;
    let public=Path::new(application.get("public").and_then(|v|v.as_str()).unwrap_or("public"));
    let php=worker.get("php").ok_or("missing configured PHP profile")?;
    let routes=php.get("entrypoints").and_then(|v|v.as_array()).ok_or("managed admission requires explicit PHP routes")?;
    manifest.verify_route(public,routes.iter().filter_map(|v|v.as_str()))?;
    let ini=base.join(php.get("ini").and_then(|v|v.as_str()).unwrap_or("php.ini"));
    let ini_sha256=protected_digest(&ini,false)?;
    let config_sha256=protected_digest(config,false)?;
    let runtime_id=php.get("runtime_id").and_then(|v|v.as_str()).or(site.runtime_id.as_deref())
        .ok_or("managed admission requires catalog runtime")?;
    let selected=catalog.get(runtime_id).ok_or("missing scoped runtime")?;
    let mut extension_identity=extensions.to_owned();
    let profile=manifest.owner_profile();
    let owner_binary=if profile==crate::admission_scope::OwnerProfile::WordPressEarlyFrontend{
        let Some(owner)=selected.isekai_owner.as_ref() else{return Ok(None)};
        let executable=owner.open_verified()?;
        extension_identity.push_str(&owner.scope_identity());
        Some(executable)
    }else{None};
    if let Some(cli)=&selected.cli {
        extension_identity.push_str("pinned-cli=");
        extension_identity.push_str(&cli.sha256);
        extension_identity.push('\n');
    }
    for line in extensions.lines(){
        let name=line.split_once('\t').ok_or("invalid selected extension")?.0;
        let entry=selected.extensions.get(name).ok_or("missing pinned extension")?;
        extension_identity.push_str(name);extension_identity.push('=');extension_identity.push_str(&entry.sha256);extension_identity.push('\n');
    }
    let mut launch_id=[0u8;32];
    getrandom::getrandom(&mut launch_id).map_err(|_|"managed scope entropy unavailable")?;
    let identity=crate::admission_scope::SiteIdentity{
        uid:site.uid.unwrap(),gid:site.gid.unwrap(),root:&root,revision:config,
        config_sha256:&config_sha256,php_version:version,ini_sha256:&ini_sha256,
        extensions:&extension_identity,hosts:&site.hosts,
    };
    let scope=manifest.bind(&identity,launch_id);
    Ok(Some(PreparedManagedScope{
        descriptor:crate::managed_scope_wire::seal(scope,manifest_text.as_bytes())?,
        scope,source:manifest.entrypoint_digest(),profile,owner_binary,
    }))
}

// Shared fork-side setup for site-owned processes. Install the resource
// envelope first, then permanently drop groups/UID/GID before any exec.
// Only async-signal-safe system calls belong in this function.
unsafe fn constrain_site_child(attach:Option<&std::fs::File>,identity:Option<(u32,u32)>,parent:i32)->io::Result<()>{
    // Enter the cgroup before dropping credentials and before exec.
    // No tenant code can run before the resource limits apply.
    if let Some(file)=attach{
        let bytes=b"0";
        if libc::write(file.as_raw_fd(),bytes.as_ptr().cast(),bytes.len())!=1{return Err(io::Error::last_os_error())}
    }
    if let Some((uid,gid))=identity{
        // Supplementary groups must be removed BEFORE permanently dropping identity.
        if libc::setgroups(0,std::ptr::null())!=0||libc::setresgid(gid,gid,gid)!=0||libc::setresuid(uid,uid,uid)!=0{return Err(io::Error::last_os_error())}
        if libc::geteuid()!=uid||libc::getegid()!=gid{return Err(io::Error::from_raw_os_error(libc::EPERM))}
    }
    if libc::prctl(libc::PR_SET_NO_NEW_PRIVS,1,0,0,0)!=0{return Err(io::Error::last_os_error())}
    let core=libc::rlimit{rlim_cur:0,rlim_max:0};
    if libc::setrlimit(libc::RLIMIT_CORE,&core)!=0{return Err(io::Error::last_os_error())}
    if identity.is_some(){
        let mut current:libc::rlimit=std::mem::zeroed();
        if libc::getrlimit(libc::RLIMIT_NOFILE,&mut current)!=0{return Err(io::Error::last_os_error())}
        let limit=current.rlim_max.min(4096);
        let files=libc::rlimit{rlim_cur:limit,rlim_max:limit};
        if libc::setrlimit(libc::RLIMIT_NOFILE,&files)!=0{return Err(io::Error::last_os_error())}
    }
    // Linux clears PDEATHSIG on credential changes; set it afterwards.
    if libc::prctl(libc::PR_SET_PDEATHSIG,libc::SIGTERM)!=0{return Err(io::Error::last_os_error())}
    if libc::getppid()!=parent{return Err(io::Error::from_raw_os_error(libc::ESRCH))}
    Ok(())
}

fn launch(site:&Site,config:&Path,catalog:&Catalog,stop:&AtomicBool,group:Option<&cgroup::Group>,downloads:Option<&Arc<SiteBroker>>)->Result<(Child,Arc<UnixDatagram>,Option<GenerationHandle>,Option<PendingOwnerInput>)>{
    let pending_tls=site.initial_tls&&!worker_has_tls(config)?;
    if pending_tls&&(!site.public_tls||site.secondary_http.is_none()||site.acme_webroot.is_none()){return Err("invalid initial TLS worker mode".into())}
    let worker:toml::Value=toml::from_str(&read_toml(config)?)?;
    if site.deploy.as_ref().is_some_and(|d|d.require_k128){crate::immutable_release::validate(config,&worker)?;}
    let h3_enabled=worker.get("server").and_then(|v|v.get("http3")).is_some();
    if h3_enabled&&(!site.public_tls||pending_tls||site.uid.is_none()||group.is_none()||site.quic_relay.is_none()){return Err("HTTP/3 requires enabled master UDP relay and isolated TLS worker".into())}
    let quic=if h3_enabled{Some(site.quic_relay.as_ref().unwrap().prepare(site.quic_site,&site.hosts)?)}else{None};
    let quic_fd=quic.as_ref().map(|(_,s)|s.as_raw_fd());
    let parent=std::process::id() as i32;
    if stop.load(Ordering::Acquire){return Err("shutdown requested".into())}
    // All descendants of the old generation must be gone before a replacement
    // starts in the same resource envelope.
    let attach=if let Some(g)=group{g.clear()?;Some(g.attach_file()?)}else{None};
    let (runtime,expected_php,managed_extensions)=resolve_runtime(site,config,catalog)?;
    if site.uid.is_some(){protected(&runtime,false)?;protected(config,false)?;}
    let admission_scope=match prepare_managed_scope(site,config,catalog,&worker,&runtime,expected_php.as_deref(),&managed_extensions){
        Ok(scope)=>scope,
        Err(_)=>{eprintln!("TENSEKAI_MANAGED_SCOPE_UNAVAILABLE retained=classic-admission");None}
    };
    let admission_scope_fd=admission_scope.as_ref().map(|scope|scope.descriptor.as_raw_fd());
    let admission_cli=if admission_scope.is_some(){
        (||->Result<Option<std::fs::File>>{
            use std::os::unix::fs::OpenOptionsExt;
            let id=worker.get("php").and_then(|p|p.get("runtime_id")).and_then(|v|v.as_str()).or(site.runtime_id.as_deref());
            let Some(cli)=id.and_then(|id|catalog.get(id)).and_then(|r|r.cli.as_ref())else{return Ok(None)};
            verify_runtime_binary(&cli.binary,&cli.sha256)?;
            Ok(Some(std::fs::OpenOptions::new().read(true).custom_flags(libc::O_NOFOLLOW|libc::O_NONBLOCK).open(&cli.binary)?))
        })().unwrap_or_else(|_|{eprintln!("TENSEKAI_MANAGED_PARSER_UNAVAILABLE");None})
    }else{None};
    let admission_cli_fd=admission_cli.as_ref().map(|f|f.as_raw_fd());
    let plan_channel=admission_scope.as_ref().filter(|scope|{
        scope.owner_binary.is_some()||admission_cli_fd.is_some()
    }).and_then(|scope|{
        UnixDatagram::pair().ok().map(|(parent,child)|(parent,child,scope.scope,scope.source,scope.profile))
    });
    let plan_fd=plan_channel.as_ref().map(|(_,child,_,_,_)|child.as_raw_fd());
    if site.validate_portable_ini{
        validate_portable_ini(&runtime,expected_php.as_deref().ok_or("INI guard requires exact runtime version")?,config)?;
    }
        let state=if site.persist_madosho_rules{
            if group.is_none(){return Err("missing state broker cgroup".into())}
            let state=madosho_rules_state::State::open(config,site.uid.ok_or("missing site uid")?)?;
            let (broker,client)=UnixStream::pair()?;
            Some((state,broker,client))
        }else{None};
        let state_fd=state.as_ref().map(|(_,_,client)|client.as_raw_fd());
        let download_channel=downloads.map(|_|UnixStream::pair()).transpose()?;
        let download_fd=download_channel.as_ref().map(|(_,client)|client.as_raw_fd());
        let (master,worker)=UnixDatagram::pair()?;
        let fd=worker.as_raw_fd();
        let identity=site.uid.zip(site.gid);
        let mut cmd=Command::new(&runtime);
        cmd.arg("--handoff-fd").arg(fd.to_string()).arg("--config").arg(config)
            .env_clear().envs(&site.env).envs(&site.database_env).env("TENSEKAI_HANDOFF_READY_ACK","1");
        if site.restart_snapshot{cmd.env("TENSEKAI_SNAPSHOT_RESTART","1");}
        if site.deploy.as_ref().is_some_and(|d|d.require_k128){cmd.env("TENSEKAI_REQUIRE_K128_DEPLOY","1");}
        if site.public_tls{cmd.env("TENSEKAI_PUBLIC_TLS_HANDOFF","1");}
        if pending_tls{cmd.env("TENSEKAI_INITIAL_TLS_PENDING","1");}
        if site.public_http{cmd.env("TENSEKAI_PUBLIC_HTTP_HANDOFF","1");}
        if let Some(http)=site.secondary_http{
            cmd.env("TENSEKAI_DUAL_HTTP_HANDOFF",http.to_string());
            if let Some(webroot)=site.acme_webroot.as_ref(){crate::acme_http01::challenge_dir(webroot)?;cmd.env("TENSEKAI_DUAL_ACME_WEBROOT",webroot);}
        }
        if let Some(fd)=download_fd{cmd.env("TENSEKAI_DOWNLOAD_BROKER_FD",fd.to_string());}
        if let Some(fd)=quic_fd{cmd.env("TENSEKAI_QUIC_RELAY_FD",fd.to_string());}
        if let Some(fd)=admission_scope_fd{cmd.env("TENSEKAI_MANAGED_SCOPE_FD",fd.to_string());}
        if let Some(fd)=admission_cli_fd{cmd.env("TENSEKAI_MANAGED_CLI_FD",fd.to_string());}
        if let Some(fd)=plan_fd{cmd.env("TENSEKAI_MANAGED_PLAN_OFFER_FD",fd.to_string());}
        if let Some(state_fd)=state_fd{cmd.env("TENSEKAI_MADOSHO_RULES_STATE_FD",state_fd.to_string());}
        if let Some(version)=&expected_php{cmd.env("TENSEKAI_EXPECTED_PHP_VERSION",version);}
        if !managed_extensions.is_empty(){cmd.env("TENSEKAI_MANAGED_EXTENSIONS",managed_extensions);}
        if site.validate_portable_ini{cmd.env("TENSEKAI_VERIFY_LOCKED_INI","1");}
        // Only async-signal-safe system calls between fork and exec.
        unsafe{cmd.pre_exec(move||{
            constrain_site_child(attach.as_ref(),identity,parent)?;
            if libc::fcntl(fd,libc::F_SETFD,0)<0{return Err(io::Error::last_os_error())}
            if let Some(state_fd)=state_fd{if libc::fcntl(state_fd,libc::F_SETFD,0)<0{return Err(io::Error::last_os_error())}}
            if let Some(fd)=download_fd{if libc::fcntl(fd,libc::F_SETFD,0)<0{return Err(io::Error::last_os_error())}}
             if let Some(fd)=quic_fd{if libc::fcntl(fd,libc::F_SETFD,0)<0{return Err(io::Error::last_os_error())}}
            if let Some(fd)=admission_scope_fd{if libc::fcntl(fd,libc::F_SETFD,0)<0{return Err(io::Error::last_os_error())}}
            if let Some(fd)=admission_cli_fd{if libc::fcntl(fd,libc::F_SETFD,0)<0{return Err(io::Error::last_os_error())}}
            if let Some(fd)=plan_fd{if libc::fcntl(fd,libc::F_SETFD,0)<0{return Err(io::Error::last_os_error())}}
            Ok(())
        });}
        let mut child=cmd.spawn()?;
        let owner_binary=admission_scope.and_then(|scope|scope.owner_binary);
        drop(admission_cli);
        let owner_input=if let Some((parent,child_end,scope,source,profile))=plan_channel{
            drop(child_end);
            let (send,mut input)=PendingOwnerInput::channel();
            input._owner_binary=owner_binary;
            std::thread::Builder::new().name("tensekai-managed-plan-offer".into()).spawn(move||{
                if buffer_owner_offer(parent,scope,source,profile,send).is_ok(){
                    eprintln!("TENSEKAI_MANAGED_OWNER_INPUT_BUFFERED readiness=unverified");
                }
            }).ok().map(|_|input)
        }else{None};
         let quic=quic.map(|(handle,client)|{drop(client);handle});
        if let Some((server,client))=download_channel{
            drop(client);
            let broker=downloads.expect("paired download channel").clone();
            if let Err(e)=std::thread::Builder::new().name("download-broker".into()).spawn(move||{
                if broker.serve(server).is_err(){eprintln!("SERVER_DOWNLOAD_BROKER_CHANNEL_CLOSED");}
            }){
                terminate(&mut child);if let Some(g)=group{g.clear()?;}return Err(e.into())
            }
        }
        if let Some((state,broker,client))=state{
            drop(client);
            if let Err(e)=std::thread::Builder::new().name("madosho_rules-state".into()).spawn(move||{
                if let Err(e)=state.serve(broker){eprintln!("TENSEKAI_MADOSHO_RULES_BROKER_EXIT: {e}");}
            }){
                terminate(&mut child);
                if let Some(g)=group{g.clear()?;}
                return Err(e.into())
            }
        }
        let ready=(||->Result<()>{
        drop(worker);
        master.set_read_timeout(Some(Duration::from_millis(100)))?;
        let deadline=Instant::now()+Duration::from_secs(15);
        let mut msg=[0u8;64];
        loop{
            if stop.load(Ordering::Acquire){return Err("shutdown requested".into())}
            if child.try_wait()?.is_some(){return Err("worker exited before ready".into())}
            match master.recv(&mut msg){
                Ok(n) if &msg[..n]==(if pending_tls{&b"TENSEKAI-KAMI-HANDOFF/5 INITIAL TLS PENDING"[..]}else if site.secondary_http.is_some()&&site.acme_webroot.is_some(){&b"TENSEKAI-KAMI-HANDOFF/4 DUAL ACME READY"[..]}else if site.secondary_http.is_some(){&b"TENSEKAI-KAMI-HANDOFF/3 DUAL READY"[..]}else if site.public_tls{&b"TENSEKAI-KAMI-HANDOFF/2 PUBLIC TLS READY"[..]}else if site.public_http{&b"TENSEKAI-KAMI-HANDOFF/2 PUBLIC HTTP READY"[..]}else{&b"TENSEKAI-HTTP-HANDOFF/1 READY"[..]})=>break,
                Ok(_)=>return Err("invalid worker readiness acknowledgment".into()),
                Err(e) if matches!(e.kind(),io::ErrorKind::WouldBlock|io::ErrorKind::TimedOut)=>{},
                Err(e)=>return Err(e.into())
            }
            if Instant::now()>=deadline{return Err("worker readiness timeout".into())}
        }
        master.set_read_timeout(None)?;
        master.set_nonblocking(true)?;
        Ok(())})();
        if let Err(e)=ready{terminate(&mut child);if let Some(g)=group{g.clear()?;}return Err(e)}
    Ok((child,Arc::new(master),quic,owner_input))
}

// Opt-in management guard, before spawning a new generation, never on dispatch.
// Trusted root-owned INI paths; the probe receives only reviewed scalar values,
// not the actual config path or arbitrary extension/application code.
fn validate_portable_ini(runtime:&Path,version:&str,config:&Path)->Result<()>{
    use std::io::Write;
    use std::process::Stdio;
    use crate::ini_portable::{parse,portable,valid};
    let worker:toml::Value=toml::from_str(&read_toml(config)?)?;
    let php=worker.get("php").ok_or("INI guard requires PHP configuration")?;
    let ini=php.get("ini").and_then(|v|v.as_str()).unwrap_or("php.ini");
    let path=config.parent().ok_or("missing worker config directory")?.join(ini);
    protected(&path,false)?;
    let settings=parse(&read_toml(&path)?)?;
    let mut input=String::new();
    for (k,v) in settings{
        if portable(&k){
            if !valid(&k,&v){return Err("portable INI guard rejected directive".into())}
            input.push_str(&format!("{k}={v}\n"));
        }
    }
    if input.is_empty()||input.len()>4096{return Err("INI guard requires a nonempty bounded portable subset".into())}
    // At most PIPE_BUF bytes; a newly created blocking pipe can hold the
    // complete input even if the trusted probe has not begun reading.
    let mut cmd=Command::new(runtime);
    cmd.arg("--ini-check").arg(version).env_clear().current_dir("/")
        .stdin(Stdio::piped()).stdout(Stdio::null()).stderr(Stdio::null());
    let parent=std::process::id() as i32;
    unsafe{cmd.pre_exec(move||{
        if libc::setpgid(0,0)!=0||libc::setgroups(0,std::ptr::null())!=0||
            libc::setresgid(65534,65534,65534)!=0||libc::setresuid(65534,65534,65534)!=0||
            libc::prctl(libc::PR_SET_NO_NEW_PRIVS,1,0,0,0)!=0||
            libc::prctl(libc::PR_SET_PDEATHSIG,libc::SIGKILL)!=0||libc::getppid()!=parent{
            return Err(io::Error::from_raw_os_error(libc::EPERM))
        }
        for (resource,limit) in [(libc::RLIMIT_CORE,0),(libc::RLIMIT_CPU,5),(libc::RLIMIT_AS,1024*1024*1024),(libc::RLIMIT_NOFILE,64),(libc::RLIMIT_NPROC,32),(libc::RLIMIT_FSIZE,0)]{
            let r=libc::rlimit{rlim_cur:limit,rlim_max:limit};
            if libc::setrlimit(resource,&r)!=0{return Err(io::Error::last_os_error())}
        }
        Ok(())
    });}
    let mut child=cmd.spawn()?;
    let written=child.stdin.take().ok_or("missing INI probe pipe").and_then(|mut pipe|pipe.write_all(input.as_bytes()).map_err(|_|"INI probe input failed"));
    let deadline=Instant::now()+Duration::from_secs(10);
    if written.is_ok(){
        loop{
            match child.try_wait(){
                Ok(Some(status))=>{
                    unsafe{libc::kill(-(child.id() as i32),libc::SIGKILL);}
                    if status.success(){return Ok(())}
                    return Err("portable INI startup validation rejected candidate".into())
                },
                Ok(None) if Instant::now()<deadline=>std::thread::sleep(Duration::from_millis(25)),
                _=>break
            }
        }
    }
    unsafe{libc::kill(-(child.id() as i32),libc::SIGKILL);}
    let _=child.kill();let _=child.wait();
    Err("portable INI startup validation timed out or failed".into())
}

// Discover actual built-in INI directive names from the registered binary.
// Run only in the explicit management command, never in dispatch.
fn discover_ini_inventory(runtime:&Runtime,selected:&str)->Result<String>{
    use std::{io::Read,process::Stdio};
    protected(&runtime.binary,false)?;
    let mut cmd=Command::new(&runtime.binary);
    cmd.arg("--ini-inventory-managed").arg(&runtime.php_version);
    for line in selected.lines(){
        let fields:Vec<_>=line.split('\t').collect();
        if fields.len()!=3{return Err("invalid managed extension inventory selection".into())}
        let module=runtime.extensions.get(fields[0]).ok_or("extension not approved for inventory")?;
        verify_extension(module)?;
        if module.version!=fields[1]||module.path.to_str()!=Some(fields[2]){return Err("extension inventory identity mismatch".into())}
        cmd.args(fields);
    }
    cmd.env_clear().current_dir("/")
        .stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::null());
    let parent=std::process::id() as i32;
    unsafe{cmd.pre_exec(move||{
        if libc::setpgid(0,0)!=0||libc::setgroups(0,std::ptr::null())!=0||
            libc::setresgid(65534,65534,65534)!=0||libc::setresuid(65534,65534,65534)!=0||
            libc::prctl(libc::PR_SET_NO_NEW_PRIVS,1,0,0,0)!=0||
            libc::prctl(libc::PR_SET_PDEATHSIG,libc::SIGKILL)!=0||libc::getppid()!=parent{
            return Err(io::Error::from_raw_os_error(libc::EPERM))
        }
        for (resource,limit) in [(libc::RLIMIT_CORE,0),(libc::RLIMIT_CPU,5),(libc::RLIMIT_AS,1024*1024*1024),(libc::RLIMIT_NOFILE,64),(libc::RLIMIT_NPROC,32),(libc::RLIMIT_FSIZE,0)]{
            let r=libc::rlimit{rlim_cur:limit,rlim_max:limit};
            if libc::setrlimit(resource,&r)!=0{return Err(io::Error::last_os_error())}
        }
        Ok(())
    });}
    let mut child=cmd.spawn()?;
    let result=(||->Result<String>{
        let mut pipe=child.stdout.take().ok_or("missing INI inventory pipe")?;
        let fd=pipe.as_raw_fd();
        let flags=unsafe{libc::fcntl(fd,libc::F_GETFL)};
        if flags<0||unsafe{libc::fcntl(fd,libc::F_SETFL,flags|libc::O_NONBLOCK)}<0{return Err(io::Error::last_os_error().into())}
        let deadline=Instant::now()+Duration::from_secs(10);
        let mut data=Vec::new();let mut buf=[0u8;8192];let mut eof=false;
        loop{
            if Instant::now()>=deadline{return Err("INI inventory probe timed out".into())}
            if !eof{
                match pipe.read(&mut buf){
                    Ok(0)=>eof=true,
                    Ok(n)=>{
                        if data.len()+n>1024*1024{return Err("INI inventory exceeds output limit".into())}
                        data.extend_from_slice(&buf[..n]);
                    },
                    Err(e) if matches!(e.kind(),io::ErrorKind::WouldBlock|io::ErrorKind::Interrupted)=>{},
                    Err(e)=>return Err(e.into()),
                }
            }
            if let Some(status)=child.try_wait()?{
                if !status.success(){return Err("INI inventory probe failed".into())}
                if eof{break}
            }
            std::thread::sleep(Duration::from_millis(5));
        }
        let output=String::from_utf8(data)?;
        crate::php_ini_migration::catalog(&output)?;
        Ok(output)
    })();
    if result.is_err(){
        unsafe{libc::kill(-(child.id() as i32),libc::SIGKILL);}
        let _=child.kill();let _=child.wait();
    }
    result
}

#[derive(Deserialize,Serialize,PartialEq,Eq)]
#[serde(deny_unknown_fields)]
struct StageReceipt{
    schema:u32,host:String,master_sha256:String,source:String,source_sha256:String,
    catalog_revision:Option<String>,catalog_sha256:Option<String>,
    revision:String,revision_sha256:String,ini_sha256:String,
}
fn stage_digest(s:&str)->String{
    use sha2::{Digest,Sha256};
    format!("{:x}",Sha256::digest(s.as_bytes()))
}
fn protected_digest(path:&Path,private:bool)->Result<String>{
    protected(path,private)?;
    Ok(stage_digest(&read_toml(path)?))
}
fn receipt_name(name:&str)->Result<String>{
    if name.len()>100||!name.ends_with(".toml")||name.starts_with('.')||
        !name.bytes().all(|b|b.is_ascii_alphanumeric()||matches!(b,b'-'|b'_'|b'.')){
        return Err("invalid new local revision filename".into())
    }
    Ok(format!(".{name}.stage-receipt"))
}
fn committed_catalog_snapshot(base:&Path,marker:Option<&Path>)->Result<Option<(PathBuf,PathBuf)>>{
    let Some(marker)=marker else{return Ok(None)};
    let marker=base.join(marker);
    let dir=marker.parent().ok_or("missing catalog directory")?;
    if std::fs::canonicalize(dir)?!=dir{return Err("catalog directory must be canonical".into())}
    observer::check_dir(dir)?;
    let name=marker.file_name().and_then(|n|n.to_str()).ok_or("invalid catalog marker")?;
    if name.len()>128||name.starts_with('.')||!name.bytes().all(|b|b.is_ascii_alphanumeric()||matches!(b,b'-'|b'_'|b'.')){return Err("invalid catalog marker".into())}
    let state=dir.join(format!(".{name}.last-good"));
    let revision=observer::revision(&state)?;
    Ok(Some((state,revision)))
}
fn local_name(p:&Path)->Result<String>{
    Ok(p.file_name().and_then(|v|v.to_str()).ok_or("invalid revision filename")?.to_owned())
}

// Explicit root-only management command. Prepare two new protected files,
// never edit the live marker or existing generations.
pub fn stage_php_revision(args:&[String])->Result<()>{
    use std::{fs::{self,File,OpenOptions},io::Write,os::unix::fs::OpenOptionsExt};
    if unsafe{libc::geteuid()}!=0||args.len()!=9{
        return Err("usage (root): tensekai config stage MASTER_TOML HOST TARGET_RUNTIME auto|OLD_DEFAULTS OVERRIDES auto|TARGET_DEFAULTS auto|TARGET_INVENTORY LOCKED_POLICY NEW_REVISION.toml".into())
    }
    fn trusted(s:&str,private:bool)->Result<PathBuf>{
        let p=PathBuf::from(s);
        if !p.is_absolute()||fs::canonicalize(&p)?!=p{return Err("staging inputs require canonical absolute paths".into())}
        protected(&p,private)?;Ok(p)
    }
    fn create(dir:&Path,dest:&Path,body:&[u8],gid:u32,mode:u32)->Result<()>{
        // Exclusive staging and publication in the protected deploy directory.
        let name=dir.join(format!(".tensekai-stage-{}-{}",std::process::id(),dest.file_name().and_then(|n|n.to_str()).ok_or("invalid staged filename")?));
        let mut file=OpenOptions::new().write(true).create_new(true).mode(0o600).custom_flags(libc::O_NOFOLLOW).open(&name)?;
        let result=(||->Result<()>{
            file.write_all(body)?;
            if unsafe{libc::fchown(file.as_raw_fd(),0,gid)}!=0||unsafe{libc::fchmod(file.as_raw_fd(),mode)}!=0{return Err(io::Error::last_os_error().into())}
            file.sync_all()?;
            fs::hard_link(&name,dest)?;
            Ok(())
        })();
        drop(file);
        let cleanup=fs::remove_file(&name);
        result?;cleanup?;File::open(dir)?.sync_all()?;Ok(())
    }
    let path=trusted(&args[0],true)?;
    let base=path.parent().ok_or("missing master directory")?;
    let master_text=read_toml(&path)?;
    let cfg:Config=toml::from_str(&master_text)?;
    if !cfg.isolate_users{return Err("staging requires isolated master".into())}
    let base_catalog=validate_catalog(cfg.runtimes,base,true)?;
    for entry in base_catalog.values(){validate_dependencies(entry)?;}
    // Only the supervisor's committed catalog is authoritative. A pending
    // marker may be invalid or not yet accepted; never stage against it.
    let catalog_snapshot=committed_catalog_snapshot(base,cfg.catalog_marker.as_deref())?;
    let catalog_sha256=catalog_snapshot.as_ref().map(|(_,r)|protected_digest(r,true)).transpose()?;
    let catalog=if let Some((_,revision))=&catalog_snapshot{load_catalog_revision(revision,&base_catalog)?}else{base_catalog};
    let host=args[1].to_ascii_lowercase();
    let mut matches=cfg.sites.into_iter().filter(|s|s.hosts.iter().any(|h|h.eq_ignore_ascii_case(&host)));
    let mut site=matches.next().ok_or("unknown site")?;
    if matches.next().is_some(){return Err("ambiguous site".into())}
    if !site.validate_portable_ini||site.runtime_id.is_none(){return Err("site requires managed portable INI guard".into())}
    let uid=site.uid.ok_or("missing site UID")?;let gid=site.gid.ok_or("missing site GID")?;
    if uid<1000||gid<1000||uid==65534||gid==65534||uid==u32::MAX||gid==u32::MAX{return Err("invalid site identity".into())}
    site.hosts.iter_mut().for_each(|h|*h=h.to_ascii_lowercase());site.hosts.sort();
    let deploy=site.deploy.as_ref().ok_or("site has no deployment marker")?;
    let marker=base.join(&deploy.marker);
    let dir=marker.parent().ok_or("missing deploy directory")?;
    if fs::canonicalize(dir)?!=dir{return Err("deploy directory must be canonical".into())}
    observer::check_dir(dir)?;
    let marker_name=marker.file_name().and_then(|n|n.to_str()).ok_or("invalid deploy marker")?;
    let state=dir.join(format!(".{marker_name}.last-good"));
    let active=observer::revision(&state)?;
    let source_sha256=protected_digest(&active,false)?;
    let (site_listen,site_tls)=site_endpoint(&site,cfg.listen,cfg.tls,cfg.http_listen)?;
    site.restart_snapshot=cfg.restart_workers;
    site.public_tls=cfg.public_tls&&site_tls;
    site.public_http=cfg.public_http||(cfg.http_listen.is_some()&&!site_tls);
    validate_worker(&site,&active,site_listen,site_tls)?;
    let (source_runtime,source_version,_)=resolve_runtime(&site,&active,&catalog)?;
    if source_version.is_none()||!source_runtime.is_file(){return Err("invalid active catalog runtime".into())}
    let target=catalog.get(&args[2]).ok_or("unknown target runtime")?;
    let mut worker:toml::Value=toml::from_str(&read_toml(&active)?)?;
    let source_id=worker.get("php").and_then(|p|p.get("runtime_id")).and_then(|v|v.as_str()).or(site.runtime_id.as_deref()).ok_or("missing active runtime id")?;
    let source=catalog.get(source_id).ok_or("unknown active runtime id")?;
    let defaults_path=|runtime:&Runtime,input:&str|->Result<PathBuf>{
        match pinned_defaults(runtime)?{
            Some(p)=>{
                if input!="auto"&&trusted(input,false)?!=p{return Err("defaults path does not match pinned runtime package".into())}
                Ok(p)
            },
            None if input=="auto"=>Err("automatic defaults require pinned runtime package".into()),
            None=>trusted(input,false),
        }
    };
    let old=defaults_path(source,&args[3])?;
    let overrides=trusted(&args[4],true)?;
    let defaults=defaults_path(target,&args[5])?;
    // The exact target and approved dependency closure determine inventory.
    // A supplied list is an assertion, never an authority.
    let asserted=if args[6]=="auto"{None}else{Some(trusted(&args[6],false)?)};
    let selection=selected_extensions(Some(target),worker.get("php"))?;
    let inventory=discover_ini_inventory(target,&selection)?;
    if let Some(p)=asserted{
        let claimed=crate::php_ini_migration::catalog(&read_toml(&p)?)?;
        let actual=crate::php_ini_migration::catalog(&inventory)?;
        if !claimed.is_subset(&actual){return Err("provided inventory does not match target PHP runtime".into())}
    }
    let policy=trusted(&args[7],true)?;
    let name=&args[8];
    let receipt_path=dir.join(receipt_name(name)?);
    let dest=dir.join(name);
    let ini=dir.join(format!("{}.ini",name.trim_end_matches(".toml")));
    if fs::symlink_metadata(&dest).is_ok()||fs::symlink_metadata(&ini).is_ok()||fs::symlink_metadata(&receipt_path).is_ok(){return Err("revision destination already exists".into())}
    let (mut effective,locked)=crate::php_ini_migration::compose_revision(&old,&overrides,&defaults,&inventory,&policy)?;
    if let Some((package,_))=pinned_package(target)?{
        if let Some(module)=package.opcache_path(&target.package.as_ref().ok_or("missing target package pin")?.manifest){
            let value=module.to_str().ok_or("invalid OPcache path")?;
            effective=format!("zend_extension={value}\n{effective}");
        }
    }
    if locked.len()>128{return Err("too many locked directives".into())}
    let php=worker.get_mut("php").and_then(toml::Value::as_table_mut).ok_or("active PHP configuration required")?;
    if let Some(existing)=php.get("locked_ini"){
        for k in existing.as_array().ok_or("invalid active locked_ini")?{
            if !locked.iter().any(|v|Some(v.as_str())==k.as_str()){return Err("staged policy omits an existing locked directive".into())}
        }
    }
    // Preserve all application, resource, routing and module settings.
    php.insert("runtime_id".into(),toml::Value::String(args[2].clone()));
    php.insert("ini".into(),toml::Value::String(ini.to_str().ok_or("invalid INI destination")?.to_owned()));
    php.insert("locked_ini".into(),toml::Value::Array(locked.into_iter().map(toml::Value::String).collect()));
    let config=toml::to_string(&worker)?;
    if observer::revision(&state)?!=active{return Err("active site revision changed during staging; retry".into())}
    if let Some((state,revision))=&catalog_snapshot{
        if observer::revision(state)?!=*revision{return Err("committed runtime catalog changed during staging; retry".into())}
    }
    // Both files are inert until a separate administrator marker publication.
    // If the second creation fails, leave the first private file as an inert
    // orphan; never overwrite or delete a destination belonging to another run.
    create(dir,&ini,effective.as_bytes(),gid,0o640)?;
    create(dir,&dest,config.as_bytes(),gid,0o640)?;
    validate_worker(&site,&dest,site_listen,site_tls)?;
    resolve_runtime(&site,&dest,&catalog)?;
    validate_portable_ini(&target.binary,&target.php_version,&dest)?;
    if observer::revision(&state)?!=active||protected_digest(&active,false)?!=source_sha256||
        protected_digest(&path,true)?!=stage_digest(&master_text){
        return Err("source configuration changed during staging; retry".into())
    }
    if let Some((state,revision))=&catalog_snapshot{
        if observer::revision(state)?!=*revision||Some(protected_digest(revision,true)?)!=catalog_sha256{
            return Err("committed catalog changed during staging; retry".into())
        }
    }
    let receipt=StageReceipt{schema:1,host,master_sha256:stage_digest(&master_text),
        source:local_name(&active)?,source_sha256,
        catalog_revision:catalog_snapshot.as_ref().map(|(_,r)|local_name(r)).transpose()?,
        catalog_sha256,revision:name.clone(),revision_sha256:stage_digest(&config),
        ini_sha256:stage_digest(&effective)};
    // Receipt exists only after successful staging. Failed artifacts cannot
    // be approved through the management command.
    create(dir,&receipt_path,toml::to_string(&receipt)?.as_bytes(),0,0o600)?;
    println!("TENSEKAI_PHP_REVISION_STAGED runtime={} revision={name}",args[2]);
    Ok(())
}

// Publish an explicitly approved, successfully staged revision. Root-only,
// cooperative writers serialize on the per-marker lock. The supervisor still
// owns readiness, activation and last-good state; this command only requests it.
pub fn approve_php_revision(args:&[String])->Result<()>{
    use std::{fs::{self,File,OpenOptions},io::Write,os::unix::fs::OpenOptionsExt};
    if unsafe{libc::geteuid()}!=0||args.len()!=3{
        return Err("usage (root): tensekai config approve MASTER_TOML HOST REVISION.toml".into())
    }
    let path=PathBuf::from(&args[0]);
    if !path.is_absolute()||fs::canonicalize(&path)?!=path{return Err("master config must be canonical absolute path".into())}
    protected(&path,true)?;
    let master_text=read_toml(&path)?;
    let cfg:Config=toml::from_str(&master_text)?;
    if !cfg.isolate_users{return Err("approval requires isolated master".into())}
    let base=path.parent().ok_or("missing master directory")?;
    let host=args[1].to_ascii_lowercase();
    let mut matches=cfg.sites.iter().filter(|s|s.hosts.iter().any(|h|h.eq_ignore_ascii_case(&host)));
    let site=matches.next().ok_or("unknown site")?;
    if matches.next().is_some()||!site.validate_portable_ini||site.runtime_id.is_none(){return Err("approval requires unambiguous managed site".into())}
    let deploy=site.deploy.as_ref().ok_or("missing deploy marker")?;
    let marker=base.join(&deploy.marker);
    let dir=marker.parent().ok_or("missing deploy directory")?;
    if fs::canonicalize(dir)?!=dir{return Err("deploy directory must be canonical".into())}
    observer::check_dir(dir)?;
    let marker_name=local_name(&marker)?;
    if marker_name.len()>128||marker_name.starts_with('.')||!marker_name.bytes().all(|b|b.is_ascii_alphanumeric()||matches!(b,b'-'|b'_'|b'.')){return Err("invalid deploy marker".into())}
    let lock_path=dir.join(format!(".{marker_name}.publish-lock"));
    let lock=OpenOptions::new().read(true).write(true).create(true).mode(0o600).custom_flags(libc::O_NOFOLLOW|libc::O_NONBLOCK).open(&lock_path)?;
    let m=lock.metadata()?;
    if !m.is_file()||m.uid()!=0||m.mode()&0o077!=0||m.nlink()!=1{return Err("invalid deploy publication lock".into())}
    if unsafe{libc::flock(lock.as_raw_fd(),libc::LOCK_EX|libc::LOCK_NB)}!=0{return Err("deploy publication busy".into())}
    let state=dir.join(format!(".{marker_name}.last-good"));
    let name=&args[2];
    let receipt_path=dir.join(receipt_name(name)?);
    protected(&receipt_path,true)?;
    let receipt:StageReceipt=toml::from_str(&read_toml(&receipt_path)?)?;
    let dest=dir.join(name);
    let ini=dir.join(format!("{}.ini",name.trim_end_matches(".toml")));
    let verify=||->Result<()>{
        let active=observer::revision(&state)?;
        if observer::revision(&marker)?!=active{return Err("deploy publication pending or rejected; restore accepted marker first".into())}
        if receipt.schema!=1||receipt.host!=host||receipt.revision!=*name||
            receipt.source!=local_name(&active)?||receipt.source_sha256!=protected_digest(&active,false)?||
            receipt.master_sha256!=protected_digest(&path,true)?{
            return Err("staged receipt is stale or belongs to another site".into())
        }
        let snapshot=committed_catalog_snapshot(base,cfg.catalog_marker.as_deref())?;
        let catalog_revision=snapshot.as_ref().map(|(_,r)|local_name(r)).transpose()?;
        let catalog_sha256=snapshot.as_ref().map(|(_,r)|protected_digest(r,true)).transpose()?;
        if receipt.catalog_revision!=catalog_revision||receipt.catalog_sha256!=catalog_sha256{
            return Err("staged catalog snapshot is stale".into())
        }
        if receipt.revision_sha256!=protected_digest(&dest,false)?||receipt.ini_sha256!=protected_digest(&ini,false)?{
            return Err("staged artifact checksum mismatch".into())
        }
        Ok(())
    };
    verify()?;
    let tmp=dir.join(format!(".{marker_name}.approve-{}",std::process::id()));
    let mut out=OpenOptions::new().write(true).create_new(true).mode(0o600).custom_flags(libc::O_NOFOLLOW).open(&tmp)?;
    let result=(||->Result<()>{
        writeln!(out,"{name}")?;out.sync_all()?;
        verify()?;
        fs::rename(&tmp,&marker)?;
        Ok(())
    })();
    drop(out);
    if result.is_err(){let _=fs::remove_file(&tmp);return result}
    if let Err(e)=File::open(dir).and_then(|d|d.sync_all()){
        eprintln!("TENSEKAI_PHP_APPROVAL_DURABILITY_WARNING: {e}");
    }
    println!("TENSEKAI_PHP_REVISION_REQUESTED revision={name}");
    Ok(())
}

// Explicit first issuance for an already running TLS site with a short-lived
// bootstrap certificate. No issuance or network access during normal serving.
fn dns_name(h:&str)->bool{
    h.len()<=253&&h.contains('.')&&h.parse::<std::net::IpAddr>().is_err()&&
    h.split('.').all(|label|!label.is_empty()&&label.len()<=63&&
        !label.starts_with('-')&&!label.ends_with('-')&&
        label.bytes().all(|b|b.is_ascii_alphanumeric()||b==b'-'))
}
fn validate_acme_email(email:&str)->Result<()>{
    let (local,domain)=email.split_once('@').ok_or("invalid ACME contact email")?;
    if email.len()>254||local.is_empty()||local.len()>64||local.starts_with('-')||
        !local.bytes().all(|b|b.is_ascii_alphanumeric()||matches!(b,b'.'|b'_'|b'+'|b'-'))||
        !dns_name(domain){return Err("invalid ACME contact email".into())}
    Ok(())
}
// Only explicit opt-in sites are enrolled. A site failure does not prevent
// checking other certificates. No network or filesystem mutation in --plan.
pub fn notify_tls(args:&[String])->Result<()>{
    if unsafe{libc::geteuid()}!=0||!(args.len()==1||args.len()==2&&args[1]=="--status"){
        return Err("usage (root): tensekai tls notify MASTER_TOML [--status]".into())
    }
    let master=tls_trusted(&args[0],true,1024*1024)?;
    let cfg:Config=toml::from_str(&read_toml(&master)?)?;
    if !cfg.isolate_users{return Err("TLS notifications require isolated administrator master".into())}
    let Some(policy)=cfg.tls_notifications.as_ref()else{
        println!("TENSEKAI_TLS_NOTIFY_DISABLED");return Ok(())
    };
    crate::tls_notifications::deliver(policy,args.len()==2)
}
pub fn renew_all_tls(args:&[String])->Result<()>{scheduled_tls(args,false)}
pub fn failover_all_tls(args:&[String])->Result<()>{scheduled_tls(args,true)}
fn scheduled_tls(args:&[String],selection:bool)->Result<()>{
    if unsafe{libc::geteuid()}!=0||!(args.len()==1||args.len()==2&&matches!(args[1].as_str(),"--plan"|"--status")){
        return Err("usage (root): tensekai tls renew-all|failover-all MASTER_TOML [--plan|--status]".into())
    }
    let plan=args.get(1).map(String::as_str)==Some("--plan");
    let status=args.get(1).map(String::as_str)==Some("--status");
    let master=PathBuf::from(&args[0]);
    if !master.is_absolute()||std::fs::canonicalize(&master)?!=master{return Err("ACME master must be canonical absolute".into())}
    protected(&master,true)?;
    let source=read_toml(&master)?;
    let hash=stage_digest(&source);
    let cfg:Config=toml::from_str(&source)?;
    if !cfg.isolate_users||!cfg.public_tls||!cfg.tls||cfg.http_listen.map(|a|a.port())!=Some(80)||cfg.listen.port()!=443{
        return Err("scheduled ACME requires isolated public HTTP:80 and HTTPS:443".into())
    }
    if cfg.sites.len()>256{return Err("too many sites for ACME renewal pass".into())}
    // Prevalidate opt-ins and unique aliases/webroots before any CA operation.
    let mut aliases=std::collections::HashSet::new();
    let mut roots=std::collections::HashSet::new();
    let mut enrolled=Vec::new();
    let mut fallbacks=Vec::new();
    for site in &cfg.sites{
        if site.hosts.is_empty()||site.hosts.iter().any(|h|!handoff::valid_host(h)||!aliases.insert(h.to_ascii_lowercase())){
            return Err("invalid or overlapping master host allowlists".into())
        }
        if let Some(webroot)=site.acme_webroot.as_ref(){
            let dir=crate::acme_http01::challenge_dir(webroot)?;
            if !roots.insert(dir){return Err("ACME webroot must be unique per site".into())}
        }
        let policy=cfg.acme_renewal.effective(site.acme_renewal)?;
        validate_fallback_site(site,cfg.isolate_users,cfg.public_tls,cfg.listen,cfg.http_listen,site_endpoint(site,cfg.listen,cfg.tls,cfg.http_listen)?.1)?;
        if let Some(fallback)=site.acme_fallback.as_ref(){
            let mut hosts=site.hosts.iter().map(|h|h.to_ascii_lowercase()).collect::<Vec<_>>();
            hosts.sort();
            // The five-minute selector has no CA calls. It remains active
            // for opted-in sites even if automatic CA renewal is vetoed.
            if selection||plan||status||fallback.standby_certificate.is_none()&&policy.enabled{
                fallbacks.push(hosts[0].clone());
            }else if fallback.standby_certificate.is_none(){
                println!("TENSEKAI_TLS_STANDBY_DISABLED host={}",hosts[0]);
            }
        }
        if let Some(email)=site.acme_email.as_ref(){
            validate_acme_email(email)?;
            if site.acme_webroot.is_none()||site.runtime_id.is_none()||site.deploy.is_none()||
                !site_endpoint(site,cfg.listen,cfg.tls,cfg.http_listen)?.1||
                site.hosts.iter().any(|h|!dns_name(h)){
                return Err("scheduled ACME requires catalog-managed TLS site, hot deploy and ACME webroot".into())
            }
            let mut hosts=site.hosts.iter().map(|h|h.to_ascii_lowercase()).collect::<Vec<_>>();
            hosts.sort();
            if !selection{
                if policy.enabled||status{enrolled.push((hosts[0].clone(),email.clone()));}
                else{println!("TENSEKAI_ACME_RENEW_DISABLED host={}",hosts[0]);}
            }
        }
    }
    enrolled.sort_by(|a,b|a.0.cmp(&b.0));
    fallbacks.sort();
    let mut failures=0usize;
    let mut fallback_failures=0usize;
    for host in &fallbacks{
        if protected_digest(&master,true)?!=hash{return Err("ACME master changed during scheduled pass".into())}
        let mode=if plan||status{"--plan"}else if selection{"--apply"}else{"--prepare"};
        println!("TENSEKAI_TLS_FAILOVER_SITE host={host} mode={mode}");
        let a=[args[0].clone(),host.clone(),mode.to_owned()];
        if failover_tls(&a).is_err(){
            fallback_failures+=1;
            eprintln!("TENSEKAI_TLS_FAILOVER_SITE_FAILED host={host} mode={mode}");
            if !plan&&!status{crate::tls_notifications::emit(cfg.tls_notifications.as_ref(),host,if selection{"failover-failed"}else{"standby-failed"},None,None);}
        }
    }
    println!("TENSEKAI_TLS_FAILOVER_SUMMARY enrolled={} failed={fallback_failures} plan={plan} status={status} selection={selection}",fallbacks.len());
    if selection{
        if fallback_failures!=0{return Err("one or more failover sites failed; inspect accepted revision and logs".into())}
        return Ok(())
    }
    for (host,email) in &enrolled{
        if protected_digest(&master,true)?!=hash{return Err("ACME master changed during renewal pass".into())}
        println!("TENSEKAI_ACME_RENEW_SITE host={host}");
        // Each site validates accepted state and obtains its own issuance lock.
        // Explicitly use the native renewal path, never Certbot.
        let a=[args[0].clone(),host.clone(),email.clone(),if plan{"--plan".into()}else if status{"--status".into()}else{"--renew".into()}];
        if issue_tls(&a).is_err(){
            failures+=1;
            // Sanitized logs; no certificate contents or account credentials.
            eprintln!("TENSEKAI_ACME_RENEW_SITE_FAILED host={host}");
            if !plan&&!status{crate::tls_notifications::emit(cfg.tls_notifications.as_ref(),host,"renewal-failed",None,None);}
        }
    }
    println!("TENSEKAI_ACME_RENEW_SUMMARY enrolled={} failed={failures} plan={plan} status={status}",enrolled.len());
    if failures!=0||fallback_failures!=0{return Err("one or more ACME or standby preparation sites failed; inspect accepted revision and logs".into())}
    Ok(())
}
pub fn issue_tls(args:&[String])->Result<()>{
    use std::process::Stdio;
    if unsafe{libc::geteuid()}!=0||!(args.len()==3||args.len()==4){
        return Err("usage (root): tensekai tls issue MASTER_TOML HOST EMAIL [--plan|--status|--dry-run|--renew|--certbot|--certbot-dry-run]".into())
    }
    let mode=args.get(3).map(String::as_str).unwrap_or("");
    if !matches!(mode,""|"--plan"|"--status"|"--dry-run"|"--renew"|"--certbot"|"--certbot-dry-run"){return Err("invalid ACME issue mode".into())}
    let email=&args[2];
    validate_acme_email(email)?;
    let master=PathBuf::from(&args[0]);
    if !master.is_absolute()||std::fs::canonicalize(&master)?!=master{return Err("ACME master must be canonical absolute".into())}
    protected(&master,true)?;
    let master_text=read_toml(&master)?;
    let cfg:Config=toml::from_str(&master_text)?;
    if !cfg.isolate_users||!cfg.public_tls||!cfg.tls||
        cfg.http_listen.map(|a|a.port())!=Some(80)||cfg.listen.port()!=443{
        return Err("ACME issuance requires isolated dual public HTTP:80 and HTTPS:443".into())
    }
    let host=args[1].to_ascii_lowercase();
    if !dns_name(&host){return Err("ACME requires DNS hostname".into())}
    let mut matches=cfg.sites.iter().filter(|s|s.hosts.iter().any(|h|h.eq_ignore_ascii_case(&host)));
    let site=matches.next().ok_or("unknown ACME site")?;
    if matches.next().is_some()||site.runtime_id.is_none()||!site_endpoint(site,cfg.listen,cfg.tls,cfg.http_listen)?.1{
        return Err("ACME requires an unambiguous catalog-managed TLS site".into())
    }
    if site.acme_fallback.is_some(){return Err("manual-primary site requires dedicated failover management; ordinary ACME issue would replace primary".into())}
    let policy=cfg.acme_renewal.effective(site.acme_renewal)?;
    if mode=="--renew"&&!policy.enabled{println!("TENSEKAI_ACME_RENEW_DISABLED host={host}");return Ok(())}
    let webroot=site.acme_webroot.as_ref().ok_or("missing ACME webroot")?;
    let challenge_dir=crate::acme_http01::challenge_dir(webroot)?;
    let mut hosts=site.hosts.iter().map(|h|h.to_ascii_lowercase()).collect::<Vec<_>>();
    hosts.sort();
    if hosts.is_empty()||hosts.len()>100||hosts.iter().any(|h|!dns_name(h))||
        hosts.windows(2).any(|w|w[0]==w[1]){return Err("invalid ACME DNS allowlist".into())}
    // Reject overlap with another configured site even when requesting an alias.
    if cfg.sites.iter().filter(|s|s.hosts.iter().any(|h|hosts.iter().any(|a|a.eq_ignore_ascii_case(h)))).count()!=1{
        return Err("overlapping ACME site allowlists".into())
    }
    let deploy=site.deploy.as_ref().ok_or("ACME requires hot deploy")?;
    let marker=master.parent().ok_or("missing master parent")?.join(&deploy.marker);
    let dir=marker.parent().ok_or("missing deployment directory")?;
    observer::check_dir(dir)?;
    let state=dir.join(format!(".{}.last-good",local_name(&marker)?));
    let active=observer::revision(&state)?;
    if observer::revision(&marker)?!=active{return Err("deployment pending; restore accepted marker before ACME".into())}
    // Stable across aliases; hash avoids filesystem name length problems.
    let lineage=format!("tensekai-{}",stage_digest(&hosts.join(",")));
    println!("TENSEKAI_ACME_ISSUE_PLAN lineage={lineage} domains={}",hosts.join(","));
    if mode=="--plan"{println!("TENSEKAI_ACME_CLIENT native renewal_enabled={} strategy={:?} percent={}",policy.enabled,policy.strategy,policy.percent);return Ok(())}
    // Offline status never locks, writes, contacts the CA or changes revisions.
    // It describes the accepted marker, not a guarantee of live socket state.
    if mode=="--status"{
        let worker:toml::Value=toml::from_str(&read_toml(&active)?)?;
        let now=crate::acme_policy::now()?;
        let mut leaf_key="pending".to_owned();
        if let Some(tls)=worker.get("server").and_then(|s|s.get("tls")){
            let path=dir.join(tls.get("certificate").and_then(|v|v.as_str()).ok_or("missing active certificate")?);
            protected(&path,false)?;
            let leaf=crate::acme_policy::leaf(&path)?;
            let mut target=crate::acme_policy::fractional(leaf.start,leaf.end,policy.percent)?;
            let mut source="percent";
            if policy.strategy==crate::acme_policy::Strategy::Ari{
                if let Some(cached)=crate::acme_client::cached_ari(dir,&lineage,&leaf)?{target=cached;source="ari-cached";}
            }
            println!("TENSEKAI_ACME_STATUS host={host} enabled={} source={source} not_before={} expires={} remaining_seconds={} target={target}",policy.enabled,leaf.start,leaf.end,leaf.end.saturating_sub(now));
            leaf_key=leaf.digest;
        }else{
            println!("TENSEKAI_ACME_STATUS host={host} enabled={} certificate=pending",policy.enabled);
        }
        if let Some(r)=crate::acme_client::renewal_status(dir,&lineage,&leaf_key)?{
            println!("TENSEKAI_ACME_RETRY_STATUS host={host} attempts={} outcome={:?} next_retry={}",r.attempts,r.outcome,r.next_retry);
        }
        if let Some(until)=crate::acme_client::ca_retry_until(dir,&lineage,false)?{
            println!("TENSEKAI_ACME_CA_RETRY_STATUS host={host} until={until} deferred={}",until>now);
        }
        return Ok(())
    }
    let _issuance_lock=crate::acme_client::lock(&challenge_dir)?;
    // Recheck after acquiring the lock; no concurrent native or explicitly
    // selected Certbot issuance for this protected webroot.
    if observer::revision(&marker)?!=active||observer::revision(&state)?!=active||
        protected_digest(&master,true)?!=stage_digest(&master_text){return Err("ACME configuration changed before issuance".into())}
    let mut replaces=None;
    let mut attempt=None;
    let mut recovery=None;
    let mut recovered=None;
    if mode=="--renew"{
        let now=crate::acme_policy::now()?;
        let mut leaf_key="pending".to_owned();
        let worker:toml::Value=toml::from_str(&read_toml(&active)?)?;
        if let Some(tls)=worker.get("server").and_then(|s|s.get("tls")){
            let path=dir.join(tls.get("certificate").and_then(|v|v.as_str()).ok_or("missing active certificate")?);
            protected(&path,false)?;
            let leaf=crate::acme_policy::leaf(&path)?;
            leaf_key=leaf.digest.clone();
            if let Some(level)=crate::acme_policy::expiry_alert(now,leaf.end){
                eprintln!("TENSEKAI_ACME_ALERT host={host} level={level} expires={} remaining_seconds={}",leaf.end,leaf.end.saturating_sub(now));
                crate::tls_notifications::expiry(cfg.tls_notifications.as_ref(),&host,"active",level,&leaf);
            }
            let mut due=crate::acme_policy::fractional(leaf.start,leaf.end,policy.percent)?;
            let mut source="percent";
            if policy.strategy==crate::acme_policy::Strategy::Ari{
                if let Some(target)=crate::acme_client::ari(dir,&lineage,&leaf,now)?{
                    due=target;source="ari";replaces=leaf.id.clone();
                }
            }
            println!("TENSEKAI_ACME_RENEW_POLICY host={host} source={source} target={due} expires={}",leaf.end);
            if now<due{println!("TENSEKAI_ACME_RENEWAL_NOT_DUE host={host}");return Ok(())}
        }else{
            if !site.initial_tls{return Err("certificate-free revision is not an initial TLS site".into())}
            eprintln!("TENSEKAI_ACME_ALERT host={host} level=pending certificate=missing");
            crate::tls_notifications::emit(cfg.tls_notifications.as_ref(),&host,"certificate-pending",None,None);
        }
        if let Some(r)=crate::acme_client::renewal_status(dir,&lineage,&leaf_key)?{
            if now<r.next_retry{
                eprintln!("TENSEKAI_ACME_RETRY_DEFERRED host={host} attempts={} outcome={:?} next_retry={}",r.attempts,r.outcome,r.next_retry);
                return Ok(())
            }
        }
        recovery=Some(crate::acme_client::RecoveryScope{leaf:leaf_key.clone(),master_sha256:stage_digest(&master_text),source_sha256:protected_digest(&active,false)?});
        recovered=crate::acme_client::recover_issued(dir,&lineage,recovery.as_ref().ok_or("missing renewal recovery scope")?,now)?;
        if recovered.is_none(){
            if let Some(until)=crate::acme_client::ca_retry_until(dir,&lineage,false)?{
                if until>now{eprintln!("TENSEKAI_ACME_CA_RETRY_DEFERRED host={host} until={until}");return Ok(())}
            }
        }
        attempt=crate::acme_client::renewal_begin(dir,&lineage,&leaf_key,now)?;
        if attempt.is_none(){return Err("ACME renewal backoff changed unexpectedly".into())}
    }
    if !matches!(mode,"--certbot"|"--certbot-dry-run"){
        let result=(||->Result<()>{
            let staging=mode=="--dry-run";
            let source_hash=protected_digest(&active,false)?;
            let output=if let Some(material)=recovered{
                println!("TENSEKAI_ACME_RECOVER_ISSUED host={host}");
                Some(material)
            }else{
                crate::acme_client::issue(&challenge_dir,dir,&lineage,&hosts,email,staging,replaces,recovery.as_ref())?
            };
            let Some((cert,key))=output else{println!("TENSEKAI_ACME_DRY_RUN_OK no deployment");return Ok(())};
            if protected_digest(&master,true)?!=stage_digest(&master_text)||
                observer::revision(&state)?!=active||observer::revision(&marker)?!=active||protected_digest(&active,false)?!=source_hash{
                return Err("ACME configuration changed; certificate retained for manual reconciliation".into())
            }
            reconcile_tls_expected(&[args[0].clone(),host.clone(),cert.to_str().ok_or("invalid ACME certificate path")?.to_owned(),
                key.to_str().ok_or("invalid ACME key path")?.to_owned(),"/etc/ssl/certs/ca-certificates.crt".into()],
                Some((&active,&source_hash,&stage_digest(&master_text))))
    
        })();
        if let Some(r)=attempt{
            let successful=result.is_ok();
            let count=r.attempts;let next=r.next_retry;
            crate::acme_client::renewal_finish(dir,&lineage,r,successful)?;
            if successful{println!("TENSEKAI_ACME_PUBLICATION_REQUESTED host={host} attempts={count} next_retry={next}")}
            else{eprintln!("TENSEKAI_ACME_ALERT host={host} level=renewal-failed attempts={count} next_retry={next}")}
        }
        return result
    }
    // The external client and administrator-owned Certbot state remain trusted.
    // Fixed executable, explicit webroot plugin, no shell, no directory hooks.
    let client=std::fs::canonicalize("/usr/bin/certbot")?;
    protected(&client,false)?;
    let mut cmd=Command::new("/usr/bin/timeout");
    cmd.args(["--kill-after=10s","10m"]).arg(client)
        .args(["certonly","--config","/dev/null","--config-dir","/etc/letsencrypt",
            "--work-dir","/var/lib/letsencrypt","--logs-dir","/var/log/letsencrypt",
            "--webroot","--non-interactive","--agree-tos","--no-directory-hooks",
            "--keep-until-expiring","--email"]).arg(email)
        .arg("--cert-name").arg(&lineage).arg("--webroot-path").arg(webroot);
    if mode=="--certbot-dry-run"{
        cmd.args(["--dry-run","--server","https://acme-staging-v02.api.letsencrypt.org/directory"]);
    }else{
        cmd.args(["--server","https://acme-v02.api.letsencrypt.org/directory"]);
    }
    for h in &hosts{cmd.arg("-d").arg(h);}
    let status=cmd.env_clear().env("PATH","/usr/bin:/bin").env("HOME","/root")
        .env("LC_ALL","C").current_dir("/").stdin(Stdio::null()).status()?;
    if !status.success(){return Err("ACME Certbot issuance failed; no TLS revision requested".into())}
    if mode=="--certbot-dry-run"{println!("TENSEKAI_ACME_DRY_RUN_OK no deployment");return Ok(())}
    // Never deploy a staging certificate or publish after the master changed.
    if protected_digest(&master,true)?!=stage_digest(&master_text){
        return Err("ACME master changed; certificate retained for manual reconciliation".into())
    }
    let live=PathBuf::from("/etc/letsencrypt/live").join(&lineage);
    let fullchain=live.join("fullchain.pem");let key=live.join("privkey.pem");
    reconcile_tls(&[args[0].clone(),host,fullchain.to_str().ok_or("invalid ACME path")?.to_owned(),
        key.to_str().ok_or("invalid ACME path")?.to_owned(),"/etc/ssl/certs/ca-certificates.crt".into()])
}

// Trusted administrator certificate rotation, via existing generation handoff.
// No changes to TLS handshake or HTTP request processing.
pub fn rotate_tls(args:&[String])->Result<()>{
    rotate_tls_checked(args,false,None)
}
// Reconcile the current committed certificate with an external ACME client's
// completed issuance. Exit successfully without a deployment when unchanged.
fn validate_fallback_site(site:&Site,isolated:bool,public_tls:bool,listen:SocketAddr,http:Option<SocketAddr>,uses_tls:bool)->Result<()>{
    let Some(policy)=site.acme_fallback.as_ref()else{return Ok(())};
    policy.validate()?;
    validate_acme_email(&policy.email)?;
    if site.acme_email.is_some()||site.initial_tls||!isolated||!public_tls||!uses_tls||
        listen.port()!=443||http.map(|a|a.port())!=Some(80)||site.runtime_id.is_none()||site.deploy.is_none()||
        site.acme_webroot.is_none()||site.hosts.is_empty()||site.hosts.len()>100||site.hosts.iter().any(|h|!dns_name(h)){
        return Err("ACME fallback requires manual primary, isolated dual public TLS, catalog/deploy and ACME webroot; no acme_email or initial_tls".into())
    }
    // No CA calls and no mutable state at supervisor startup.
    tls_trusted(tls_strpath(&policy.primary_certificate)?,false,1024*1024)?;
    tls_trusted(tls_strpath(&policy.primary_private_key)?,true,65536)?;
    if let (Some(cert),Some(key))=(&policy.standby_certificate,&policy.standby_private_key){
        tls_trusted(tls_strpath(cert)?,false,1024*1024)?;
        tls_trusted(tls_strpath(key)?,true,65536)?;
    }
    if let Some(ca)=policy.trust_ca.as_ref(){tls_trusted(tls_strpath(ca)?,false,1024*1024)?;}
    Ok(())
}
pub fn failover_tls(args:&[String])->Result<()>{
    use crate::tls_failover::{choose,Choice};
    if unsafe{libc::geteuid()}!=0||!(args.len()==2||args.len()==3&&matches!(args[2].as_str(),"--plan"|"--apply"|"--prepare")){
        return Err("usage (root): tensekai tls failover MASTER_TOML HOST [--plan|--apply|--prepare]".into())
    }
    let apply=args.get(2).map(String::as_str)==Some("--apply");
    let prepare_native=args.get(2).map(String::as_str)==Some("--prepare");
    let master=tls_trusted(&args[0],true,1024*1024)?;
    let source=read_toml(&master)?;
    let master_hash=stage_digest(&source);
    let cfg:Config=toml::from_str(&source)?;
    let host=args[1].to_ascii_lowercase();
    let mut matches=cfg.sites.iter().filter(|s|s.hosts.iter().any(|h|h.eq_ignore_ascii_case(&host)));
    let site=matches.next().ok_or("unknown failover site")?;
    if matches.next().is_some(){return Err("ambiguous failover site".into())}
    let policy=site.acme_fallback.as_ref().ok_or("manual certificate failover not enabled")?;
    validate_fallback_site(site,cfg.isolate_users,cfg.public_tls,cfg.listen,cfg.http_listen,site_endpoint(site,cfg.listen,cfg.tls,cfg.http_listen)?.1)?;
    let mut hosts=site.hosts.iter().map(|h|h.to_ascii_lowercase()).collect::<Vec<_>>();
    hosts.sort();
    if hosts.windows(2).any(|w|w[0]==w[1])||
        cfg.sites.iter().filter(|s|s.hosts.iter().any(|h|hosts.iter().any(|a|a.eq_ignore_ascii_case(h)))).count()!=1{
        return Err("overlapping failover host allowlist".into())
    }
    let challenge=crate::acme_http01::challenge_dir(site.acme_webroot.as_ref().ok_or("missing ACME webroot")?)?;
    let _lock=if apply||prepare_native{Some(crate::acme_client::lock(&challenge)?)}else{None};
    let marker=master.parent().ok_or("missing master directory")?.join(&site.deploy.as_ref().ok_or("missing deployment")?.marker);
    let dir=marker.parent().ok_or("missing deployment directory")?;
    observer::check_dir(dir)?;
    let active=observer::revision(&dir.join(format!(".{}.last-good",local_name(&marker)?)))?;
    if observer::revision(&marker)?!=active{return Err("failover deployment pending; restore accepted marker first".into())}
    let source_hash=protected_digest(&active,false)?;
    let worker:toml::Value=toml::from_str(&read_toml(&active)?)?;
    let server=worker.get("server").ok_or("missing worker server")?;
    let mut worker_hosts=server.get("hosts").and_then(|v|v.as_array()).ok_or("missing worker hosts")?.iter()
        .map(|v|v.as_str().map(str::to_ascii_lowercase).ok_or("invalid worker host")).collect::<std::result::Result<Vec<_>,_>>()?;
    worker_hosts.sort();
    if worker_hosts!=hosts{return Err("failover worker allowlist mismatch".into())}
    let tls=server.get("tls").ok_or("manual primary requires active TLS configuration")?;
    let active_cert=dir.join(tls.get("certificate").and_then(|v|v.as_str()).ok_or("missing active certificate")?);
    let active_cert=tls_trusted(tls_strpath(&active_cert)?,false,1024*1024)?;
    let active_leaf=crate::acme_policy::leaf(&active_cert)?;
    let primary=crate::acme_policy::leaf(&policy.primary_certificate)?;
    let lineage=format!("tensekai-standby-{}",stage_digest(&hosts.join(",")));
    let explicit=policy.standby_certificate.is_some();
    let material=if explicit{
        Some((policy.standby_certificate.clone().ok_or("missing standby certificate")?,policy.standby_private_key.clone().ok_or("missing standby key")?))
    }else{crate::acme_client::standby_material(dir,&lineage)?};
    let standby=material.as_ref().map(|(cert,_)|crate::acme_policy::leaf(cert)).transpose()?;
    let now=crate::acme_policy::now()?;
    let ca=match policy.trust_ca.as_ref(){
        Some(path)=>path.clone(),
        None=>std::fs::canonicalize("/etc/ssl/certs/ca-certificates.crt")?,
    };
    tls_trusted(tls_strpath(&ca)?,false,1024*1024)?;
    // A configured private CA may authorize manual material, never native
    // Let's Encrypt material. Native standby always uses system trust.
    let standby_ca=if explicit{ca.clone()}else{std::fs::canonicalize("/etc/ssl/certs/ca-certificates.crt")?};
    tls_trusted(tls_strpath(&standby_ca)?,false,1024*1024)?;
    if standby.as_ref().is_some_and(|s|s.digest==primary.digest){return Err("primary and standby must be distinct certificates".into())}
    let active_primary=active_leaf.digest==primary.digest;
    let active_standby=standby.as_ref().is_some_and(|s|s.digest==active_leaf.digest);
    let active_previous=!active_primary&&!active_standby&&!explicit&&standby.is_some()&&
        crate::acme_client::previous_standby(dir,&lineage,&active_leaf.digest)?;
    if !active_primary&&!active_standby&&!active_previous{return Err("active leaf is neither configured primary nor standby; administrator reconciliation required".into())}
    if apply{
        if let Some(level)=crate::acme_policy::expiry_alert(now,active_leaf.end){
            crate::tls_notifications::expiry(cfg.tls_notifications.as_ref(),&host,"active",level,&active_leaf);
        }
    }
    let primary_usable=primary.start<=now&&primary.end>now.saturating_add(policy.margin_seconds());
    let standby_usable=standby.as_ref().is_some_and(|s|s.start<=now&&s.end>now.saturating_add(300));
    let choice=crate::tls_failover::refresh_choice(choose(active_primary,primary_usable,standby_usable,policy.auto_restore),active_previous);
    let prepare=primary.end<=now.saturating_add(policy.prepare_seconds());
    if prepare_native{
        if explicit{return Err("native preparation requires omitted administrator standby paths".into())}
        let effective=cfg.acme_renewal.effective(site.acme_renewal)?;
        if !effective.enabled{println!("TENSEKAI_TLS_STANDBY_DISABLED host={host}");return Ok(())}
        let mut replaces=None;
        let retry_leaf=if let Some(leaf)=standby.as_ref(){
            if leaf.start>now{return Err("native standby not yet valid".into())}
            // Validate a still-usable existing standby before proceeding.
            // Expired material can be renewed without requiring it to pass
            // current-time trust checks; it can never be activated.
            if standby_usable{
                let (cert,key)=material.as_ref().ok_or("missing native standby pair")?;
                tls_check(cert,key,&standby_ca,&hosts)?;
            }
            if let Some(level)=crate::acme_policy::expiry_alert(now,leaf.end){
                eprintln!("TENSEKAI_TLS_STANDBY_ALERT host={host} level={level} expires={}",leaf.end);
                crate::tls_notifications::expiry(cfg.tls_notifications.as_ref(),&host,"standby",level,leaf);
            }
            let mut due=crate::acme_policy::fractional(leaf.start,leaf.end,effective.percent)?;
            let mut schedule="percent";
            if effective.strategy==crate::acme_policy::Strategy::Ari{
                if let Some(target)=crate::acme_client::ari(dir,&lineage,leaf,now)?{
                    due=target;schedule="ari";replaces=leaf.id.clone();
                }
            }
            println!("TENSEKAI_TLS_STANDBY_RENEW_POLICY host={host} source={schedule} target={due} expires={}",leaf.end);
            if standby_usable&&now<due{
                println!("TENSEKAI_TLS_STANDBY_READY host={host} expires={}",leaf.end);
                return Ok(())
            }
            leaf.digest.clone()
        }else{
            if !prepare{println!("TENSEKAI_TLS_STANDBY_NOT_DUE host={host}");return Ok(())}
            if !active_primary{return Err("first standby preparation requires accepted manual primary".into())}
            primary.digest.clone()
        };
        let scope=crate::acme_client::RecoveryScope{leaf:retry_leaf.clone(),master_sha256:master_hash.clone(),source_sha256:source_hash.clone()};
        let recovered=crate::acme_client::recover_issued(dir,&lineage,&scope,now)?;
        if recovered.is_none(){
            if let Some(until)=crate::acme_client::ca_retry_until(dir,&lineage,false)?{
                if until>now{eprintln!("TENSEKAI_TLS_STANDBY_CA_DEFERRED host={host} until={until}");return Ok(())}
            }
        }
        let Some(attempt)=crate::acme_client::renewal_begin(dir,&lineage,&retry_leaf,now)?else{
            println!("TENSEKAI_TLS_STANDBY_RETRY_DEFERRED host={host}");return Ok(())
        };
        let result=(||->Result<()>{
            let (cert,key)=if let Some(pair)=recovered{pair}else{
                crate::acme_client::issue(&challenge,dir,&lineage,&hosts,&policy.email,false,replaces,Some(&scope))?
                    .ok_or("native standby issuance returned no production material")?
            };
            tls_check(&cert,&key,&standby_ca,&hosts)?;
            let issued_leaf=crate::acme_policy::leaf(&cert)?;
            if issued_leaf.digest==primary.digest{return Err("standby matches manual primary".into())}
            if standby.as_ref().is_some_and(|old|issued_leaf.digest==old.digest||issued_leaf.end<=old.end){
                return Err("standby renewal must extend previous expiration".into())
            }
            if protected_digest(&master,true)?!=master_hash||protected_digest(&active,false)?!=source_hash||
                observer::revision(&marker)?!=active||observer::revision(&dir.join(format!(".{}.last-good",local_name(&marker)?)))?!=active{
                return Err("failover source changed before standby commit".into())
            }
            crate::acme_client::commit_standby(dir,&lineage,&cert,&key)?;
            println!("TENSEKAI_TLS_STANDBY_READY host={host} expires={}",crate::acme_policy::leaf(&cert)?.end);
            Ok(())
        })();
        crate::acme_client::renewal_finish(dir,&lineage,attempt,result.is_ok())?;
        return result
    }
    println!("TENSEKAI_TLS_FAILOVER_STATUS host={host} active={} primary_expires={} standby_expires={} prepare_due={prepare} action={} apply={apply}",
        if active_primary{"primary"}else if active_previous{"previous-standby"}else{"standby"},primary.end,standby.as_ref().map_or(0,|s|s.end),choice.name());
    // Preflight any currently usable candidate with the same strict
    // validator as rotation. Invalid standby never displaces a primary.
    if standby_usable{
        let (cert,key)=material.as_ref().ok_or("missing standby pair")?;
        tls_check(cert,key,&standby_ca,&hosts)?;
    }
    if primary_usable{tls_check(&policy.primary_certificate,&policy.primary_private_key,&ca,&hosts)?;}
    let (cert,key,selected_ca)=match choice{
        Choice::KeepPrimary|Choice::KeepStandby=>return Ok(()),
        Choice::Unavailable=>{
            eprintln!("TENSEKAI_TLS_FAILOVER_ALERT host={host} level=unavailable");
            if apply{crate::tls_notifications::emit(cfg.tls_notifications.as_ref(),&host,"failover-unavailable",None,None);}
            return Err("no eligible failover certificate; existing accepted revision unchanged".into())
        },
        Choice::ActivateStandby|Choice::RefreshStandby=>{
            let (cert,key)=material.as_ref().ok_or("missing standby pair")?;
            (cert,key,&standby_ca)
        },
        Choice::RestorePrimary=>(&policy.primary_certificate,&policy.primary_private_key,&ca),
    };
    if !apply{return Ok(())}
    if protected_digest(&master,true)?!=master_hash||protected_digest(&active,false)?!=source_hash{return Err("failover configuration changed before publication".into())}
    let stamp=std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH)?.as_nanos();
    let revision=format!("tls-failover-{}-{stamp}.toml",std::process::id());
    // Switching lineages intentionally does not require a longer expiration
    // than the active leaf. All normal trust and publication checks apply.
    rotate_tls_checked(&[args[0].clone(),host.clone(),tls_strpath(cert)?.to_owned(),tls_strpath(key)?.to_owned(),tls_strpath(selected_ca)?.to_owned(),revision],
        false,Some((&active,&source_hash,&master_hash)))?;
    println!("TENSEKAI_TLS_FAILOVER_PUBLICATION_REQUESTED host={host} action={}",choice.name());
    crate::tls_notifications::emit(cfg.tls_notifications.as_ref(),&host,"failover-publication-requested",Some(choice.name()),None);
    Ok(())
}

pub fn reconcile_tls(args:&[String])->Result<()>{reconcile_tls_expected(args,None)}
fn reconcile_tls_expected(args:&[String],expected:Option<(&Path,&str,&str)>)->Result<()>{
    if unsafe{libc::geteuid()}!=0||args.len()!=5{
        return Err("usage (root): tensekai tls reconcile MASTER_TOML HOST FULLCHAIN_PEM PRIVATE_KEY_PEM TRUST_CA_PEM".into())
    }
    let mut resolved=args.to_vec();
    // Certbot's live paths are symlinks into its archive. Only the final
    // canonical administrator-owned files may pass the normal rotation checks.
    for p in &mut resolved[2..5]{
        if !Path::new(p).is_absolute(){return Err("TLS inputs must be absolute".into())}
        *p=std::fs::canonicalize(&*p)?.to_str().ok_or("invalid TLS path")?.to_owned();
    }
    let stamp=std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH)?.as_nanos();
    resolved.push(format!("tls-renew-{}-{stamp}.toml",std::process::id()));
    rotate_tls_checked(&resolved,true,expected)
}
fn tls_trusted(s:&str,private:bool,limit:u64)->Result<PathBuf>{
    use std::fs;
    let p=PathBuf::from(s);
    if !p.is_absolute()||fs::canonicalize(&p)?!=p{return Err("TLS inputs must be canonical absolute paths".into())}
    protected(&p,private)?;
    let m=fs::metadata(&p)?;
    if m.len()==0||m.len()>limit{return Err("TLS input size invalid".into())}
    Ok(p)
}
// Only administrator-provided bounded PEM inputs; do not use PATH or
// inherit provider configuration. A failed validation never publishes.
fn tls_openssl(args:&[&str])->Result<Vec<u8>>{
    use std::process::Stdio;
    let out=Command::new("/usr/bin/timeout").args(["--kill-after=1s","10s","/usr/bin/openssl"])
        .args(args).env_clear().env("LC_ALL","C").env("OPENSSL_CONF","/dev/null")
        .current_dir("/").stdin(Stdio::null()).output()?;
    if !out.status.success()||out.stdout.len()>131072||out.stderr.len()>131072{
        return Err("TLS certificate validation failed".into())
    }
    Ok(out.stdout)
}
fn tls_strpath(p:&Path)->Result<&str>{p.to_str().ok_or_else(||"invalid TLS path".into())}
fn tls_check(cert:&Path,key:&Path,ca:&Path,hosts:&[String])->Result<()>{
    let (cert,key,ca)=(tls_strpath(cert)?,tls_strpath(key)?,tls_strpath(ca)?);
    // Reject expired or nearly expired certificates, encrypted keys,
    // mismatched key pairs, invalid chain and uncovered host aliases.
    tls_openssl(&["x509","-in",cert,"-noout","-checkend","300"])?;
    let public=tls_openssl(&["x509","-in",cert,"-pubkey","-noout"])?;
    let key_public=tls_openssl(&["pkey","-in",key,"-passin","pass:","-pubout"])?;
    if public!=key_public{return Err("TLS certificate and key mismatch".into())}
    for host in hosts{
        tls_openssl(&["verify","-purpose","sslserver","-verify_hostname",host,
            "-CAfile",ca,"-no-CApath","-no-CAstore","-untrusted",cert,cert])?;
    }
    Ok(())
}

fn rotate_tls_checked(args:&[String],renewal:bool,expected:Option<(&Path,&str,&str)>)->Result<()>{
    use std::{fs::{self,File,OpenOptions},io::Write,os::unix::fs::OpenOptionsExt};
    if unsafe{libc::geteuid()}!=0||args.len()!=6{
        return Err("usage (root): tensekai tls rotate MASTER_TOML HOST FULLCHAIN_PEM PRIVATE_KEY_PEM TRUST_CA_PEM NEW_REVISION.toml".into())
    }
    fn create(path:&Path,data:&[u8],gid:u32)->Result<()>{
        let mut file=OpenOptions::new().write(true).create_new(true).mode(0o600)
            .custom_flags(libc::O_NOFOLLOW).open(path)?;
        file.write_all(data)?;
        if unsafe{libc::fchown(file.as_raw_fd(),0,gid)}!=0||unsafe{libc::fchmod(file.as_raw_fd(),0o640)}!=0{return Err(io::Error::last_os_error().into())}
        file.sync_all()?;Ok(())
    }
    let master=tls_trusted(&args[0],true,1024*1024)?;
    let master_text=read_toml(&master)?;
    let cfg:Config=toml::from_str(&master_text)?;
    if !cfg.isolate_users||!cfg.tls{return Err("TLS rotation requires isolated TLS-enabled master".into())}
    let base=master.parent().ok_or("missing master directory")?;
    let host=args[1].to_ascii_lowercase();
    let mut matches=cfg.sites.iter().filter(|s|s.hosts.iter().any(|h|h.eq_ignore_ascii_case(&host)));
    let site=matches.next().ok_or("unknown TLS site")?;
    if !site_endpoint(site,cfg.listen,cfg.tls,cfg.http_listen)?.1{return Err("site does not use TLS".into())}
    if matches.next().is_some()||site.runtime_id.is_none(){return Err("TLS rotation requires unambiguous catalog-managed site".into())}
    let gid=site.gid.ok_or("missing site group")?;
    if gid<1000||gid==65534||gid==u32::MAX{return Err("invalid TLS site group".into())}
    let deploy=site.deploy.as_ref().ok_or("TLS rotation requires hot deploy")?;
    let marker=base.join(&deploy.marker);
    let dir=marker.parent().ok_or("missing deploy directory")?;
    if fs::canonicalize(dir)?!=dir{return Err("deploy directory must be canonical".into())}
    observer::check_dir(dir)?;
    let marker_name=local_name(&marker)?;
    if marker_name.is_empty()||marker_name.len()>128||marker_name.starts_with('.')||
        !marker_name.bytes().all(|b|b.is_ascii_alphanumeric()||matches!(b,b'-'|b'_'|b'.')){
        return Err("invalid TLS deployment marker".into())
    }
    let lock=OpenOptions::new().read(true).write(true).create(true).mode(0o600)
        .custom_flags(libc::O_NOFOLLOW|libc::O_NONBLOCK).open(dir.join(format!(".{marker_name}.publish-lock")))?;
    let m=lock.metadata()?;
    if !m.is_file()||m.uid()!=0||m.mode()&0o077!=0||m.nlink()!=1{return Err("invalid deployment publication lock".into())}
    if unsafe{libc::flock(lock.as_raw_fd(),libc::LOCK_EX|libc::LOCK_NB)}!=0{return Err("deploy publication busy".into())}
    let state=dir.join(format!(".{marker_name}.last-good"));
    let active=observer::revision(&state)?;
    if observer::revision(&marker)?!=active{return Err("deploy publication pending or rejected; restore accepted marker first".into())}
    let source_hash=protected_digest(&active,false)?;
    if let Some((revision,hash,master_hash))=expected{
        if active!=revision||source_hash!=hash||stage_digest(&master_text)!=master_hash{return Err("ACME expected source changed before publication lock".into())}
    }
    // Master configuration defines the immutable allowlist; normalize it just
    // as serve() does, including aliases.
    let mut hosts=site.hosts.iter().map(|h|h.to_ascii_lowercase()).collect::<Vec<_>>();
    hosts.sort();
    if hosts.is_empty()||hosts.iter().any(|h|!handoff::valid_host(h)){return Err("invalid TLS site host".into())}
    let mut worker:toml::Value=toml::from_str(&read_toml(&active)?)?;
    let server=worker.get_mut("server").and_then(toml::Value::as_table_mut).ok_or("missing server config")?;
    let mut worker_hosts=server.get("hosts").and_then(|v|v.as_array()).ok_or("missing worker hosts")?.iter()
        .map(|v|v.as_str().map(str::to_ascii_lowercase).ok_or("invalid worker host")).collect::<std::result::Result<Vec<_>,_>>()?;
    worker_hosts.sort();
    if hosts!=worker_hosts{return Err("TLS worker host allowlist mismatch".into())}
    let first=!server.contains_key("tls");
    if first{
        if !site.initial_tls{return Err("missing worker TLS config".into())}
        let address:SocketAddr=server.get("listen").and_then(|v|v.as_str()).ok_or("missing worker listen")?.parse()?;
        if address!=cfg.listen{return Err("initial TLS worker must use primary endpoint in configuration".into())}
        crate::acme_http01::challenge_dir(site.acme_webroot.as_ref().ok_or("missing ACME webroot")?)?;
        server.insert("tls".into(),toml::Value::Table(toml::map::Map::new()));
    }
    let tls=server.get_mut("tls").and_then(toml::Value::as_table_mut).ok_or("invalid worker TLS config")?;
    let cert=tls_trusted(&args[2],false,1024*1024)?;
    let key=tls_trusted(&args[3],true,65536)?;
    let ca=tls_trusted(&args[4],false,1024*1024)?;
    // A successful ACME client exit does not imply issuance. Compare the
    // leaf certificate, not its PEM formatting, and never downgrade expiry.
    // This comparison is inside the same site publication lock as rotation.
    if renewal&&!first{
        let current_path=dir.join(tls.get("certificate").and_then(|v|v.as_str()).ok_or("missing current TLS certificate")?);
        let current=tls_trusted(tls_strpath(&current_path)?,false,1024*1024)?;
        let old_der=tls_openssl(&["x509","-in",tls_strpath(&current)?,"-outform","DER"])?;
        let new_der=tls_openssl(&["x509","-in",tls_strpath(&cert)?,"-outform","DER"])?;
        // Validate the supplied key and trust even for an unchanged leaf.
        tls_check(&cert,&key,&ca,&hosts)?;
        if old_der==new_der{
            println!("TENSEKAI_TLS_RENEWAL_UNCHANGED host={host}");
            return Ok(())
        }
        fn expiry(p:&Path)->Result<String>{
            let out=tls_openssl(&["x509","-in",tls_strpath(p)?,"-noout","-enddate","-dateopt","iso_8601"])?;
            let s=std::str::from_utf8(&out)?.trim().strip_prefix("notAfter=").ok_or("invalid certificate expiration")?;
            // OpenSSL ISO output is UTC and lexicographically chronological.
            let b=s.as_bytes();
            if b.len()!=20||b[4]!=b'-'||b[7]!=b'-'||b[10]!=b' '||b[13]!=b':'||b[16]!=b':'||b[19]!=b'Z'||
                b.iter().enumerate().any(|(i,x)|![4,7,10,13,16,19].contains(&i)&&!x.is_ascii_digit()){
                return Err("unexpected certificate expiration format".into())
            }
            Ok(s.to_owned())
        }
        if expiry(&cert)?<=expiry(&current)?{return Err("renewed certificate must extend active expiration".into())}
    }
    let name=&args[5];
    receipt_name(name)?;
    let dest=dir.join(name);
    let stem=name.trim_end_matches(".toml");
    let cert_dest=dir.join(format!("{stem}.fullchain.pem"));
    let key_dest=dir.join(format!("{stem}.key.pem"));
    for p in [&dest,&cert_dest,&key_dest]{
        match fs::symlink_metadata(p){Err(e) if e.kind()==io::ErrorKind::NotFound=>{},Ok(_)=>return Err("TLS revision destination already exists".into()),Err(e)=>return Err(e.into())}
    }
    tls_check(&cert,&key,&ca,&hosts)?;
    // Copy rather than symlink: old generations and rollback retain their
    // original certificate and key. Never replace a prior revision.
    create(&cert_dest,&fs::read(&cert)?,gid)?;
    create(&key_dest,&fs::read(&key)?,gid)?;
    tls_check(&cert_dest,&key_dest,&ca,&hosts)?;
    tls.insert("certificate".into(),toml::Value::String(tls_strpath(&cert_dest)?.to_owned()));
    tls.insert("private_key".into(),toml::Value::String(tls_strpath(&key_dest)?.to_owned()));
    create(&dest,toml::to_string(&worker)?.as_bytes(),gid)?;
    File::open(dir)?.sync_all()?;
    let unchanged=||->Result<()>{
        if observer::revision(&marker)?!=active||observer::revision(&state)?!=active||
            protected_digest(&active,false)?!=source_hash||protected_digest(&master,true)?!=stage_digest(&master_text){
            return Err("source changed during TLS rotation".into())
        }
        Ok(())
    };
    unchanged()?;
    let tmp=dir.join(format!(".{marker_name}.tls-{}",std::process::id()));
    let mut out=OpenOptions::new().write(true).create_new(true).mode(0o600).custom_flags(libc::O_NOFOLLOW).open(&tmp)?;
    let result=(||->Result<()>{writeln!(out,"{name}")?;out.sync_all()?;unchanged()?;fs::rename(&tmp,&marker)?;Ok(())})();
    drop(out);
    if result.is_err(){let _=fs::remove_file(&tmp);return result}
    if let Err(e)=File::open(dir).and_then(|d|d.sync_all()){eprintln!("TENSEKAI_TLS_ROTATION_DURABILITY_WARNING: {e}")}
    println!("TENSEKAI_TLS_ROTATION_REQUESTED revision={name}");
    Ok(())
}

fn validate_worker(site:&Site,config:&Path,master_listen:SocketAddr,tls:bool)->Result<()>{
    if site.uid.is_some(){
        protected(config,false)?;
        let m=std::fs::metadata(config)?;
        if Some(m.gid())!=site.gid||m.mode()&0o007!=0{return Err("worker config must be private to site group".into())}
    }
        let worker:toml::Value=toml::from_str(&read_toml(config)?)?;
        if site.deploy.as_ref().is_some_and(|d|d.require_k128){
            let protected_loopback=master_listen.ip().is_loopback()&&!site.public_tls&&!site.public_http;
            // Public K128 stays behind the authenticated Kami handoff. The
            // public parent cannot become ready until its single private
            // registered snapshot child has prewarmed every context.
            let protected_public=(site.public_tls||site.public_http)&&site.runtime_id.is_some()&&
                site.limits.is_some()&&site.restart_snapshot&&site.validate_portable_ini&&
                worker.get("server").and_then(|s|s.get("http3")).is_none();
            if site.uid.is_none()||site.gid.is_none()||!(protected_loopback||protected_public){
                return Err("K128 managed deployment requires isolated acknowledged loopback or qualified catalog-managed public handoff".into())
            }
            crate::immutable_release::validate(config,&worker)?;
        }
        if site.uid.is_some(){
            let ini=worker.get("php").and_then(|p|p.get("ini")).and_then(|v|v.as_str()).unwrap_or("php.ini");
            let ini=config.parent().ok_or("missing worker config directory")?.join(ini);
            // PHP configuration is administrator-controlled, not tenant code.
            // The runtime independently requires it for every PHP entrypoint.
            // Missing ini is permitted here only for static-only configurations.
            match std::fs::symlink_metadata(&ini){
                Ok(_)=>{protected(&ini,false)?;},
                Err(e) if e.kind()==io::ErrorKind::NotFound=>{},
                Err(e)=>return Err(e.into()),
            }
        }
        if site.uid.is_some(){
            if let Some(routes)=worker.get("proxy").and_then(|p|p.get("routes")).and_then(|v|v.as_array()){
                for route in routes{
                    let endpoints=route.get("upstreams").and_then(|v|v.as_array()).into_iter().flatten();
                    for endpoint in std::iter::once(route).chain(endpoints){
                        if let Some(ca)=endpoint.get("ca_file").and_then(|v|v.as_str()){
                            let path=config.parent().ok_or("missing worker config directory")?.join(ca);
                            protected(&path,false)?;
                        }
                    }
                }
            }
        }
        let server=worker.get("server").ok_or("worker server required")?;
        let listen:SocketAddr=server.get("listen").and_then(|v|v.as_str()).ok_or("worker listen required")?.parse()?;
        let has_tls=server.get("tls").is_some();
        if listen!=master_listen||(has_tls!=tls&&!(tls&&!has_tls&&site.initial_tls&&site.transport.as_deref()==Some("both")&&site.acme_webroot.is_some())){return Err("worker must share master address and TLS mode".into())}
        if site.uid.is_some(){
            if let Some(t)=server.get("tls"){
                for field in ["certificate","private_key"]{
                    let path=config.parent().ok_or("missing worker config directory")?.join(t.get(field).and_then(|v|v.as_str()).ok_or("missing TLS file")?);
                    protected(&path,false)?;
                    if field=="private_key"{
                        let m=std::fs::metadata(&path)?;
                        if Some(m.gid())!=site.gid||m.mode()&0o007!=0||m.mode()&0o040==0{return Err("TLS private key must be protected and readable only by site group".into())}
                    }
                }
            }
        }
        let mut hosts=server.get("hosts").and_then(|v|v.as_array()).ok_or("worker hosts required")?.iter().map(|v|v.as_str().map(str::to_ascii_lowercase).ok_or("invalid worker host")).collect::<std::result::Result<Vec<_>,_>>()?;
        hosts.sort();
        if hosts!=site.hosts{return Err("worker/master host allowlist mismatch".into())}

    Ok(())
}
fn deploy_source(m:&mut Managed,catalog:&Catalog,stop:&AtomicBool,listen:SocketAddr,tls:bool)->Result<bool>{
    let old=m.site.config.clone();
    let Some(mut candidate)=m.source.as_mut().ok_or("missing source observer")?.prepare(&old)? else{return Ok(false)};
    if stop.load(Ordering::Acquire){return Err("shutdown requested".into())}
    validate_worker(&m.site,&candidate.config,listen,tls)?;
    let lock=match m.watch.as_ref().ok_or("missing deploy observer")?.source_lock(){
        Ok(lock)=>lock,
        Err(e) if e.kind()==io::ErrorKind::WouldBlock=>{
            m.source.as_mut().expect("source observer").retry();
            return Err(io::Error::from(io::ErrorKind::Interrupted).into())
        },
        Err(e)=>return Err(e.into()),
    };
    m.watch.as_mut().expect("deployment observer").publish_source(&lock,&old,&candidate.config)?;
    match deploy(m,candidate.config.clone(),catalog,stop,listen,tls){
        Ok(())=>{
            m.source.as_mut().expect("source observer").activated(candidate);
            Ok(true)
        }
        Err(e)=>{
            // Keep last-good routing. Restore only our own desired marker;
            // never overwrite an intervening administrative publication.
            if let Err(restore)=m.watch.as_mut().expect("deploy observer").publish_source(&lock,&candidate.config,&old){
                candidate.retain();
                eprintln!("TENSEKAI_SOURCE_MARKER_RESTORE_FAILED: {restore}");
            }
            Err(e)
        }
    }
}
fn deploy(m:&mut Managed,next:PathBuf,catalog:&Catalog,stop:&AtomicBool,listen:SocketAddr,tls:bool)->Result<()>{
    validate_worker(&m.site,&next,listen,tls)?;
    if m.site.initial_tls&&worker_has_tls(&m.site.config)?&&!worker_has_tls(&next)?{return Err("cannot downgrade activated TLS to initial pending mode".into())}
    let (_,version,_)=resolve_runtime(&m.site,&next,catalog)?;
    let d=m.site.deploy.as_ref().ok_or("missing deploy config")?;
    let parent=m.group.as_ref().ok_or("missing site cgroup")?;
    m.sequence=m.sequence.checked_add(1).ok_or("generation overflow")?;
    let leaf=parent.generation(m.sequence,d.generation_memory_mib,d.generation_pids_max)?;
    let (mut child,channel,quic,owner_input)=launch(&m.site,&next,catalog,stop,Some(&leaf),m.downloads.as_ref())?;
    if stop.load(Ordering::Acquire)||!matches!(child.try_wait(),Ok(None)){terminate(&mut child);return Err("candidate exited or shutdown".into())}
    let pid=child.id();
    // Acquire the route write lock before committing durable state. If the
    // lock is poisoned, the last-good record must not name an unroutable candidate.
    {
        let mut slot=match m.slot.write(){Ok(s)=>s,Err(_)=>{terminate(&mut child);return Err("route lock poisoned".into())}};
        if m.child.is_none()||slot.is_none(){terminate(&mut child);return Err("previous worker unavailable".into())}
        if let Some(w)=m.watch.as_ref(){
            if let Err(e)=w.commit(&next){terminate(&mut child);return Err(e.into())}
        }
        *slot=Some(channel);
    }
    if let Some(q)=&quic{q.publish();}else if let Some(relay)=&m.site.quic_relay{relay.deactivate(m.site.quic_site);}
    let old_quic=std::mem::replace(&mut m.quic,quic);
    let old=m.child.replace(child).ok_or("missing previous worker")?;
    m.owner_input=owner_input;
    let old_group=m.generation.replace(leaf);
    m.site.config=next;
    m.started=Instant::now();m.attempts=0;
    unsafe{libc::kill(old.id() as i32,libc::SIGTERM);}
    let drain_seconds=if d.require_k128{60}else{10};
    m.retired=Some(Retired{child:old,group:old_group,deadline:Instant::now()+Duration::from_secs(drain_seconds),_quic:old_quic});
    println!("TENSEKAI_DEPLOY_ACTIVATED host={} pid={pid} generation={} php={}",m.site.hosts[0],m.sequence,version.as_deref().unwrap_or("unregistered"));
    Ok(())
}

/* Trusted administrator import: never dlopen a module as root. The selected
 * unprivileged satellite checks PHP/ZTS ABI and loaded identity on activation.
 * All catalog publishers must serialize on the same lock.
 */
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ExtensionPackage {
    schema: u32,
    runtime_id: String,
    php_version: String,
    module: String,
    version: String,
    sha256: String,
    #[serde(default)]
    requires: Vec<String>,
}

// A local, administrator-staged package is exactly manifest.toml + module.so.
// The manifest digest must arrive via a separately trusted channel.
pub fn install_extension_package(args: &[String]) -> Result<()> {
    use sha2::{Digest, Sha256};
    use std::{fs::OpenOptions, io::Read, os::unix::fs::OpenOptionsExt};
    if unsafe { libc::geteuid() } != 0 {
        return Err("extension package install requires root administrator".into());
    }
    if args.len() != 4 {
        return Err("usage: tensekai-kami extension-install MASTER_TOML MANIFEST STORE_DIR MANIFEST_SHA256".into());
    }
    let manifest = Path::new(&args[1]);
    if !manifest.is_absolute() || manifest.file_name().and_then(|s| s.to_str()) != Some("manifest.toml") {
        return Err("package manifest must be an absolute manifest.toml path".into());
    }
    protected(manifest, false)?;
    if std::fs::canonicalize(manifest)? != manifest {
        return Err("package manifest path must be canonical".into());
    }
    let mut input = OpenOptions::new().read(true)
        .custom_flags(libc::O_NOFOLLOW | libc::O_NONBLOCK).open(manifest)?;
    let m = input.metadata()?;
    const LIMIT: u64 = 64 * 1024;
    if !m.is_file() || m.uid() != 0 || m.mode() & 0o022 != 0 || m.len() > LIMIT {
        return Err("invalid extension package manifest".into());
    }
    let mut bytes = Vec::new();
    (&mut input).take(LIMIT + 1).read_to_end(&mut bytes)?;
    if bytes.len() as u64 > LIMIT {
        return Err("extension package manifest too large".into());
    }
    if format!("{:x}", Sha256::digest(&bytes)) != args[3] {
        return Err("extension package manifest checksum mismatch".into());
    }
    let package: ExtensionPackage = toml::from_str(std::str::from_utf8(&bytes)?)?;
    if package.schema != 1 || package.requires.len() > 128 {
        return Err("unsupported extension package schema or dependency count".into());
    }
    let artifact = manifest.with_file_name("module.so");
    let source = artifact.to_str().ok_or("invalid package artifact path")?;
    let mut import_args = vec![args[0].clone(), package.runtime_id, package.module,
        package.version, source.to_owned(), args[2].clone(), package.sha256];
    import_args.extend(package.requires);
    import_extension_checked(&import_args, Some(&package.php_version))
}

pub fn import_extension(args:&[String])->Result<()>{
    import_extension_checked(args, None)
}

fn import_extension_checked(args:&[String], expected_php:Option<&str>)->Result<()>{
    use std::{fs::{self,File,OpenOptions},io::{Read,Write},os::unix::fs::OpenOptionsExt};
    use sha2::{Digest,Sha256};
    if unsafe{libc::geteuid()}!=0{return Err("extension import requires root administrator".into())}
    if !(7..=135).contains(&args.len()){return Err("usage: tensekai-kami extension-import MASTER_TOML RUNTIME_ID MODULE VERSION SOURCE_SO STORE_DIR SHA256 [DEPENDENCY ...]".into())}
    let (master,id,name,version,source,store,digest)=(&args[0],&args[1],&args[2],&args[3],&args[4],&args[5],&args[6]);
    if !safe_module_name(name)||!safe_module_version(version)||digest.len()!=64||!digest.bytes().all(|b|b.is_ascii_digit()||matches!(b,b'a'..=b'f')){return Err("invalid extension import metadata".into())}
    let master=Path::new(master);
    if !master.is_absolute(){return Err("master config must be absolute".into())}
    protected(master,true)?;
    let base=master.parent().ok_or("missing master directory")?;
    let cfg:Config=toml::from_str(&read_toml(master)?)?;
    if !cfg.isolate_users{return Err("extension import requires isolated hosting".into())}
    let marker=base.join(cfg.catalog_marker.ok_or("live catalog marker required")?);
    let dir=marker.parent().ok_or("missing catalog directory")?;
    observer::check_dir(dir)?;
    let marker_name=marker.file_name().and_then(|n|n.to_str()).ok_or("invalid catalog marker name")?;
    if marker_name.is_empty()||marker_name.len()>128||marker_name.starts_with('.')||!marker_name.bytes().all(|b|b.is_ascii_alphanumeric()||matches!(b,b'-'|b'_'|b'.')){return Err("invalid catalog marker name".into())}
    let lock_path=dir.join(format!(".{marker_name}.publish-lock"));
    let lock=OpenOptions::new().read(true).write(true).create(true).mode(0o600).custom_flags(libc::O_NOFOLLOW|libc::O_NONBLOCK).open(&lock_path)?;
    let m=lock.metadata()?;
    if !m.is_file()||m.uid()!=0||m.mode()&0o077!=0||m.nlink()!=1{return Err("invalid catalog publication lock".into())}
    if unsafe{libc::flock(lock.as_raw_fd(),libc::LOCK_EX|libc::LOCK_NB)}!=0{return Err("catalog publication busy".into())}
    let accepted=observer::revision(&dir.join(format!(".{marker_name}.last-good")))?;
    if observer::revision(&marker)?!=accepted{return Err("catalog publication pending or rejected; restore accepted marker first".into())}
    let base_catalog=validate_catalog(cfg.runtimes,base,true)?;
    let mut catalog=load_catalog_revision(&accepted,&base_catalog)?;
    let runtime=catalog.get_mut(id).ok_or("unknown import runtime id")?;
    if let Some(expected) = expected_php {
        if runtime.php_version != expected {
            return Err("extension package PHP version mismatch".into());
        }
    }
    if runtime.extensions.contains_key(name){return Err("extension already registered; use new runtime identity for upgrade".into())}
    if runtime.extensions.len()>=128{return Err("too many registered extensions".into())}
    let source=Path::new(source);
    let store=Path::new(store);
    if !source.is_absolute()||!store.is_absolute(){return Err("source and store must be absolute".into())}
    protected(source,false)?;
    observer::check_dir(store)?;
    let store=fs::canonicalize(store)?;
    let artifact=store.join(format!("{digest}.so"));
    let artifact_text=artifact.to_str().ok_or("invalid store path")?;
    if artifact_text.len()>512||!artifact_text.bytes().all(|b|b.is_ascii_alphanumeric()||matches!(b,b'/'|b'_'|b'-'|b'.')){return Err("invalid store path".into())}
    let mut input=OpenOptions::new().read(true).custom_flags(libc::O_NOFOLLOW|libc::O_NONBLOCK).open(source)?;
    let m=input.metadata()?;
    if !m.is_file()||m.uid()!=0||m.mode()&0o022!=0||m.len()>128*1024*1024{return Err("invalid extension source".into())}
    let mut data=Vec::new();
    (&mut input).take(128*1024*1024+1).read_to_end(&mut data)?;
    if data.len()>128*1024*1024{return Err("extension artifact too large".into())}
    let machine=if cfg!(target_arch="x86_64"){62}else if cfg!(target_arch="aarch64"){183}else{return Err("unsupported import architecture".into())};
    if data.len()<64||&data[..4]!=b"\x7fELF"||data[4]!=2||data[5]!=1||data[6]!=1||u16::from_le_bytes([data[16],data[17]])!=3||u16::from_le_bytes([data[18],data[19]])!=machine{return Err("extension must be a native ELF shared object for this architecture".into())}
    if format!("{:x}",Sha256::digest(&data))!=*digest{return Err("extension source checksum mismatch".into())}
    // Publish immutable bytes without replacing any existing artifact.
    let stamp=std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH)?.as_nanos();
    let tmp=store.join(format!(".import-{}-{stamp}",std::process::id()));
    let mut out=OpenOptions::new().write(true).create_new(true).mode(0o644).custom_flags(libc::O_NOFOLLOW).open(&tmp)?;
    let result=(||->Result<()>{out.write_all(&data)?;out.sync_all()?;match fs::hard_link(&tmp,&artifact){Ok(())=>{},Err(e) if e.kind()==io::ErrorKind::AlreadyExists=>{},Err(e)=>return Err(e.into())}Ok(())})();
    drop(out);let _=fs::remove_file(&tmp);result?;
    let module=Extension{path:artifact,version:version.clone(),sha256:digest.clone(),requires:args[7..].to_vec()};
    verify_extension(&module)?;
    File::open(&store)?.sync_all()?;
    runtime.extensions.insert(name.clone(),module);
    validate_dependencies(runtime)?;
    probe_extension(runtime,name)?;
    let serialized=toml::to_string(&CatalogRevision{runtimes:catalog})?;
    if serialized.len()>1024*1024{return Err("catalog revision too large".into())}
    let revision_name=format!("catalog-import-{}-{stamp}.toml",std::process::id());
    let revision=dir.join(&revision_name);
    let mut file=OpenOptions::new().write(true).create_new(true).mode(0o600).custom_flags(libc::O_NOFOLLOW).open(&revision)?;
    file.write_all(serialized.as_bytes())?;file.sync_all()?;drop(file);
    load_catalog_revision(&revision,&base_catalog)?;
    File::open(dir)?.sync_all()?;
    // A rejected or pending revision must not be overwritten by another import.
    if observer::revision(&marker)?!=accepted||observer::revision(&dir.join(format!(".{marker_name}.last-good")))?!=accepted{return Err("catalog publication changed during import".into())}
    let tmp=dir.join(format!(".catalog-publish-{}-{stamp}",std::process::id()));
    let mut file=OpenOptions::new().write(true).create_new(true).mode(0o600).custom_flags(libc::O_NOFOLLOW).open(&tmp)?;
    let result=(||->Result<()>{writeln!(file,"{revision_name}")?;file.sync_all()?;fs::rename(&tmp,&marker)?;Ok(())})();
    if result.is_err(){let _=fs::remove_file(&tmp);}result?;
    if let Err(e)=File::open(dir).and_then(|f|f.sync_all()){eprintln!("TENSEKAI_CATALOG_IMPORT_DURABILITY_WARNING: {e}");}
    println!("TENSEKAI_EXTENSION_IMPORT_PUBLISHED revision={revision_name} runtime={id} module={name} version={version}");
    Ok(())
}

fn probe_extension(runtime:&Runtime,name:&str)->Result<()>{
    use std::process::Stdio;
    // Dedicated reserved identity, never a tenant's UID. Trusted artifacts
    // only: this is a bounded compatibility check, not a malware sandbox.
    let mut cmd=Command::new(&runtime.binary);
    cmd.arg("--probe-extension").arg(&runtime.php_version);
    for name in extension_order(runtime,&[name.to_owned()])?{
        let module=&runtime.extensions[&name];verify_extension(module)?;
        cmd.arg(name).arg(&module.version).arg(&module.path);
    }
    cmd.env_clear().current_dir("/").stdin(Stdio::null()).stdout(Stdio::null()).stderr(Stdio::null());
    let parent=std::process::id() as i32;
    unsafe{cmd.pre_exec(move||{
        if libc::setpgid(0,0)!=0||libc::setgroups(0,std::ptr::null())!=0||
            libc::setresgid(65534,65534,65534)!=0||libc::setresuid(65534,65534,65534)!=0||
            libc::prctl(libc::PR_SET_NO_NEW_PRIVS,1,0,0,0)!=0||
            libc::prctl(libc::PR_SET_PDEATHSIG,libc::SIGKILL)!=0||libc::getppid()!=parent{
            return Err(io::Error::from_raw_os_error(libc::EPERM))
        }
        for (resource,limit) in [(libc::RLIMIT_CORE,0),(libc::RLIMIT_CPU,5),(libc::RLIMIT_AS,1024*1024*1024),(libc::RLIMIT_NOFILE,64),(libc::RLIMIT_NPROC,32),(libc::RLIMIT_FSIZE,0)]{
            let r=libc::rlimit{rlim_cur:limit,rlim_max:limit};
            if libc::setrlimit(resource,&r)!=0{return Err(io::Error::last_os_error())}
        }
        Ok(())
    });}
    let mut child=cmd.spawn()?;
    let deadline=Instant::now()+Duration::from_secs(10);
    loop{
        match child.try_wait(){
            Ok(Some(status))=>{unsafe{libc::kill(-(child.id() as i32),libc::SIGKILL);}
                if status.success(){return Ok(())}
                return Err("extension compatibility probe rejected module".into())
            },
            Ok(None) if Instant::now()<deadline=>std::thread::sleep(Duration::from_millis(25)),
            _=>{unsafe{libc::kill(-(child.id() as i32),libc::SIGKILL);}let _=child.kill();let _=child.wait();return Err("extension compatibility probe timed out or failed".into())}
        }
    }
}

#[cfg(test)]
mod extension_dependency_tests{
    use super::*;
    fn runtime(graph:&[(&str,&[&str])])->Runtime{
        Runtime{binary:PathBuf::from("/runtime"),php_version:"8.4.28".into(),package:None,cli:None,isekai_owner:None,extensions:graph.iter().map(|(name,deps)|((*name).to_owned(),Extension{path:PathBuf::from("/module.so"),version:"1.0".into(),sha256:"0".repeat(64),requires:deps.iter().map(|x|(*x).to_owned()).collect()})).collect()}
    }
    #[test]
    fn dependency_order_deduplicates_shared_transitive_requirements(){
        let r=runtime(&[("app",&["a","b"]),("a",&["base"]),("b",&["base"]),("base",&[])]);
        validate_dependencies(&r).unwrap();
        assert_eq!(extension_order(&r,&["app".into(),"base".into()]).unwrap(),vec!["base","a","b","app"]);
    }
    #[test]
    fn rejects_invalid_dependency_graphs(){
        for r in [runtime(&[("a",&["missing"])]),runtime(&[("a",&["b"]),("b",&["a"])]),runtime(&[("a",&["a"])]),runtime(&[("a",&["b","b"]),("b",&[])])]{
            assert!(validate_dependencies(&r).is_err());
        }
    }
}


#[cfg(test)]
mod systemd_notify_tests{
    use super::*;
    use std::{ffi::OsString,os::{linux::net::SocketAddrExt,unix::ffi::OsStringExt}};
    #[test]
    fn ready_notification_abstract_socket(){
        let mut n=[0u8;16];getrandom::getrandom(&mut n).unwrap();
        let name=format!("tensekai-notify-{:032x}",u128::from_le_bytes(n));
        let addr=std::os::unix::net::SocketAddr::from_abstract_name(name.as_bytes()).unwrap();
        let sock=UnixDatagram::bind_addr(&addr).unwrap();
        sock.set_read_timeout(Some(Duration::from_secs(2))).unwrap();
        let target=OsString::from_vec(format!("@{name}").into_bytes());
        send_systemd_ready(&target).unwrap();
        let mut buf=[0u8;128];let size=sock.recv(&mut buf).unwrap();
        assert_eq!(&buf[..size],b"READY=1\nSTATUS=Workers and ingress bound");
        assert!(send_systemd_ready(std::ffi::OsStr::new("relative")).is_err());
    }
}

#[cfg(test)]
#[path="supervisor_owner_fixture.rs"]
mod owner_fixture;

#[cfg(test)]
mod pending_owner_input_tests {
    use super::{Catalog, IsekaiOwnerPin, PendingOwnerInput, Runtime, retains_catalog};
    use crate::managed_plan_wire::Offer;
    #[test]
    fn replacing_launch_drops_old_mailbox_and_refuses_late_input() {
        let (old_send, mut active) = PendingOwnerInput::channel();
        let (new_send, replacement) = PendingOwnerInput::channel();
        let plan = |n| Offer { scope: [n;32], source: [3;32], plan: vec![n] }.seal_for_owner().unwrap();
        old_send.try_send(plan(1)).unwrap();
        assert!(old_send.try_send(plan(1)).is_err(), "only one pending plan");
        // A rejected launch drops only its own mailbox. The live one survives.
        let (rejected, candidate) = PendingOwnerInput::channel();
        drop(candidate);
        assert!(rejected.try_send(plan(2)).is_err());
        assert!(Offer::read_owner_input(&active._receiver.try_recv().unwrap(), [1;32], [3;32]).is_ok());
        active = replacement;
        assert!(old_send.try_send(plan(1)).is_err(), "late retired launch");
        assert!(active._receiver.try_recv().is_err(), "replacement starts empty");
        new_send.try_send(plan(2)).unwrap();
        let file=active._receiver.try_recv().unwrap();
        assert!(Offer::read_owner_input(&file,[1;32],[3;32]).is_err());
        assert!(Offer::read_owner_input(&file,[2;32],[3;32]).is_ok());
    }

    #[test]
    fn fork_side_site_guard_applies_before_exec(){
        use std::os::unix::process::CommandExt;
        let parent=std::process::id() as i32;
        let mut child=std::process::Command::new("/bin/sh");
        child.args(["-c",r#"test "$(ulimit -c)" = 0 && grep -Eq '^NoNewPrivs:[[:space:]]+1$' /proc/self/status"#]);
        unsafe{child.pre_exec(move||super::constrain_site_child(None,None,parent));}
        assert!(child.status().unwrap().success());
    }

    #[test]
    fn owner_protocol_and_binary_are_pinned_per_catalog_revision(){
        let digest="a".repeat(64);
        let config=format!("binary='/runtime'\nphp_version='8.5.13'\n[isekai_owner]\nbinary='/owner'\nsha256='{digest}'\nprotocol='wordpress-frontend-v1'\n");
        let original:Runtime=toml::from_str(&config).unwrap();
        let pin=original.isekai_owner.as_ref().unwrap();
        assert_eq!(pin.scope_identity(),format!("pinned-isekai-owner=wordpress-frontend-v1:{digest}\n"));
        assert!(toml::from_str::<Runtime>(&config.replace("wordpress-frontend-v1","unknown")).is_err());
        let mut invalid=pin.clone();
        invalid.sha256="invalid".into();
        assert!(invalid.verify().is_err());
        let old=Catalog::from([("php".into(),original.clone())]);
        for changed in [None,Some(IsekaiOwnerPin{sha256:"b".repeat(64),..pin.clone()}),
                        Some(IsekaiOwnerPin{binary:"/other-owner".into(),..pin.clone()})]{
            let mut candidate=original.clone();
            candidate.isekai_owner=changed;
            assert!(!retains_catalog(&old,&Catalog::from([("php".into(),candidate)])));
        }
        assert!(retains_catalog(&old,&old));
    }

}

// Namespaced operator settings only. Internal CI, snapshot, scheduler,
// runtime, descriptor and handoff flags are never accepted via sites.env.
// Indexed pool validation still runs in the worker and checks valid ranges,
// contiguous indices, profile identity and total limits.
fn approved_worker_env(key:&str)->bool{
    if key.starts_with("TENSEKAI_APP_"){return true}
    match key {
        "TENSEKAI_DB_POOL_MAX_TOTAL"|"TENSEKAI_MYSQL_POOL_COUNT"|"TENSEKAI_PG_POOL_COUNT"|
        "TENSEKAI_PG_POOL_DSN"|"TENSEKAI_PG_POOL_SIZE"|"TENSEKAI_NATIVE_MYSQL"|
        "TENSEKAI_NATIVE_PHYSICAL"|"TENSEKAI_NATIVE_LEGACY_HANDSHAKE"|"TENSEKAI_NATIVE_BATCH_RESET"|
        "TENSEKAI_NATIVE_MYSQL_SYNC_RESET"|"TENSEKAI_NATIVE_MYSQL_POLL_READ"|
        "TENSEKAI_NATIVE_MYSQL_FIBER_WAIT"|"TENSEKAI_NATIVE_MYSQLI_SCOPED"|
        "TENSEKAI_NATIVE_MYSQL_KEEPALIVE_SECONDS"|"TENSEKAI_NATIVE_MYSQL_KEEPALIVE_WARM"|
        "TENSEKAI_NATIVE_MYSQL_KEEPALIVE_TIMEOUT_MS"|"TENSEKAI_NATIVE_PG_KEEPALIVE_SECONDS"|
        "TENSEKAI_NATIVE_PG_KEEPALIVE_WARM"|"TENSEKAI_NATIVE_PG_KEEPALIVE_TIMEOUT_MS"|
        "TENSEKAI_PROXY_DB"|"TENSEKAI_PROXY_LISTEN"|"TENSEKAI_PROXY_MAX"|
        "TENSEKAI_PROXY_PASSWORD"|"TENSEKAI_PROXY_PROFILE"|"TENSEKAI_PROXY_UPSTREAM"|
        "TENSEKAI_PROXY_UPSTREAM_PASSWORD"|"TENSEKAI_PROXY_USER"|
        "TENSEKAI_LIBPQ_TRACE"|"TENSEKAI_SAPI_PROFILE"|"TENSEKAI_TEST_SITE"=>return true,
        _=>{}
    }
    for (prefix,fields) in [
        ("TENSEKAI_MYSQL_POOL_",&["NAME","MAX","IDLE_SECONDS","UPSTREAM","USER","DB","PASSWORD","RSA_PUBLIC_KEY","KEEPALIVE_SECONDS","KEEPALIVE_TIMEOUT_MS","KEEPALIVE_WARM"][..]),
        ("TENSEKAI_PG_POOL_",&["NAME","MAX","IDLE_SECONDS","DSN","KEEPALIVE_SECONDS","KEEPALIVE_TIMEOUT_MS","KEEPALIVE_WARM"][..]),
    ] {
        if let Some((index,field))=key.strip_prefix(prefix).and_then(|s|s.split_once('_')){
            if index.parse::<usize>().is_ok_and(|n|(1..=16).contains(&n)) &&
               index.parse::<usize>().is_ok_and(|n|n.to_string()==index) && fields.contains(&field){return true}
        }
    }
    false
}
#[cfg(test)]
mod worker_env_namespace_tests{
    use super::approved_worker_env;
    #[test] fn operator_namespace_does_not_admit_privileged_selectors(){
        for key in ["TENSEKAI_CI_PROBE_OWNER","TENSEKAI_PROBE_FIBER_SLOTS","TENSEKAI_CORE_PROFILE",
            "TENSEKAI_NATIVE_RESOURCE_OVERRIDE","TENSEKAI_SNAPSHOT_RESTART","TENSEKAI_REQUIRE_K128_DEPLOY",
            "TENSEKAI_MADOSHO_RULES_STATE_FD","TENSEKAI_HANDOFF_READY_ACK","TENSEKAI_EXPECTED_PHP_VERSION","TENSEKAI_MANAGED_DB",
            "TENSEKAI_EXPERIMENTAL_FIXED32","TENSEKAI_PG_POOL_01_MAX","TENSEKAI_PG_POOL_17_MAX",
            "TENSEKAI_PG_POOL_1_UNKNOWN",concat!("PH","RUNNER","_PG_POOL_COUNT")]{
            assert!(!approved_worker_env(key),"unexpected operator admission {key}");
        }
        for key in ["TENSEKAI_APP_NAME","TENSEKAI_TEST_SITE","TENSEKAI_PG_POOL_COUNT",
            "TENSEKAI_DB_POOL_MAX_TOTAL","TENSEKAI_PG_POOL_1_DSN","TENSEKAI_MYSQL_POOL_16_RSA_PUBLIC_KEY"]{
            assert!(approved_worker_env(key),"missing operator key {key}");
        }
    }
}
