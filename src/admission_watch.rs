//! Background observer for configured entrypoints. A declaration candidate is
//! not a qualified worker, and this module does not select the HTTP backend.
use sha2::{Digest,Sha256};
use std::{
    collections::BTreeMap,
    ffi::CString,
    fs::File,
    io::{self, Read, Write},
    os::{fd::{AsRawFd, FromRawFd}, unix::{ffi::OsStrExt, fs::{FileExt,MetadataExt}}},
    path::{Component, Path, PathBuf},
    sync::{Arc, Mutex, atomic::{AtomicBool, Ordering}},
};

const MODE_MAX: usize = 4096;
pub const SOURCE_MAX: usize = 131_072;
const MAX_PATHS: usize = 64;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Candidate { Classic, Combined, Split }

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
struct Identity(u64, u64, u32, u64, i64, i64, i64, i64);

fn identity(file: &File) -> io::Result<Identity> {
    let m = file.metadata()?;
    if !m.is_file() || m.nlink() != 1 {
        return Err(io::Error::other("expected a regular deployment file"));
    }
    Ok(Identity(m.dev(), m.ino(), m.mode(), m.len(), m.mtime(), m.mtime_nsec(), m.ctime(), m.ctime_nsec()))
}

// The root descriptor is supplied by the app owner. Walk each component via
// no-follow descriptors, so replacing a parent by a symlink cannot redirect
// an inspector outside of that deployment. No paths come from HTTP.
fn open_file(root: &File, path: &Path) -> io::Result<File> {
    check_path(path)?;
    let mut parts = path.components().peekable();
    let mut dir = root.try_clone()?;
    while let Some(Component::Normal(part)) = parts.next() {
        let part = CString::new(part.as_bytes())?;
        let flags = libc::O_PATH | libc::O_NOFOLLOW | libc::O_CLOEXEC |
            if parts.peek().is_some() { libc::O_DIRECTORY } else { 0 };
        let fd = unsafe { libc::openat(dir.as_raw_fd(), part.as_ptr(), flags) };
        if fd < 0 { return Err(io::Error::last_os_error()); }
        dir = unsafe { File::from_raw_fd(fd) };
    }
    Ok(dir)
}

fn check_path(path: &Path) -> io::Result<()> {
    if path.as_os_str().is_empty() || path.as_os_str().as_bytes().len() > 1024 ||
        path.components().count() > 32 || !path.components().all(|p| matches!(p, Component::Normal(_))) {
        return Err(io::Error::other("invalid deployment relative path"));
    }
    Ok(())
}

fn stamp(root: &File, path: &Path) -> Option<Identity> {
    identity(&open_file(root, path).ok()?).ok()
}

fn read_current(root: &File, path: &Path, expected: Identity, max: usize) -> Option<Vec<u8>> {
    let pinned = open_file(root, path).ok()?;
    if expected.3 > max as u64 || identity(&pinned).ok()? != expected { return None; }
    // Open the already checked inode, not the potentially replaced pathname.
    let mut f = File::open(format!("/proc/self/fd/{}", pinned.as_raw_fd())).ok()?;
    if identity(&f).ok()? != expected { return None; }
    let mut bytes = Vec::new();
    Read::by_ref(&mut f).take(max as u64 + 1).read_to_end(&mut bytes).ok()?;
    if bytes.len() > max || identity(&f).ok()? != expected || stamp(root, path)? != expected {
        return None;
    }
    Some(bytes)
}

fn requested(bytes: &[u8]) -> bool {
    // Accept the existing single directive or its observer-only extension.
    // Unknown or duplicate directives never opt in.
    std::str::from_utf8(bytes).ok().is_some_and(|s| {
        if crate::observer_scope::observer_opt_in(s) {return true}
        let mut lines = s.lines().map(str::trim).filter(|l| !l.is_empty() && !l.starts_with('#'));
        lines.next().and_then(|l| l.split_once('=')).is_some_and(|(k, v)| {
            // The old spelling is temporary for the pinned experimental CI.
            matches!((k.trim(),v.trim()),("isekai","true")|("mode","isekai")) &&
                lines.next().is_none()
        })
    })
}

