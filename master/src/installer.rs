//! Release installer foundation. No execution of package payloads and no
//! host mutations in inventory/plan/check. A trusted external digest is
//! mandatory; a checksum supplied by the same untrusted archive is not trust.
use serde::{Deserialize,Serialize};
use sha2::{Digest,Sha256};
use std::{collections::{BTreeMap,BTreeSet},fs::{self,File,OpenOptions},io::{self,Read,Write},os::unix::fs::{MetadataExt,OpenOptionsExt},path::{Path,PathBuf}};
const MANIFEST:&str="release-manifest.json";
const MAX_MANIFEST:u64=65536;
const MAX_FILE:u64=512*1024*1024;
const PAYLOAD:[(&str,u32);5]=[("tensekai-runtime",0o555),("tensekai-kami",0o555),("php-cli",0o555),("tensekai",0o555),("php.ini",0o644)];
// Only the known ABI-matched optional module is allowed; all names remain
// flat, fixed allowlist entries, never paths supplied by the archive.
const OPTIONAL_OPCACHE:(&str,u32)=("opcache.so",0o555);
fn payload(opcache:bool)->impl Iterator<Item=(&'static str,u32)>{
    PAYLOAD.into_iter().chain(opcache.then_some(OPTIONAL_OPCACHE))
}
fn opcache_present(root:&Path)->io::Result<bool>{
    match fs::symlink_metadata(root.join(OPTIONAL_OPCACHE.0)){
        Ok(_)=>Ok(true),
        Err(e) if e.kind()==io::ErrorKind::NotFound=>Ok(false),
        Err(e)=>Err(e)
    }
}
const DESTINATIONS:[&str;5]=["/opt/tensekai","/etc/tensekai","/var/lib/tensekai","/usr/local/bin/tensekai","/etc/systemd/system/tensekai.service"];
fn invalid(s:&str)->io::Error{io::Error::new(io::ErrorKind::InvalidInput,s)}
fn digest_valid(s:&str)->bool{s.len()==64&&s.bytes().all(|b|b.is_ascii_digit()||matches!(b,b'a'..=b'f'))}
fn safe_id(s:&str)->bool{!s.is_empty()&&s.len()<=80&&s.as_bytes()[0].is_ascii_alphanumeric()&&s.bytes().all(|b|b.is_ascii_alphanumeric()||matches!(b,b'.'|b'-'|b'_'))}
#[derive(Debug,Serialize,Deserialize)]
#[serde(deny_unknown_fields)]
struct Entry{sha256:String,bytes:u64,mode:u32}
#[derive(Debug,Serialize,Deserialize)]
#[serde(deny_unknown_fields)]
struct Manifest{schema:u32,product:String,release:String,os:String,architecture:String,files:BTreeMap<String,Entry>}
fn regular(path:&Path,max:u64)->io::Result<File>{
    let f=OpenOptions::new().read(true).custom_flags(libc::O_NOFOLLOW|libc::O_NONBLOCK).open(path)?;
    let m=f.metadata()?;
    if !m.is_file()||m.nlink()!=1||m.len()>max||m.mode()&0o7000!=0{return Err(invalid("invalid release payload file"))}
    Ok(f)
}
fn hash_file(path:&Path,mode:u32)->io::Result<Entry>{
    let mut f=regular(path,MAX_FILE)?;
    let before=f.metadata()?;
    if mode==0o555&&before.mode()&0o111==0{return Err(invalid("release executable lacks execute bit"))}
    let mut h=Sha256::new();let mut bytes=0u64;let mut buf=[0u8;65536];
    loop{let n=f.read(&mut buf)?;if n==0{break}bytes+=n as u64;if bytes>MAX_FILE{return Err(invalid("release payload exceeds size limit"))}h.update(&buf[..n]);}
    let after=f.metadata()?;
    if bytes!=before.len()||after.len()!=before.len()||after.mtime()!=before.mtime()||after.mtime_nsec()!=before.mtime_nsec()||after.ctime()!=before.ctime()||after.ctime_nsec()!=before.ctime_nsec(){return Err(invalid("release payload changed while reading"))}
    Ok(Entry{sha256:format!("{:x}",h.finalize()),bytes,mode})
}
fn package_dir(path:&Path)->io::Result<PathBuf>{
    let root=fs::canonicalize(path)?;
    if !root.is_dir(){return Err(invalid("release package must be an unpacked directory"))}
    Ok(root)
}
fn make_manifest(root:&Path,id:&str)->io::Result<Manifest>{
    if !safe_id(id){return Err(invalid("invalid release identifier"))}
    let mut files=BTreeMap::new();
    for (name,mode) in payload(opcache_present(root)?){files.insert(name.to_owned(),hash_file(&root.join(name),mode)?);}
    Ok(Manifest{schema:1,product:"tensekai".into(),release:id.into(),os:"linux".into(),architecture:std::env::consts::ARCH.into(),files})
}
fn verify(root:&Path,expected:&str)->io::Result<Manifest>{
    if !digest_valid(expected){return Err(invalid("trusted manifest SHA256 required"))}
    let mut bytes=Vec::new();regular(&root.join(MANIFEST),MAX_MANIFEST)?.take(MAX_MANIFEST+1).read_to_end(&mut bytes)?;
    if bytes.len() as u64>MAX_MANIFEST||format!("{:x}",Sha256::digest(&bytes))!=expected{return Err(invalid("release manifest checksum mismatch"))}
    let m:Manifest=serde_json::from_slice(&bytes).map_err(io::Error::other)?;
    let opcache=m.files.contains_key(OPTIONAL_OPCACHE.0);
    if opcache!=opcache_present(root)?{return Err(invalid("optional module does not match verified manifest"))}
    if m.schema!=1||m.product!="tensekai"||!safe_id(&m.release)||m.os!="linux"||m.architecture!=std::env::consts::ARCH||m.files.len()!=PAYLOAD.len()+(if opcache {1} else {0}){return Err(invalid("unsupported release manifest identity or payload count"))}
    for (name,mode) in payload(opcache){
        let entry=m.files.get(name).ok_or_else(||invalid("missing required release payload"))?;
        if entry.mode!=mode||!digest_valid(&entry.sha256)||entry.bytes==0||entry.bytes>MAX_FILE{return Err(invalid("invalid release payload metadata"))}
        let actual=hash_file(&root.join(name),mode)?;
        if actual.bytes!=entry.bytes||actual.sha256!=entry.sha256{return Err(invalid("release payload checksum mismatch"))}
    }
    Ok(m)
}
fn presence(path:&Path)->io::Result<serde_json::Value>{
    match fs::symlink_metadata(path){
        Ok(m)=>Ok(serde_json::json!({"path":path,"occupied":true,"kind":if m.file_type().is_symlink(){"symlink"}else if m.is_dir(){"directory"}else if m.is_file(){"file"}else{"other"},"uid":m.uid(),"mode":m.mode()&0o7777})),
        Err(e) if e.kind()==io::ErrorKind::NotFound=>Ok(serde_json::json!({"path":path,"occupied":false})),
        Err(e)=>Err(e)
    }
}
fn cli_candidates()->BTreeSet<PathBuf>{
    let mut paths=BTreeSet::new();
    if let Some(path)=std::env::var_os("PATH"){
        for p in std::env::split_paths(&path){let p=if p.as_os_str().is_empty(){PathBuf::from(".")}else{p};for name in ["tensekai"]{paths.insert(p.join(name));}}
    }
    for dir in ["/usr/local/bin","/usr/local/sbin","/usr/bin","/usr/sbin","/bin","/sbin","/opt/tensekai/bin"]{for name in ["tensekai"]{paths.insert(Path::new(dir).join(name));}}
    paths
}
fn inventory()->io::Result<serde_json::Value>{
    let destinations=DESTINATIONS.iter().map(|p|presence(Path::new(p))).collect::<io::Result<Vec<_>>>()?;
    let mut collisions=Vec::new();
    for path in cli_candidates(){let found=presence(&path)?;if found["occupied"]==true{collisions.push(found);}}
    let controllers=fs::read_to_string("/sys/fs/cgroup/cgroup.controllers").ok();
    let cgroup_v2=controllers.is_some();
    let required_controllers=controllers.as_deref().is_some_and(|s|["cpu","memory","pids"].iter().all(|c|s.split_whitespace().any(|v|v==*c)));
    let systemd=Path::new("/run/systemd/system").is_dir();
    let root=unsafe{libc::geteuid()}==0;
    let blockers=destinations.iter().any(|x|x["occupied"]==true)||!collisions.is_empty()||!required_controllers||!systemd||std::env::consts::OS!="linux";
    Ok(serde_json::json!({"schema":1,"os":std::env::consts::OS,"architecture":std::env::consts::ARCH,"root":root,"systemd_detected":systemd,"cgroup_v2_detected":cgroup_v2,"required_controllers_detected":required_controllers,"destinations":destinations,"cli_collisions":collisions,"first_install_blocked":blockers,"activation_performed":false,"note":"Read-only snapshot. Existing destinations are unclassified; never assume ownership. Systemd delegation, dependencies, sockets, disk space and ownership must be rechecked before activation."}))
}
// Stage a content-addressed release into an administrator-provisioned store.
// No activation, global command, systemd change or config mutation.
// Source directory may be untrusted: copy only allowlisted regular files,
// then verify the actual root-owned copy before publishing it atomically.
fn stage(root:&Path,expected:&str,store:&Path)->io::Result<PathBuf>{
    use std::{ffi::CString,os::unix::{ffi::OsStrExt,fs::{DirBuilderExt,PermissionsExt}}};
    if unsafe{libc::geteuid()}!=0{return Err(io::Error::new(io::ErrorKind::PermissionDenied,"release staging requires root"))}
    if !store.is_absolute()||store==Path::new("/")||fs::canonicalize(store)?!=store{return Err(invalid("release store must be an existing canonical absolute directory"))}
    for p in store.ancestors(){
        let m=fs::symlink_metadata(p)?;
        if !m.is_dir()||m.uid()!=0||m.mode()&0o022!=0{return Err(invalid("release store and ancestors must be protected root-owned directories"))}
    }
    let manifest=verify(root,expected)?;
    let destination=store.join(expected);
    match fs::symlink_metadata(&destination){
        Ok(_)=>return Err(io::Error::new(io::ErrorKind::AlreadyExists,"release destination occupied; no overwrite")),
        Err(e) if e.kind()==io::ErrorKind::NotFound=>{},
        Err(e)=>return Err(e)
    }
    let mut nonce=[0u8;16];getrandom::getrandom(&mut nonce).map_err(|_|invalid("release staging nonce unavailable"))?;
    let tmp=store.join(format!(".stage-{:032x}",u128::from_le_bytes(nonce)));
    fs::DirBuilder::new().mode(0o700).create(&tmp)?;
    let result=(||->io::Result<()>{
        for (name,mode,max) in payload(manifest.files.contains_key(OPTIONAL_OPCACHE.0)).map(|(n,m)|(n,m,MAX_FILE)).chain([(MANIFEST,0o644,MAX_MANIFEST)]){
            let source=regular(&root.join(name),max)?;
            let mut out=OpenOptions::new().write(true).create_new(true).mode(0o600).custom_flags(libc::O_NOFOLLOW).open(tmp.join(name))?;
            let copied=io::copy(&mut source.take(max+1),&mut out)?;
            if copied>max{return Err(invalid("release source exceeded size bound during staging"))}
            out.set_permissions(fs::Permissions::from_mode(mode))?;
            out.sync_all()?;
        }
        verify(&tmp,expected)?;
        fs::set_permissions(&tmp,fs::Permissions::from_mode(0o755))?;
        File::open(&tmp)?.sync_all()?;
        let from=CString::new(tmp.as_os_str().as_bytes()).map_err(|_|invalid("invalid staging path"))?;
        let to=CString::new(destination.as_os_str().as_bytes()).map_err(|_|invalid("invalid release destination"))?;
        // RENAME_NOREPLACE is mandatory. No fallback to overwriting rename.
        if unsafe{libc::syscall(libc::SYS_renameat2,libc::AT_FDCWD,from.as_ptr(),libc::AT_FDCWD,to.as_ptr(),libc::RENAME_NOREPLACE)}!=0{return Err(io::Error::last_os_error())}
        File::open(store)?.sync_all()?;
        Ok(())
    })();
    if result.is_err(){let _=fs::remove_dir_all(&tmp);}
    result?;
    Ok(destination)
}
// Standalone install ownership. A protected ledger is required; never
// adopt an existing directory or a dpkg-owned installation automatically.
const OWNER:&str="installation.json";
#[derive(Serialize,Deserialize)]
#[serde(deny_unknown_fields)]
struct Ownership{schema:u32,product:String,manager:String,prefix:PathBuf}
fn require_root()->io::Result<()>{
    if unsafe{libc::geteuid()}!=0{return Err(io::Error::new(io::ErrorKind::PermissionDenied,"installer operation requires root"))}
    Ok(())
}
fn protected_dir(path:&Path)->io::Result<()>{
    if !path.is_absolute()||fs::canonicalize(path)?!=path{return Err(invalid("canonical absolute protected directory required"))}
    for p in path.ancestors(){
        let m=fs::symlink_metadata(p)?;
        if !m.is_dir()||m.uid()!=0||m.mode()&0o022!=0{return Err(invalid("unprotected installation directory"))}
    }
    Ok(())
}
fn rename_new(from:&Path,to:&Path)->io::Result<()>{
    use std::{ffi::CString,os::unix::ffi::OsStrExt};
    let a=CString::new(from.as_os_str().as_bytes()).map_err(|_|invalid("invalid source path"))?;
    let b=CString::new(to.as_os_str().as_bytes()).map_err(|_|invalid("invalid destination path"))?;
    if unsafe{libc::syscall(libc::SYS_renameat2,libc::AT_FDCWD,a.as_ptr(),libc::AT_FDCWD,b.as_ptr(),libc::RENAME_NOREPLACE)}!=0{return Err(io::Error::last_os_error())}
    Ok(())
}
fn init_prefix(prefix:&Path)->io::Result<()>{
    use std::os::unix::fs::{DirBuilderExt,PermissionsExt};
    require_root()?;
    if prefix==Path::new(PREFIX){
        for p in ["/var/lib/tensekai/.apt-owner","/var/lib/tensekai-runtime","/usr/lib/tensekai","/usr/bin/tensekai"]{require_absent(Path::new(p))?;}
    }
    let parent=prefix.parent().ok_or_else(||invalid("missing install parent"))?;
    protected_dir(parent)?;
    if prefix.file_name().and_then(|n|n.to_str()).is_none_or(|n|!safe_id(n))||parent.join(prefix.file_name().unwrap())!=prefix{return Err(invalid("invalid installation prefix"))}
    // The standalone installer must not take over system package directories.
    if !prefix.starts_with("/opt")&&!prefix.starts_with("/var/lib"){return Err(invalid("standalone prefix must be below /opt or /var/lib"))}
    if fs::symlink_metadata(prefix).is_ok(){return Err(io::Error::new(io::ErrorKind::AlreadyExists,"installation prefix occupied; no adoption"))}
    let mut nonce=[0u8;16];getrandom::getrandom(&mut nonce).map_err(|_|invalid("installation nonce unavailable"))?;
    let tmp=parent.join(format!(".tensekai-init-{:032x}",u128::from_le_bytes(nonce)));
    fs::DirBuilder::new().mode(0o700).create(&tmp)?;
    let result=(||->io::Result<()>{
        fs::DirBuilder::new().mode(0o755).create(tmp.join("releases"))?;
        let owner=Ownership{schema:1,product:"tensekai".into(),manager:"standalone".into(),prefix:prefix.to_owned()};
        let mut file=OpenOptions::new().write(true).create_new(true).mode(0o600).custom_flags(libc::O_NOFOLLOW).open(tmp.join(OWNER))?;
        file.write_all(&serde_json::to_vec_pretty(&owner).map_err(io::Error::other)?)?;file.sync_all()?;
        File::open(tmp.join("releases"))?.sync_all()?;
        fs::set_permissions(&tmp,fs::Permissions::from_mode(0o755))?;
        File::open(&tmp)?.sync_all()?;
        rename_new(&tmp,prefix)?;
        File::open(parent)?.sync_all()?;
        Ok(())
    })();
    if result.is_err(){let _=fs::remove_dir_all(&tmp);}
    result
}
fn owned(prefix:&Path)->io::Result<()>{
    require_root()?;protected_dir(prefix)?;protected_dir(&prefix.join("releases"))?;
    let file=regular(&prefix.join(OWNER),4096)?;let m=file.metadata()?;
    if m.uid()!=0||m.mode()&0o777!=0o600{return Err(invalid("invalid installation ownership ledger"))}
    let mut data=Vec::new();file.take(4097).read_to_end(&mut data)?;
    let owner:Ownership=serde_json::from_slice(&data).map_err(io::Error::other)?;
    if owner.schema!=1||owner.product!="tensekai"||owner.manager!="standalone"||owner.prefix!=prefix{return Err(invalid("installation ownership mismatch"))}
    Ok(())
}
fn verify_staged(prefix:&Path,sha:&str)->io::Result<PathBuf>{
    if !digest_valid(sha){return Err(invalid("invalid release digest"))}
    let release=prefix.join("releases").join(sha);protected_dir(&release)?;
    let manifest=verify(&release,sha)?;
    for (name,mode) in payload(manifest.files.contains_key(OPTIONAL_OPCACHE.0)).chain([(MANIFEST,0o644)]){
        let m=fs::symlink_metadata(release.join(name))?;
        if m.uid()!=0||!m.is_file()||m.mode()&0o7777!=mode||m.nlink()!=1{return Err(invalid("staged payload ownership or mode mismatch"))}
    }
    Ok(release)
}
fn selected(prefix:&Path)->io::Result<Option<String>>{
    let path=prefix.join("current");
    match fs::symlink_metadata(&path){
        Err(e) if e.kind()==io::ErrorKind::NotFound=>Ok(None),
        Err(e)=>Err(e),
        Ok(m)=>{
            if !m.file_type().is_symlink()||m.uid()!=0{return Err(invalid("invalid current release link"))}
            let target=fs::read_link(&path)?;
            let digest=target.strip_prefix("releases").ok().and_then(|p|p.to_str()).filter(|d|digest_valid(d)).ok_or_else(||invalid("invalid current release target"))?;
            verify_staged(prefix,digest)?;
            Ok(Some(digest.to_owned()))
        }
    }
}
fn select_initial(prefix:&Path,sha:&str)->io::Result<()>{
    use std::os::unix::fs::symlink;
    let _lock=transaction_lock(prefix)?;verify_staged(prefix,sha)?;
    if pending(prefix)?.is_some(){return Err(invalid("interrupted update pending"))}
    // Initial selection only. symlink creation is atomic and no-clobber.
    // A later upgrade requires a separate service health/rollback transaction.
    symlink(Path::new("releases").join(sha),prefix.join("current"))?;
    File::open(prefix)?.sync_all()
}
const PREFIX:&str="/opt/tensekai";
const CONFIG_DIR:&str="/etc/tensekai";
const STATE_DIR:&str="/var/lib/tensekai";
const UNIT_PATH:&str="/etc/systemd/system/tensekai.service";
const CLI_PATH:&str="/usr/local/bin/tensekai";
const UNIT:&str=include_str!("../../deployment/tensekai.service.example");
#[derive(Serialize,Deserialize,PartialEq,Eq)]
#[serde(deny_unknown_fields)]
struct LayoutOwner{schema:u32,product:String,manager:String,prefix:PathBuf,role:String}
fn layout_record(prefix:&Path,role:&str)->LayoutOwner{
    LayoutOwner{schema:1,product:"tensekai".into(),manager:"standalone".into(),prefix:prefix.to_owned(),role:role.into()}
}
fn verify_layout(dir:&Path,prefix:&Path,role:&str,mode:u32)->io::Result<()>{
    protected_dir(dir)?;
    if fs::symlink_metadata(dir)?.mode()&0o7777!=mode{return Err(invalid("installation layout directory mode mismatch"))}
    let file=regular(&dir.join(OWNER),4096)?;let m=file.metadata()?;
    if m.uid()!=0||m.mode()&0o7777!=0o600{return Err(invalid("invalid layout ownership ledger"))}
    let owner:LayoutOwner=serde_json::from_reader(file.take(4097)).map_err(io::Error::other)?;
    if owner!=layout_record(prefix,role){return Err(invalid("layout ownership mismatch"))}
    if role=="state"{
        let p=dir.join("processes");protected_dir(&p)?;
        if fs::symlink_metadata(p)?.mode()&0o7777!=0o700{return Err(invalid("process state directory must be private"))}
    }
    Ok(())
}
fn provision_dir(dir:&Path,prefix:&Path,role:&str,mode:u32)->io::Result<()>{
    use std::os::unix::fs::{DirBuilderExt,PermissionsExt};
    let parent=dir.parent().ok_or_else(||invalid("missing layout parent"))?;
    protected_dir(parent)?;
    match fs::symlink_metadata(dir){
        Ok(_)=>return verify_layout(dir,prefix,role,mode),
        Err(e) if e.kind()==io::ErrorKind::NotFound=>{},
        Err(e)=>return Err(e),
    }
    let mut nonce=[0u8;16];getrandom::getrandom(&mut nonce).map_err(|_|invalid("layout nonce unavailable"))?;
    let tmp=parent.join(format!(".tensekai-layout-{:032x}",u128::from_le_bytes(nonce)));
    fs::DirBuilder::new().mode(0o700).create(&tmp)?;
    let result=(||->io::Result<()>{
        let mut file=OpenOptions::new().write(true).create_new(true).mode(0o600).custom_flags(libc::O_NOFOLLOW).open(tmp.join(OWNER))?;
        file.write_all(&serde_json::to_vec(&layout_record(prefix,role)).map_err(io::Error::other)?)?;file.sync_all()?;
        if role=="state"{fs::DirBuilder::new().mode(0o700).create(tmp.join("processes"))?;File::open(tmp.join("processes"))?.sync_all()?;}
        fs::set_permissions(&tmp,fs::Permissions::from_mode(mode))?;
        File::open(&tmp)?.sync_all()?;
        rename_new(&tmp,dir)?;File::open(parent)?.sync_all()?;
        Ok(())
    })();
    if result.is_err(){let _=fs::remove_dir_all(&tmp);}
    result
}
fn provision_layout(prefix:&Path,config:&Path,state:&Path)->io::Result<()>{
    owned(prefix)?;
    // Preflight both destinations before creating either; partial publication
    // is recoverable by repeating with the same protected ownership records.
    for (dir,role,mode) in [(config,"config",0o755),(state,"state",0o700)]{
        protected_dir(dir.parent().ok_or_else(||invalid("missing layout parent"))?)?;
        match fs::symlink_metadata(dir){
            Ok(_)=>verify_layout(dir,prefix,role,mode)?,
            Err(e) if e.kind()==io::ErrorKind::NotFound=>{},
            Err(e)=>return Err(e)
        }
    }
    provision_dir(config,prefix,"config",0o755)?;
    provision_dir(state,prefix,"state",0o700)
}
fn require_absent(path:&Path)->io::Result<()>{
    match fs::symlink_metadata(path){
        Err(e) if e.kind()==io::ErrorKind::NotFound=>Ok(()),
        Err(e)=>Err(e),
        Ok(_)=>Err(io::Error::new(io::ErrorKind::AlreadyExists,format!("occupied installation destination: {}",path.display())))
    }
}
// Never publish an incomplete file, even on interruption. A failure after
// rename but before fsync may leave the complete published file for inspection.
fn publish_file(path:&Path,data:&[u8],mode:u32)->io::Result<()>{
    use std::os::unix::fs::PermissionsExt;
    let parent=path.parent().ok_or_else(||invalid("missing publication parent"))?;
    protected_dir(parent)?;require_absent(path)?;
    let mut nonce=[0u8;16];getrandom::getrandom(&mut nonce).map_err(|_|invalid("publication nonce unavailable"))?;
    let tmp=parent.join(format!(".tensekai-publish-{:032x}",u128::from_le_bytes(nonce)));
    let result=(||->io::Result<()>{
        let mut f=OpenOptions::new().write(true).create_new(true).mode(0o600).custom_flags(libc::O_NOFOLLOW).open(&tmp)?;
        f.write_all(data)?;f.set_permissions(fs::Permissions::from_mode(mode))?;f.sync_all()?;
        rename_new(&tmp,path)?;File::open(parent)?.sync_all()
    })();
    if result.is_err(){let _=fs::remove_file(&tmp);}
    result
}
fn publish_host()->Result<(),Box<dyn std::error::Error>>{
    use std::os::unix::fs::symlink;
    let prefix=Path::new(PREFIX);owned(prefix)?;
    let sha=selected(prefix)?.ok_or_else(||invalid("select a verified release first"))?;
    verify_layout(Path::new(CONFIG_DIR),prefix,"config",0o755)?;
    verify_layout(Path::new(STATE_DIR),prefix,"state",0o700)?;
    // Explicitly supplied administrator config, never generate a public
    // listener or adopt preexisting sites by default.
    crate::supervisor::check_systemd_config(&crate::kamisho::resolve(&Path::new(CONFIG_DIR).join("kamisho.toml")))?;
    for dir in ["/etc/systemd/system","/run/systemd/system","/usr/local/lib/systemd/system","/usr/lib/systemd/system","/lib/systemd/system"]{
        for name in ["tensekai.service","tensekai.service.d"]{require_absent(&Path::new(dir).join(name))?;}
    }
    for path in cli_candidates(){require_absent(&path)?;}
    let cli=Path::new(CLI_PATH);protected_dir(cli.parent().unwrap())?;
    require_absent(cli)?;protected_dir(Path::new(UNIT_PATH).parent().unwrap())?;
    // Both objects have explicit no-clobber publication. If second publish
    // fails, retain the first for manual inspection, never unlink unknown files.
    publish_file(Path::new(UNIT_PATH),UNIT.as_bytes(),0o644)?;
    symlink(prefix.join("current/tensekai"),cli)?;
    File::open(cli.parent().unwrap())?.sync_all()?;
    println!("{}",serde_json::json!({"published":true,"release":sha,"unit":UNIT_PATH,"cli":CLI_PATH,"service_started":false,"boot_enabled":false}));
    Ok(())
}
const PENDING:&str="update-pending.json";
#[derive(Debug,Serialize,Deserialize,PartialEq,Eq)]
#[serde(deny_unknown_fields)]
struct Pending{schema:u32,previous:String,candidate:String}
fn transaction_lock(prefix:&Path)->io::Result<File>{
    use std::os::fd::AsRawFd;
    owned(prefix)?;
    let f=OpenOptions::new().read(true).write(true).create(true).mode(0o600).custom_flags(libc::O_NOFOLLOW|libc::O_NONBLOCK).open(prefix.join(".update.lock"))?;
    let m=f.metadata()?;
    if !m.is_file()||m.uid()!=0||m.nlink()!=1||m.mode()&0o7777!=0o600{return Err(invalid("invalid installer transaction lock"))}
    if unsafe{libc::flock(f.as_raw_fd(),libc::LOCK_EX|libc::LOCK_NB)}!=0{return Err(io::Error::other("installer update already in progress"))}
    Ok(f)
}
fn pending(prefix:&Path)->io::Result<Option<Pending>>{
    let f=match regular(&prefix.join(PENDING),4096){
        Ok(f)=>f,
        Err(e) if e.kind()==io::ErrorKind::NotFound=>return Ok(None),
        Err(e)=>return Err(e)
    };
    let m=f.metadata()?;
    if m.uid()!=0||m.mode()&0o7777!=0o600{return Err(invalid("invalid update journal ownership"))}
    let p:Pending=serde_json::from_reader(f.take(4097)).map_err(io::Error::other)?;
    if p.schema!=1||!digest_valid(&p.previous)||!digest_valid(&p.candidate)||p.previous==p.candidate{return Err(invalid("invalid update journal"))}
    Ok(Some(p))
}
fn raw_selection(prefix:&Path)->io::Result<String>{
    let path=prefix.join("current");let m=fs::symlink_metadata(&path)?;
    if !m.file_type().is_symlink()||m.uid()!=0{return Err(invalid("invalid current release link"))}
    let target=fs::read_link(&path)?;
    target.strip_prefix("releases").ok().and_then(|p|p.to_str()).filter(|d|digest_valid(d)).map(str::to_owned).ok_or_else(||invalid("invalid current release target"))
}
fn switch_selection(prefix:&Path,from:&str,to:&str)->io::Result<()>{
    use std::os::unix::fs::symlink;
    verify_staged(prefix,to)?;
    if raw_selection(prefix)?!=from{return Err(invalid("current release changed outside update transaction"))}
    let mut nonce=[0u8;16];getrandom::getrandom(&mut nonce).map_err(|_|invalid("update nonce unavailable"))?;
    let tmp=prefix.join(format!(".current-{:032x}",u128::from_le_bytes(nonce)));
    symlink(Path::new("releases").join(to),&tmp)?;
    let result=(||->io::Result<()>{
        if raw_selection(prefix)?!=from{return Err(invalid("current release changed outside update transaction"))}
        // Only the validated owned current link may be replaced. All installer
        // writers serialize through the same lock; root must not edit it concurrently.
        fs::rename(&tmp,prefix.join("current"))?;
        File::open(prefix)?.sync_all()
    })();
    if result.is_err(){let _=fs::remove_file(&tmp);}
    result
}
fn clear_pending(prefix:&Path,p:&Pending)->io::Result<()>{
    if pending(prefix)?.as_ref()!=Some(p){return Err(invalid("update journal changed"))}
    fs::remove_file(prefix.join(PENDING))?;File::open(prefix)?.sync_all()
}
trait Service{
    fn stop(&mut self)->io::Result<()>;
    fn start(&mut self)->io::Result<()>;
    fn healthy(&mut self,expected:&Path)->io::Result<()>;
}
fn restore<S:Service>(prefix:&Path,p:&Pending,service:&mut S)->io::Result<()>{
    let old=verify_staged(prefix,&p.previous)?;
    let current=raw_selection(prefix)?;
    if current!=p.previous&&current!=p.candidate{return Err(invalid("unrelated selected release; recovery refused"))}
    service.stop()?;
    if current!=p.previous{switch_selection(prefix,&current,&p.previous)?;}
    service.start()?;service.healthy(&old.join("tensekai-kami"))?;
    clear_pending(prefix,p)
}
fn update<S:Service>(prefix:&Path,sha:&str,service:&mut S)->io::Result<()>{
    let _lock=transaction_lock(prefix)?;
    if pending(prefix)?.is_some(){return Err(invalid("interrupted update pending; recover first"))}
    let previous=selected(prefix)?.ok_or_else(||invalid("no active release selected"))?;
    if previous==sha{return Err(invalid("release already selected"))}
    let candidate=verify_staged(prefix,sha)?;
    service.healthy(&prefix.join("releases").join(&previous).join("tensekai-kami"))?;
    let p=Pending{schema:1,previous,candidate:sha.into()};
    publish_file(&prefix.join(PENDING),&serde_json::to_vec(&p).map_err(io::Error::other)?,0o600)?;
    let attempt=(||->io::Result<()>{
        service.stop()?;
        switch_selection(prefix,&p.previous,&p.candidate)?;
        service.start()?;
        service.healthy(&candidate.join("tensekai-kami"))
    })();
    match attempt{
        Ok(())=>clear_pending(prefix,&p),
        Err(e)=>match restore(prefix,&p,service){
            Ok(())=>Err(io::Error::other(format!("candidate rejected; previous release restored: {e}"))),
            Err(rollback)=>Err(io::Error::other(format!("candidate failed: {e}; rollback incomplete: {rollback}; journal retained, run installer recover")))
        }
    }
}
fn recover<S:Service>(prefix:&Path,service:&mut S)->io::Result<()>{
    let _lock=transaction_lock(prefix)?;
    let p=pending(prefix)?.ok_or_else(||invalid("no interrupted update"))?;
    restore(prefix,&p,service)
}
struct Systemd;
impl Systemd{
    fn command(args:&[&str],limit:u64)->io::Result<String>{
        use std::{process::{Command,Stdio},time::{Duration,Instant}};
        // systemctl output is limited to the requested properties; no shell,
        // inherited environment, user-selected unit, or arbitrary commands.
        let mut child=Command::new("/usr/bin/systemctl").args(args).env_clear()
            .env("PATH","/usr/bin:/bin").env("LC_ALL","C").env("SYSTEMD_PAGER","cat")
            .stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::null()).spawn()?;
        let mut out=child.stdout.take().ok_or_else(||invalid("missing systemctl output"))?;
        let reader=std::thread::spawn(move||->io::Result<String>{
            let mut data=Vec::new();(&mut out).take(65537).read_to_end(&mut data)?;
            if data.len()>65536{return Err(invalid("systemctl output too large"))}
            String::from_utf8(data).map_err(io::Error::other)
        });
        let deadline=Instant::now()+Duration::from_secs(limit);
        loop{
            match child.try_wait(){
                Ok(Some(status))=>{
                    let result=reader.join().map_err(|_|io::Error::other("systemctl output reader failed"))??;
                    if !status.success(){return Err(io::Error::other("systemctl command failed"))}
                    return Ok(result)
                },
                Ok(None) if Instant::now()<deadline=>std::thread::sleep(Duration::from_millis(50)),
                _=>{let _=child.kill();let _=child.wait();return Err(io::Error::other("systemctl command timed out or failed; service job may require recovery"))}
            }
        }
    }
    fn properties()->io::Result<BTreeMap<String,String>>{
        let result=Self::command(&["show","tensekai.service","--property=FragmentPath,DropInPaths,LoadState,ActiveState,SubState,MainPID,NeedDaemonReload,Type,UnitFileState"],10)?;
        Ok(result.lines().filter_map(|l|l.split_once('=')).map(|(k,v)|(k.into(),v.into())).collect())
    }
    fn ownership()->io::Result<()>{
        let unit=Path::new(UNIT_PATH);protected_dir(unit.parent().unwrap())?;
        let f=regular(unit,65536)?;let m=f.metadata()?;
        if m.uid()!=0||m.mode()&0o7777!=0o644{return Err(invalid("unowned systemd unit"))}
        let mut data=Vec::new();f.take(65537).read_to_end(&mut data)?;
        if data!=UNIT.as_bytes(){return Err(invalid("systemd unit differs from owned standalone template"))}
        let p=Self::properties()?;
        for (k,v) in [("FragmentPath",UNIT_PATH),("DropInPaths",""),("LoadState","loaded"),("NeedDaemonReload","no"),("Type","notify")]{
            if p.get(k).map(String::as_str)!=Some(v){return Err(invalid("unexpected effective systemd unit; update refused"))}
        }
        Ok(())
    }
}
impl Service for Systemd{
    fn stop(&mut self)->io::Result<()>{
        Self::ownership()?;Self::command(&["stop","tensekai.service"],90)?;
        let p=Self::properties()?;
        if p.get("ActiveState").map(String::as_str)!=Some("inactive")||p.get("MainPID").map(String::as_str)!=Some("0"){return Err(invalid("service did not stop"))}
        Ok(())
    }
    fn start(&mut self)->io::Result<()>{
        Self::ownership()?;Self::command(&["start","tensekai.service"],330)?;Ok(())
    }
    fn healthy(&mut self,expected:&Path)->io::Result<()>{
        Self::ownership()?;
        // Type=notify is the worker/ingress startup gate, plus a stable
        // main PID and exact executable identity over a short observation.
        let mut first=None;
        for i in 0..6{
            let p=Self::properties()?;
            if p.get("ActiveState").map(String::as_str)!=Some("active")||p.get("SubState").map(String::as_str)!=Some("running"){return Err(invalid("service not active and running"))}
            let pid=p.get("MainPID").and_then(|s|s.parse::<u32>().ok()).filter(|p|*p>1).ok_or_else(||invalid("missing service main PID"))?;
            if first.is_some_and(|p|p!=pid)||fs::read_link(format!("/proc/{pid}/exe"))?!=expected{return Err(invalid("service executable or PID changed"))}
            first=Some(pid);
            if i<5{std::thread::sleep(std::time::Duration::from_secs(1));}
        }
        Ok(())
    }
}
fn host_update(sha:Option<&str>)->Result<(),Box<dyn std::error::Error>>{
    let prefix=Path::new(PREFIX);owned(prefix)?;
    verify_layout(Path::new(CONFIG_DIR),prefix,"config",0o755)?;
    verify_layout(Path::new(STATE_DIR),prefix,"state",0o700)?;
    Systemd::ownership()?;
    let cli=Path::new(CLI_PATH);protected_dir(cli.parent().unwrap())?;
    let m=fs::symlink_metadata(cli)?;
    if m.uid()!=0||!m.file_type().is_symlink()||fs::read_link(cli)?!=prefix.join("current/tensekai"){return Err(invalid("unowned standalone public CLI").into())}
    let mut service=Systemd;
    match sha{Some(sha)=>update(prefix,sha,&mut service)?,None=>recover(prefix,&mut service)?}
    println!("{}",serde_json::json!({"selected":selected(prefix)?,"service_ready":true,"application_health_checked":false}));
    Ok(())
}
pub fn cli(args:&[String])->Result<(),Box<dyn std::error::Error>>{
    match args{
        [cmd] if cmd=="inventory"=>println!("{}",serde_json::to_string_pretty(&inventory()?)?),
        [cmd] if cmd=="provision"=>{
            provision_layout(Path::new(PREFIX),Path::new(CONFIG_DIR),Path::new(STATE_DIR))?;
            println!("{}",serde_json::json!({"provisioned":true,"config":CONFIG_DIR,"state":STATE_DIR,"service_started":false}));
        },
        [cmd] if cmd=="publish-host"=>publish_host()?,
        [cmd,sha] if cmd=="update"||cmd=="rollback"=>host_update(Some(sha))?,
        [cmd] if cmd=="recover"=>host_update(None)?,
        [cmd,prefix] if cmd=="init"=>{
            init_prefix(Path::new(prefix))?;
            println!("{}",serde_json::json!({"initialized":true,"prefix":prefix,"service_started":false}));
        },
        [cmd,prefix] if cmd=="status"=>{
            let prefix=Path::new(prefix);owned(prefix)?;
            println!("{}",serde_json::to_string_pretty(&serde_json::json!({"manager":"standalone","prefix":prefix,"selected":selected(prefix)?,"pending_update":pending(prefix)?,"service_status_checked":false}))?);
        },
        [cmd,prefix,sha] if cmd=="select-initial"=>{
            select_initial(Path::new(prefix),sha)?;
            println!("{}",serde_json::json!({"selected":sha,"service_started":false}));
        },
        [cmd,dir,sha] if cmd=="check"||cmd=="plan"=>{
            let root=package_dir(Path::new(dir))?;let manifest=verify(&root,sha)?;
            if cmd=="check"{println!("{}",serde_json::to_string_pretty(&serde_json::json!({"verified":true,"manifest":manifest,"payload_executed":false}))?);}
            else{println!("{}",serde_json::to_string_pretty(&serde_json::json!({"verified":true,"manifest":manifest,"inventory":inventory()?,"release_destination":format!("/opt/tensekai/releases/{}",sha),"operation":"first_install_plan","applied":false}))?);}
        },
        [cmd,dir,sha,store] if cmd=="stage"=>{
            let root=package_dir(Path::new(dir))?;
            let destination=stage(&root,sha,Path::new(store))?;
            println!("{}",serde_json::to_string_pretty(&serde_json::json!({"staged":true,"destination":destination,"active":false}))?);
        },
        // Build-time only; refuses to overwrite an existing manifest.
        [cmd,dir,id] if cmd=="make-manifest"=>{
            let root=package_dir(Path::new(dir))?;let m=make_manifest(&root,id)?;
            let mut bytes=serde_json::to_vec_pretty(&m)?;bytes.push(b'\n');
            let mut f=OpenOptions::new().write(true).create_new(true).mode(0o644).custom_flags(libc::O_NOFOLLOW).open(root.join(MANIFEST))?;
            f.write_all(&bytes)?;f.sync_all()?;File::open(&root)?.sync_all()?;
            println!("{:x}",Sha256::digest(&bytes));
        },
        _=>return Err(invalid("usage: tensekai installer inventory | check PACKAGE_DIR SHA256 | plan PACKAGE_DIR SHA256 | stage PACKAGE_DIR SHA256 STORE_DIR | init PREFIX | status PREFIX | select-initial PREFIX SHA256 | provision | publish-host | update SHA256 | rollback SHA256 | recover").into())
    }
    Ok(())
}
#[cfg(test)]
mod tests{
    use super::*;
    use std::os::unix::fs::{PermissionsExt,symlink};
    struct Fixture(PathBuf);
    impl Drop for Fixture{fn drop(&mut self){let _=fs::remove_dir_all(&self.0);}}
    fn fixture()->Fixture{
        let mut n=[0u8;16];getrandom::getrandom(&mut n).unwrap();
        let path=std::env::temp_dir().join(format!("tensekai-installer-{:032x}",u128::from_le_bytes(n)));
        fs::create_dir(&path).unwrap();
        for (name,mode) in PAYLOAD{let p=path.join(name);fs::write(&p,name).unwrap();fs::set_permissions(p,fs::Permissions::from_mode(mode)).unwrap();}
        Fixture(path)
    }
    fn publish(root:&Path,m:&Manifest)->String{let data=serde_json::to_vec(m).unwrap();fs::write(root.join(MANIFEST),&data).unwrap();format!("{:x}",Sha256::digest(data))}
    #[test]fn package_verification_and_tamper(){
        let f=fixture();let root=&f.0;
        let m=make_manifest(root,"dev-123").unwrap();let sha=publish(root,&m);
        assert!(verify(root,&sha).is_ok());assert!(verify(root,&"0".repeat(64)).is_err());
        fs::write(root.join("php.ini"),"changed").unwrap();assert!(verify(root,&sha).is_err());
    }
    #[test]fn optional_module_requires_verified_identity(){
        let f=fixture();let root=&f.0;
        let prior=make_manifest(root,"old").unwrap();let prior_sha=publish(root,&prior);
        let module=root.join(OPTIONAL_OPCACHE.0);
        fs::write(&module,b"module").unwrap();
        fs::set_permissions(&module,fs::Permissions::from_mode(0o555)).unwrap();
        assert!(verify(root,&prior_sha).is_err());
        let m=make_manifest(root,"new").unwrap();let sha=publish(root,&m);
        assert_eq!(m.files.len(),PAYLOAD.len()+1);
        assert!(verify(root,&sha).is_ok());
        fs::remove_file(&module).unwrap();assert!(verify(root,&sha).is_err());
        symlink("tensekai-runtime",&module).unwrap();
        assert!(verify(root,&sha).is_err());assert!(make_manifest(root,"new").is_err());
    }
    #[test]fn refuses_unknown_paths_and_symlinks(){
        let f=fixture();let root=&f.0;
        let mut m=make_manifest(root,"dev-123").unwrap();
        let entry=m.files.remove("php.ini").unwrap();m.files.insert("../outside".into(),entry);
        let sha=publish(root,&m);assert!(verify(root,&sha).is_err());
        fs::remove_file(root.join("php.ini")).unwrap();symlink("tensekai-runtime",root.join("php.ini")).unwrap();assert!(make_manifest(root,"dev").is_err());
        assert!(make_manifest(root,"../bad").is_err());
    }
    #[test]
    #[ignore = "requires root and disposable protected /var/lib subtree"]
    fn protected_layout_and_publication(){
        require_root().unwrap();
        let mut n=[0u8;16];getrandom::getrandom(&mut n).unwrap();
        let root=Path::new("/var/lib").join(format!("tensekai-layout-ci-{:032x}",u128::from_le_bytes(n)));
        fs::create_dir(&root).unwrap();
        let _fixture=Fixture(root.clone());
        let prefix=root.join("installation");
        init_prefix(&prefix).unwrap();
        let config=root.join("config");let state=root.join("state");
        fs::create_dir(&state).unwrap();
        fs::write(state.join("foreign"),"preserve").unwrap();
        assert!(provision_layout(&prefix,&config,&state).is_err());
        assert!(!config.exists());assert_eq!(fs::read_to_string(state.join("foreign")).unwrap(),"preserve");
        fs::remove_file(state.join("foreign")).unwrap();fs::remove_dir(&state).unwrap();
        provision_layout(&prefix,&config,&state).unwrap();
        fs::write(config.join("master.toml"),"administrator configuration").unwrap();
        fs::write(state.join("processes").join("state.json"),"persistent").unwrap();
        provision_layout(&prefix,&config,&state).unwrap();
        assert_eq!(fs::read_to_string(config.join("master.toml")).unwrap(),"administrator configuration");
        assert_eq!(fs::read_to_string(state.join("processes/state.json")).unwrap(),"persistent");
        let unit=root.join("unit");
        publish_file(&unit,UNIT.as_bytes(),0o644).unwrap();
        assert!(publish_file(&unit,b"replacement",0o644).is_err());
        assert_eq!(fs::read_to_string(&unit).unwrap(),UNIT);
        let dangling=root.join("dangling");symlink("missing",&dangling).unwrap();
        assert!(publish_file(&dangling,b"replacement",0o644).is_err());
        assert!(dangling.is_symlink());
        assert!(UNIT.contains("Type=notify")&&UNIT.contains("NotifyAccess=main"));
        println!("TENSEKAI_INSTALLER_LAYOUT_OK");
    }
    #[test]
    #[ignore = "requires root and disposable protected /var/lib subtree"]
    fn transactional_update_and_recovery(){
        struct Mock{running:bool,executable:PathBuf,prefix:PathBuf,fail_candidate:Option<String>,fail_stop:bool}
        impl Service for Mock{
            fn stop(&mut self)->io::Result<()>{
                if self.fail_stop{return Err(invalid("simulated stop failure"))}
                self.running=false;Ok(())
            }
            fn start(&mut self)->io::Result<()>{
                let current=raw_selection(&self.prefix)?;
                if self.fail_candidate.as_ref()==Some(&current){return Err(invalid("simulated startup failure"))}
                self.executable=self.prefix.join("releases").join(current).join("tensekai-kami");
                self.running=true;Ok(())
            }
            fn healthy(&mut self,expected:&Path)->io::Result<()>{
                if !self.running||self.executable!=expected{return Err(invalid("simulated not ready"))}
                Ok(())
            }
        }
        require_root().unwrap();
        let mut n=[0u8;16];getrandom::getrandom(&mut n).unwrap();
        let base=Path::new("/var/lib").join(format!("tensekai-update-ci-{:032x}",u128::from_le_bytes(n)));
        fs::create_dir(&base).unwrap();
        let _fixture=Fixture(base.clone());
        let prefix=base.join("installation");init_prefix(&prefix).unwrap();
        let make=|id:&str|->String{
            let source=fixture();
            let manifest=make_manifest(&source.0,id).unwrap();
            let digest=publish(&source.0,&manifest);
            stage(&source.0,&digest,&prefix.join("releases")).unwrap();digest
        };
        let old=make("old");let new=make("new");let bad=make("bad");
        select_initial(&prefix,&old).unwrap();
        let config=base.join("master.toml");fs::write(&config,"keep").unwrap();
        let mut service=Mock{running:false,executable:PathBuf::new(),prefix:prefix.clone(),fail_candidate:None,fail_stop:false};
        service.start().unwrap();
        // Serialize writers without changing the selected release.
        let lock=transaction_lock(&prefix).unwrap();
        assert!(update(&prefix,&new,&mut service).is_err());drop(lock);
        update(&prefix,&new,&mut service).unwrap();
        assert_eq!(selected(&prefix).unwrap(),Some(new.clone()));
        assert!(pending(&prefix).unwrap().is_none());
        service.fail_candidate=Some(bad.clone());
        let err=update(&prefix,&bad,&mut service).unwrap_err();
        assert!(err.to_string().contains("previous release restored"));
        assert_eq!(selected(&prefix).unwrap(),Some(new.clone()));
        assert!(service.running&&pending(&prefix).unwrap().is_none());
        // Interruption after publishing the journal and switching the link.
        let p=Pending{schema:1,previous:new.clone(),candidate:bad.clone()};
        publish_file(&prefix.join(PENDING),&serde_json::to_vec(&p).unwrap(),0o600).unwrap();
        service.stop().unwrap();switch_selection(&prefix,&new,&bad).unwrap();
        assert!(update(&prefix,&old,&mut service).is_err());
        service.fail_stop=true;
        assert!(recover(&prefix,&mut service).is_err());
        assert_eq!(pending(&prefix).unwrap(),Some(p));
        service.fail_stop=false;
        recover(&prefix,&mut service).unwrap();
        assert_eq!(selected(&prefix).unwrap(),Some(new.clone()));
        assert!(service.running&&pending(&prefix).unwrap().is_none());
        // Explicit rollback uses the same health-gated transaction.
        update(&prefix,&old,&mut service).unwrap();
        assert_eq!(selected(&prefix).unwrap(),Some(old));
        assert_eq!(fs::read_to_string(config).unwrap(),"keep");
        println!("TENSEKAI_INSTALLER_UPDATE_OK");
    }
    #[test]fn collision_dangling_symlink(){
        let f=fixture();let p=f.0.join("tensekai");fs::remove_file(&p).unwrap();symlink("missing",&p).unwrap();
        assert_eq!(presence(&p).unwrap()["occupied"],true);assert_eq!(presence(&p).unwrap()["kind"],"symlink");
    }
}