/// Structural admission only. Approval is scoped to the exact local
/// Madosho, approved entrypoint and Composer manifest. It never executes PHP
/// application code and never authorizes replay after a handler starts.
pub(crate) struct SnapshotDeclaration {
    pub adapter:&'static str,
    pub kage:u8,
    pub streaming_routes:Vec<String>,
    pub digest:[u8;32],
    mode:Identity,
    script:Identity,
    manifest:Identity,
    mode_path:PathBuf,
    script_path:PathBuf,
    manifest_path:PathBuf,
}
impl SnapshotDeclaration {
    pub(crate) fn still_current(&self,root:&File)->bool{
        stamp(root,&self.mode_path)==Some(self.mode)&&stamp(root,&self.script_path)==Some(self.script)
            &&stamp(root,&self.manifest_path)==Some(self.manifest)
    }
}
pub(crate) fn snapshot_mode_requested(root:&File,mode_path:&Path)->Option<bool>{
    let mode=stamp(root,mode_path)?;
    Some(requested(&read_current(root,mode_path,mode,MODE_MAX)?))
}
pub(crate) fn discover_snapshot(root:&File,mode_path:&Path,script_path:&Path,php:&Path)->Option<SnapshotDeclaration>{
    if mode_path.file_name().and_then(|n|n.to_str())!=Some("Madosho"){return None}
    let mode=stamp(root,mode_path)?;
    let mode_bytes=read_current(root,mode_path,mode,MODE_MAX)?;
    if !requested(&mode_bytes){return None}
    let settings=crate::observer_scope::parse(std::str::from_utf8(&mode_bytes).ok()?).ok()?;
    // 0: private baseline; 1: Kage; 2: Kage+ (default).
    let kage=if !settings.kage.unwrap_or(true){0}else if settings.kage_plus.unwrap_or(true){2}else{1};
    let script=stamp(root,script_path)?;
    let source=read_current(root,script_path,script,SOURCE_MAX)?;
    let adapter=crate::admission_shadow::inspect_snapshot_adapter(php,&source).ok()??;
    let manifest_path=mode_path.parent()?.join("vendor/composer/installed.json");
    let manifest=stamp(root,&manifest_path)?;
    let installed:serde_json::Value=serde_json::from_slice(&read_current(root,&manifest_path,manifest,8*1024*1024)?).ok()?;
    let packages=installed.get("packages").and_then(|v|v.as_array()).or_else(||installed.as_array())?;
    let name=format!("tensekai/adapter-{adapter}");
    if !packages.iter().any(|v|v.get("name").and_then(|v|v.as_str())==Some(name.as_str())
        &&v.pointer("/extra/tensekai/snapshot-abi").and_then(|v|v.as_u64())==Some(1)){return None}
    let declaration=SnapshotDeclaration{adapter,kage,streaming_routes:settings.streaming_routes,digest:Sha256::digest(&source).into(),mode,script,manifest,
        mode_path:mode_path.to_owned(),script_path:script_path.to_owned(),manifest_path};
    declaration.still_current(root).then_some(declaration)
}

// Approval only supplies expected identities. This is an immutable input
// bundle, never a readiness proof or permission to execute its contents.
pub(crate) struct VerifiedInputs {
    bytes:File,
    offsets:BTreeMap<PathBuf,(u64,usize)>,
    observed:Vec<(PathBuf,Identity)>,
    mode:Identity,
    mode_path:PathBuf,
}
impl VerifiedInputs {
    // For use only by the background preparation owner, not by dispatch.
    pub(crate) fn still_current(&self,root:&File)->bool{
        stamp(root,&self.mode_path)==Some(self.mode)&&
            self.observed.iter().all(|(path,id)|stamp(root,path)==Some(*id))
    }
    pub(crate) fn bytes_for(&self,path:&Path)->Option<Vec<u8>>{
        let (offset,len)=*self.offsets.get(path)?;
        let mut bytes=vec![0;len];
        self.bytes.read_exact_at(&mut bytes,offset).ok()?;
        Some(bytes)
    }
}

/// Copy only the approved bounded list, under the satellite identity. The
/// pinned source is never reopened by path after this step. No parser/app
/// executes here. Execution lanes must additionally bind deployment identity
/// and prove the bootstrap contract, including dependencies' actual use.
#[cfg(test)]
pub(crate) fn prepare_managed_inputs(root:&File,manifest:&crate::deployment_scope::Manifest)->Option<VerifiedInputs>{
    prepare_managed_inputs_at(root,manifest,Path::new("Madosho"))
}
pub(crate) fn prepare_managed_inputs_at(root:&File,manifest:&crate::deployment_scope::Manifest,mode_path:&Path)->Option<VerifiedInputs>{
    const FILE_LIMIT:usize=2*1024*1024;
    const TOTAL_LIMIT:usize=16*1024*1024;
    if mode_path.file_name().and_then(|name|name.to_str())!=Some("Madosho"){return None}
    let mode=stamp(root,mode_path)?;
    if !read_current(root,mode_path,mode,MODE_MAX).is_some_and(|b|requested(&b)){return None}
    let fd=unsafe{libc::memfd_create(c"tensekai-approved-inputs".as_ptr(),libc::MFD_CLOEXEC|libc::MFD_ALLOW_SEALING)};
    if fd<0{return None}
    let mut bundle=VerifiedInputs{bytes:unsafe{File::from_raw_fd(fd)},offsets:BTreeMap::new(),observed:Vec::new(),mode,mode_path:mode_path.to_owned()};
    let mut offset=0usize;
    for (path,digest) in manifest.pins(){
        let id=stamp(root,path)?;
        let limit=(TOTAL_LIMIT-offset).min(if path==manifest.entrypoint(){SOURCE_MAX}else{FILE_LIMIT});
        let bytes=read_current(root,path,id,limit)?;
        if format!("{:x}",Sha256::digest(&bytes))!=digest{return None}
        bundle.bytes.write_all(&bytes).ok()?;
        bundle.offsets.insert(path.to_owned(),(offset as u64,bytes.len()));
        bundle.observed.push((path.to_owned(),id));
        offset+=bytes.len();
    }
    let seals=libc::F_SEAL_WRITE|libc::F_SEAL_GROW|libc::F_SEAL_SHRINK|libc::F_SEAL_SEAL;
    if unsafe{libc::fcntl(bundle.bytes.as_raw_fd(),libc::F_ADD_SEALS,seals)}!=0||!bundle.still_current(root){
        return None;
    }
    Some(bundle)
}

#[derive(Clone, Debug)]
pub struct Entrypoint {
    pub file: PathBuf,
    pub dependencies: Vec<PathBuf>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Disposition {
    Classic,
    // Operator opt-in remains in Madosho, but it does not authorize an
    // expensive full-script ISEKAI fallback or a write back to config.
    ClassicNoSupportedSplit,
    ReusableBootstrapCandidate,
}
#[derive(Clone, Debug, Default)]
pub struct Snapshot {
    pub epoch: u64,
    pub requested_isekai: bool,
    pub candidates: BTreeMap<PathBuf, Candidate>,
    pub candidates_digest: BTreeMap<PathBuf, [u8;32]>,
}

impl Snapshot {
    pub fn disposition(&self, script:&Path)->Disposition{
        match (self.requested_isekai,self.candidates.get(script)){
            (true,Some(Candidate::Classic))=>Disposition::ClassicNoSupportedSplit,
            (true,Some(Candidate::Combined|Candidate::Split))=>Disposition::ReusableBootstrapCandidate,
            _=>Disposition::Classic,
        }
    }
}

/// Read-only live decision for one attested startup generation. Dispatch sees
/// only the flag, never the publisher's mutex or the file identity inputs.
#[derive(Clone)]
pub struct RoutePermit(Arc<AtomicBool>);
impl RoutePermit {
    #[allow(dead_code)]
    #[inline]
    pub fn allowed(&self)->bool{self.0.load(Ordering::Acquire)}
}
struct Binding { epoch:u64, file:PathBuf, code:[u8;32], permit:RoutePermit }

struct State {
    desired:u64,
    active:Option<Arc<Snapshot>>,
    binding:Option<Binding>,
}
impl Default for State {
    fn default()->Self{Self{desired:1,active:None,binding:None}}
}
impl State {
    fn fence(&mut self)->u64{
        if let Some(binding)=&self.binding{binding.permit.0.store(false,Ordering::Release);}
        self.active=None;
        self.desired=self.desired.checked_add(1).expect("deployment epoch exhausted");
        self.desired
    }
    fn publish_permit(&self){
        if let Some(b)=&self.binding{
            let allowed=self.active.as_ref().is_some_and(|s|{
                s.epoch==b.epoch&&s.requested_isekai&&s.candidates_digest.get(&b.file)==Some(&b.code)
            });
            b.permit.0.store(allowed,Ordering::Release);
        }
    }
}

#[derive(Clone, Default)]
pub struct Publication(Arc<Mutex<State>>);
impl Publication {
    // Called independently of the filesystem worker. It must not wait for a
    // scan or parser. A queued or running old pass cannot publish afterward.
    #[allow(dead_code)]
    pub fn refresh(&self)->u64{self.0.lock().unwrap().fence()}

    fn epoch(&self)->u64{self.0.lock().unwrap().desired}

    fn publish(&self,snapshot:Snapshot)->bool{
        let mut state=self.0.lock().unwrap();
        if state.desired!=snapshot.epoch{return false}
        state.active=Some(Arc::new(snapshot));
        state.publish_permit();
        true
    }

    pub fn snapshot(&self)->Option<Arc<Snapshot>>{self.0.lock().unwrap().active.clone()}

    // The caller has already authenticated a worker for this scope. Observing
    // source never creates a permit on its own. A second bind needs a fresh
    // owner, rather than recycling an obsolete capability.
    #[allow(dead_code)]
    pub fn bind_startup(&self,file:PathBuf,code:[u8;32])->io::Result<RoutePermit>{
        check_path(&file)?;
        let mut state=self.0.lock().map_err(|_|io::Error::other("observer unavailable"))?;
        if state.desired!=1||state.binding.is_some(){return Err(io::Error::other("startup binding unavailable"))}
        let permit=RoutePermit(Arc::new(AtomicBool::new(false)));
        state.binding=Some(Binding{epoch:1,file,code,permit:permit.clone()});
        state.publish_permit();
        Ok(permit)
    }
}

type Stamps = Vec<Option<Identity>>;

pub struct Observer {
    root: File,
    mode_path: PathBuf,
    routes: Vec<Entrypoint>,
    mode: Option<Identity>,
    opted: bool,
    seen: Vec<Stamps>,
    publication: Publication,
    last: Option<Arc<Snapshot>>,
}

impl Observer {
    #[cfg(test)]
    pub fn new(root: File, routes: Vec<Entrypoint>, publication: Publication) -> io::Result<Self> {
        Self::new_at(root,PathBuf::from("Madosho"),routes,publication)
    }

    pub fn new_at(root: File, mode_path: PathBuf, routes: Vec<Entrypoint>, publication: Publication) -> io::Result<Self> {
        check_path(&mode_path)?;
        if mode_path.file_name().and_then(|name|name.to_str())!=Some("Madosho"){
            return Err(io::Error::other("invalid local Madosho path"))
        }
        if !root.metadata()?.is_dir() || routes.is_empty() || routes.len() > MAX_PATHS {
            return Err(io::Error::other("invalid application observer scope"));
        }
        let mut unique = std::collections::BTreeSet::new();
        let mut budget = MAX_PATHS;
        for route in &routes {
            budget = budget.checked_sub(route.dependencies.len() + 1)
                .ok_or_else(|| io::Error::other("too many observed paths"))?;
            if !unique.insert(&route.file) { return Err(io::Error::other("duplicate entrypoint")); }
            for file in std::iter::once(&route.file).chain(&route.dependencies) { check_path(file)?; }
        }
        Ok(Self { root, mode_path, routes, mode: None, opted: false, seen: Vec::new(), publication, last: None })
    }

    // This owner-side pass is suitable for startup, a targeted filesystem
    // event or reconciliation of these bounded paths. There is no tree walk.
    pub fn reconcile(&mut self, mut inspect: impl FnMut(&[u8]) -> Candidate) -> bool {
        let start = self.publication.epoch();
        let mode_path = self.mode_path.as_path();
        let mode = stamp(&self.root, mode_path);
        let forced = self.last.as_ref().is_none_or(|s| s.epoch != start);
        let mode_changed = mode != self.mode;
        let opted = if forced || mode_changed {
            mode.and_then(|m| read_current(&self.root, mode_path, m, MODE_MAX)).is_some_and(|b| requested(&b))
        } else { self.opted };
        let seen: Vec<Stamps> = if opted {
            self.routes.iter().map(|r| {
                std::iter::once(&r.file).chain(&r.dependencies).map(|p| stamp(&self.root, p)).collect()
            }).collect()
        } else { Vec::new() };

        let changed = mode_changed || seen != self.seen;
        if !forced && !changed { return false; }
        let epoch = if forced { start } else {
            let mut state = self.publication.0.lock().unwrap();
            if state.desired != start { return false; }
            state.fence()
        };
        let mut snapshot = Snapshot { epoch, requested_isekai:opted, ..Snapshot::default() };
        for (i, route) in self.routes.iter().enumerate() {
            let result = if !opted { Candidate::Classic }
            else if !forced && !mode_changed && self.seen.get(i) == seen.get(i) {
                if let Some(last)=&self.last {
                    if let Some(digest)=last.candidates_digest.get(&route.file){
                        snapshot.candidates_digest.insert(route.file.clone(),*digest);
                    }
                    last.candidates.get(&route.file).copied().unwrap_or(Candidate::Classic)
                }else{Candidate::Classic}
            } else if seen[i].iter().all(Option::is_some) {
                read_current(&self.root, &route.file, seen[i][0].unwrap(), SOURCE_MAX)
                    .map(|b| {
                        let candidate=inspect(&b);
                        if candidate!=Candidate::Classic {
                            snapshot.candidates_digest.insert(route.file.clone(),Sha256::digest(&b).into());
                        }
                        candidate
                    }).unwrap_or(Candidate::Classic)
            } else { Candidate::Classic };
            snapshot.candidates.insert(route.file.clone(), result);
        }
        if stamp(&self.root, mode_path) != mode || (opted && self.routes.iter().zip(&seen).any(|(r, stamps)| {
            std::iter::once(&r.file).chain(&r.dependencies)
                .zip(stamps).any(|(p, s)| stamp(&self.root, p) != *s)
        })) { return false; }
        let last = Arc::new(snapshot.clone());
        if !self.publication.publish(snapshot) { return false; }
        self.last = Some(last);
        self.mode = mode;
        self.opted = opted;
        self.seen = seen;
        true
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::{fs, io::Write, process::{Command, Stdio}, sync::atomic::{AtomicUsize, Ordering}};

    static NEXT: AtomicUsize = AtomicUsize::new(0);
    struct App(PathBuf);
    impl App {
        fn new() -> Self {
            let path = std::env::temp_dir().join(format!("tensekai-admission-{}-{}", std::process::id(), NEXT.fetch_add(1, Ordering::Relaxed)));
            fs::create_dir(&path).unwrap();
            Self(path)
        }
        fn put(&self, file: &str, bytes: &str) {
            let tmp = self.0.join("new-file");
            fs::write(&tmp, bytes).unwrap();
            fs::rename(tmp, self.0.join(file)).unwrap();
        }
        fn watch(&self, routes: &[(&str, &[&str])], p: &Publication) -> Observer {
            Observer::new(File::open(&self.0).unwrap(), routes.iter().map(|(file, deps)| Entrypoint {
                file: (*file).into(), dependencies: deps.iter().map(|p| PathBuf::from(*p)).collect(),
            }).collect(), p.clone()).unwrap()
        }
    }
    impl Drop for App { fn drop(&mut self) { let _ = fs::remove_dir_all(&self.0); } }

    fn php(bytes: &[u8]) -> Candidate {
        let manifest = Path::new(env!("CARGO_MANIFEST_DIR"));
        let repo = if manifest.join("adapters/runtime").is_dir(){manifest}else{manifest.ancestors().nth(3).unwrap()};
        let inspector = repo.join("adapters/runtime/tools/inspect-entrypoint.php");
        let mut child = Command::new("php").arg(inspector)
            .arg("--")
            .stdin(Stdio::piped()).stdout(Stdio::piped()).spawn().unwrap();
        child.stdin.take().unwrap().write_all(bytes).unwrap();
        let out = child.wait_with_output().unwrap();
        assert!(out.status.success());
        match out.stdout.as_slice() {
            b"combined-candidate\n" => Candidate::Combined,
            b"split-candidate\n" => Candidate::Split,
            b"classic\n" => Candidate::Classic,
            _ => panic!("unexpected inspector output"),
        }
    }

    fn result(p: &Publication, route: &str) -> Candidate {
        p.snapshot().unwrap().candidates[Path::new(route)]
    }

    fn classic_only(_: &[u8]) -> Candidate { panic!("Classic must not inspect PHP") }

    #[test]
    fn madosho_and_targeted_changes_without_http_or_application_execution() {
        let a = App::new();
        let p = Publication::default();
        let source = format!(
            "<?php \\Tensekai\\Runtime::run(static function() {{ file_put_contents('{}', 'unexpected'); }}, static function() {{}});",
            a.0.join("effect").display());
        a.put("index.php", &source);
        a.put("other.php", &source);
        a.put("Adapter.lock", "revision 1");
        let mut o = a.watch(&[("index.php", &["Adapter.lock"]), ("other.php", &[])], &p);
        assert!(o.reconcile(classic_only));
        assert_eq!(result(&p, "index.php"), Candidate::Classic);
        a.put("Madosho", "isekai=false");
        assert!(o.reconcile(classic_only));
        a.put("Madosho", "isekai=true\nmode=classic");
        assert!(o.reconcile(classic_only));
        a.put("Madosho", "# test\nisekai = true\n");
        assert!(o.reconcile(php));
        assert_eq!(result(&p, "index.php"), Candidate::Combined);
        assert!(!a.0.join("effect").exists());

        a.put("unrelated.php", "<?php echo 'classic';");
        assert!(!o.reconcile(classic_only));
        a.put("Adapter.lock", "revision 2");
        let mut calls = 0;
        assert!(o.reconcile(|b| { calls += 1; php(b) }));
        assert_eq!(calls, 1);
        a.put("index.php", "<?php echo 'ordinary';");
        assert!(o.reconcile(php));
        assert_eq!(result(&p, "index.php"), Candidate::Classic);
        assert_eq!(result(&p, "other.php"), Candidate::Combined);
        let view=p.snapshot().unwrap();
        assert_eq!(view.disposition(Path::new("index.php")),Disposition::ClassicNoSupportedSplit);
        assert_eq!(view.disposition(Path::new("other.php")),Disposition::ReusableBootstrapCandidate);
        assert_eq!(view.disposition(Path::new("unrelated.php")),Disposition::Classic);
        assert_eq!(fs::read_to_string(a.0.join("Madosho")).unwrap(), "# test\nisekai = true\n");
        a.put("index.php", &source);
        assert!(o.reconcile(php));
        assert_eq!(p.snapshot().unwrap().disposition(Path::new("index.php")),Disposition::ReusableBootstrapCandidate);

        fs::remove_file(a.0.join("Madosho")).unwrap();
        assert!(o.reconcile(classic_only));
        assert_eq!(result(&p, "other.php"), Candidate::Classic);
        assert_eq!(p.snapshot().unwrap().disposition(Path::new("other.php")),Disposition::Classic);
        assert!(!a.0.join("effect").exists());
    }

    #[test]
    fn forced_refresh_fences_a_running_pass_and_leaves_other_app_untouched() {
        let a = App::new();
        let b = App::new();
        for app in [&a, &b] {
            app.put("Madosho", "mode=isekai");
            app.put("index.php", "old");
        }
        let pa = Publication::default();
        let pb = Publication::default();
        let mut oa = a.watch(&[("index.php", &[])], &pa);
        let mut ob = b.watch(&[("index.php", &[])], &pb);
        assert!(oa.reconcile(|_| Candidate::Combined));
        assert!(ob.reconcile(|_| Candidate::Combined));
        let other = pb.snapshot().unwrap();
        a.put("index.php", "intermediate");
        assert!(!oa.reconcile(|bytes| {
            assert_eq!(bytes, b"intermediate");
            pa.refresh();
            assert!(pa.snapshot().is_none());
            a.put("index.php", "new");
            pa.refresh();
            Candidate::Combined
        }));
        assert!(pa.snapshot().is_none());
        assert!(Arc::ptr_eq(&other, &pb.snapshot().unwrap()));
        assert!(oa.reconcile(|bytes| { assert_eq!(bytes, b"new"); Candidate::Split }));
        assert_eq!(result(&pa, "index.php"), Candidate::Split);
    }

    #[test]
    fn independently_scoped_madosho_in_one_satellite(){
        let app=App::new();
        for dir in ["api","api2"] {fs::create_dir(app.0.join(dir)).unwrap();}
        app.put("Madosho","isekai=true");
        app.put("api/Madosho","isekai=false");
        app.put("api2/Madosho","isekai=true");
        app.put("api/index.php","one");
        app.put("api2/index.php","two");
        let pa=Publication::default();
        let pb=Publication::default();
        let mut a=Observer::new_at(File::open(&app.0).unwrap(),"api/Madosho".into(),
            vec![Entrypoint{file:"api/index.php".into(),dependencies:vec![]}],pa.clone()).unwrap();
        let mut b=Observer::new_at(File::open(&app.0).unwrap(),"api2/Madosho".into(),
            vec![Entrypoint{file:"api2/index.php".into(),dependencies:vec![]}],pb.clone()).unwrap();
        let permit=pb.bind_startup("api2/index.php".into(),Sha256::digest(b"two").into()).unwrap();
        assert!(a.reconcile(classic_only));
        assert!(b.reconcile(|_|Candidate::Split));
        assert!(permit.allowed());
        let before=pb.snapshot().unwrap();
        app.put("api/Madosho","isekai=true");
        assert!(a.reconcile(|_|Candidate::Combined));
        assert!(!b.reconcile(classic_only));
        assert!(Arc::ptr_eq(&before,&pb.snapshot().unwrap()));
        assert!(permit.allowed());
        fs::remove_file(app.0.join("api/Madosho")).unwrap();
        assert!(a.reconcile(classic_only),"root opt-in must not be inherited");
        assert_eq!(result(&pa,"api/index.php"),Candidate::Classic);
        assert!(permit.allowed());
        app.put("api2/Madosho","isekai=false");
        assert!(b.reconcile(classic_only));
        assert!(!permit.allowed());
    }

    #[test]
    fn request_permit_is_revoked_before_reparse_and_never_reused(){
        let a=App::new();
        let p=Publication::default();
        let original=b"entry code";
        a.put("index.php",std::str::from_utf8(original).unwrap());
        a.put("Madosho","isekai=true");
        let mut o=a.watch(&[("index.php",&[])],&p);
        let gate=p.bind_startup("index.php".into(),Sha256::digest(original).into()).unwrap();
        assert!(!gate.allowed());
        assert!(o.reconcile(|_|Candidate::Combined));
        assert!(gate.allowed());
        a.put("index.php","replacement");
        assert!(o.reconcile(|_|{assert!(!gate.allowed());Candidate::Combined}));
        assert!(!gate.allowed());
        a.put("index.php",std::str::from_utf8(original).unwrap());
        assert!(o.reconcile(|_|Candidate::Combined));
        assert!(!gate.allowed(),"restoring equal bytes must not reuse an old worker");
        assert!(p.bind_startup("index.php".into(),Sha256::digest(original).into()).is_err());
    }

    #[test]
    fn managed_manifest_rejects_substitutions_without_executing_php(){
        let app=App::new();
        let code="<?php file_put_contents('must-not-run','x');";
        let dep="<?php echo 'dependency';";
        std::fs::create_dir(app.0.join("public")).unwrap();
        app.put("public/index.php",code);
        app.put("helper.php",dep);
        let d="a".repeat(64);
        let manifest=crate::deployment_scope::Manifest::parse(&format!(
          "schema=1\nrelease_sha256='{d}'\nruntime_sha256='{d}'\nentrypoint='public/index.php'\nentrypoint_sha256='{:x}'\n[dependencies]\n'helper.php'='{:x}'\n",
          Sha256::digest(code.as_bytes()),Sha256::digest(dep.as_bytes())
        )).unwrap();
        let pinned=File::open(&app.0).unwrap();
        assert!(prepare_managed_inputs(&pinned,&manifest).is_none());
        app.put("Madosho","isekai=true");
        let immutable=prepare_managed_inputs(&pinned,&manifest).unwrap();
        assert!(immutable.still_current(&pinned));
        assert_eq!(immutable.bytes_for(Path::new("public/index.php")).unwrap(),code.as_bytes());
        assert!(immutable.bytes_for(Path::new("unlisted.php")).is_none());
        assert!(immutable.bytes.try_clone().unwrap().write_all(b"overwrite").is_err());
        assert!(!app.0.join("must-not-run").exists());
        app.put("helper.php","changed");
        assert!(!immutable.still_current(&pinned));
        assert_eq!(immutable.bytes_for(Path::new("helper.php")).unwrap(),dep.as_bytes());
        assert!(prepare_managed_inputs(&pinned,&manifest).is_none());
        let other=App::new();
        other.put("helper.php",dep);
        std::fs::remove_file(app.0.join("helper.php")).unwrap();
        std::os::unix::fs::symlink(other.0.join("helper.php"),app.0.join("helper.php")).unwrap();
        assert!(prepare_managed_inputs(&pinned,&manifest).is_none());
        std::fs::remove_file(app.0.join("helper.php")).unwrap();
        app.put("helper.php",dep);
        assert!(!immutable.still_current(&pinned),"equal bytes in a new inode do not revive the old proof");
        assert!(prepare_managed_inputs(&pinned,&manifest).is_some());
        app.put("Madosho","isekai=false");
        assert!(prepare_managed_inputs(&pinned,&manifest).is_none());
    }

    #[test]
    fn managed_input_mode_is_local_to_approved_mount(){
        let app=App::new();
        fs::create_dir_all(app.0.join("public/api")).unwrap();
        fs::create_dir(app.0.join("private-api")).unwrap();
        app.put("public/api/index.php","fixture");
        app.put("Madosho","isekai=true");
        app.put("private-api/Madosho","isekai=false");
        let digest="a".repeat(64);
        let manifest=crate::deployment_scope::Manifest::parse(&format!(
            "schema=1\nrelease_sha256='{digest}'\nruntime_sha256='{digest}'\nentrypoint='public/api/index.php'\nentrypoint_sha256='{:x}'\n",
            Sha256::digest(b"fixture")
        )).unwrap();
        let root=File::open(&app.0).unwrap();
        let mode=Path::new("private-api/Madosho");
        assert!(prepare_managed_inputs_at(&root,&manifest,mode).is_none());
        app.put("private-api/Madosho","isekai=true");
        let inputs=prepare_managed_inputs_at(&root,&manifest,mode).unwrap();
        app.put("Madosho","isekai=false");
        assert!(inputs.still_current(&root));
        app.put("private-api/Madosho","isekai=false");
        assert!(!inputs.still_current(&root));
        assert!(prepare_managed_inputs_at(&root,&manifest,mode).is_none());
    }

    #[test]
    fn symlink_and_missing_dependency_do_not_reach_parser() {
        let a = App::new();
        let other = App::new();
        other.put("foreign.php", "never inspect");
        a.put("Madosho", "mode=isekai");
        a.put("index.php", "not eligible with missing dependency");
        std::os::unix::fs::symlink(other.0.join("foreign.php"), a.0.join("foreign.php")).unwrap();
        let p = Publication::default();
        let mut o = a.watch(&[("index.php", &["missing.lock"]), ("foreign.php", &[])], &p);
        assert!(o.reconcile(classic_only));
        assert_eq!(result(&p, "foreign.php"), Candidate::Classic);
    }
}
