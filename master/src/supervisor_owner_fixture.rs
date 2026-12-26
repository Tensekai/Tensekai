//! This test-only launcher is compiled inside the real supervisor module.
//! It owns a known CI Zend child, never reads site PHP and never routes traffic.
use crate::fixture_readiness::{self, AttestedOwner, ExpectedOwner, PinnedOwner};
use super::{buffer_owner_offer, PendingOwnerInput};
use std::{
    fs::{self, DirBuilder, File},
    io::{self, Read, Write},
    net::{TcpListener,TcpStream},
    os::{fd::AsRawFd, unix::{fs::{DirBuilderExt, MetadataExt}, net::{UnixDatagram, UnixListener, UnixStream}, process::CommandExt}},
    path::{Path, PathBuf},
    process::{Child, Command, Stdio},
    thread,
    time::{Duration, Instant},
};

struct Scratch(PathBuf);
impl Drop for Scratch {
    fn drop(&mut self) { let _ = fs::remove_dir_all(&self.0); }
}

// Matched timing profile only; qualification remains single-owner and unaccelerated.
const WORDPRESS_PERF_INI: &str = "opcache.enable=1\nopcache.enable_cli=1\nopcache.validate_timestamps=0\nopcache.file_update_protection=0\nopcache.memory_consumption=128\nopcache.jit=tracing\nopcache.jit_buffer_size=128M\nmemory_limit=128M\nmax_execution_time=0\nmax_input_time=-1\ndisplay_errors=0\nlog_errors=1\nvariables_order=GPCS\nrealpath_cache_size=0\nsession.auto_start=0\ndate.timezone=UTC\n";

fn launch_fixture(
    binary: &Path, libraries: &Path, dir: &Path, output: &Path, tag: &str, generation:u64,
    wordpress:Option<&Path>,
) -> io::Result<Spawned> {
    DirBuilder::new().mode(0o700).create(dir)?;
    let ini = dir.join("php.ini");
    fs::write(&ini, "opcache.enable=0\nopcache.enable_cli=0\nsession.auto_start=0\ndisplay_errors=0\n")?;
    let endpoint = dir.join("ready.sock");
    let data = dir.join("dispatch.sock");
    let listener = UnixListener::bind(&endpoint)?;
    listener.set_nonblocking(true)?;
    let reserved = TcpListener::bind(("127.0.0.1", 0))?;
    let port = reserved.local_addr()?.port();
    let outputs = output.parent().ok_or_else(|| io::Error::other("missing fixture results"))?;
    let mut ids = Vec::new();
    File::open(outputs.join(format!("supervisor-{tag}-expected.bin")))?.take(65).read_to_end(&mut ids)?;
    if ids.len()!=64 {return Err(io::Error::other("invalid fixture launch identities"))}
    let scope: [u8;32] = ids[..32].try_into().unwrap();
    let source: [u8;32] = ids[32..].try_into().unwrap();
    let mut packet = Vec::new();
    File::open(outputs.join(format!("supervisor-{tag}-offer.bin")))?.take(4203).read_to_end(&mut packet)?;
    // Replay only the captured synthetic fixture datagram through the shared
    // supervisor code. No Python-created memfd is given to this native owner.
    let (parent, upstream) = UnixDatagram::pair()?;
    upstream.set_write_timeout(Some(Duration::from_millis(250)))?;
    let (send, pending) = PendingOwnerInput::channel();
    if upstream.send(&packet)? != packet.len() {return Err(io::Error::other("short fixture packet"))}
    use crate::admission_scope::OwnerProfile;
    let profile=if wordpress.is_some(){OwnerProfile::WordPressEarlyFrontend}else{OwnerProfile::Literal};
    buffer_owner_offer(parent,scope,source,profile,send)?;
    let input = pending._receiver.try_recv().map_err(io::Error::other)?;
    let fd = wordpress.is_none().then(||input.as_raw_fd());
    let hex = |b: [u8; 32]| b.iter().map(|n| format!("{n:02x}")).collect::<Vec<_>>().join("");
    let log = File::create(output)?;
    let parent = std::process::id() as libc::pid_t;
    let mut cmd = Command::new(binary);
    let perf=wordpress.is_some() && std::env::var("TENSEKAI_CI_WP_PERFORMANCE").as_deref()==Ok("1");
    cmd.arg(port.to_string()).arg(&ini).arg(if perf {"4"}else{"1"})
        .env_clear().current_dir(dir)
        // Native fixture independently refuses to start outside CI. The test
        // entry point verifies this before constructing the cleared child env.
        .env("GITHUB_ACTIONS", "true")
        .env("PHP_INI_SCAN_DIR", "").env("USE_ZEND_ALLOC", "1")
        .env("LD_LIBRARY_PATH", libraries)
        .env("TENSEI_REQUIRE_VERIFIED_FIXTURE", "1")
        .env("TENSEI_RESET_MODE", "tracked-verified").env("TENSEI_TRACKED_EPOCH", "1")
        .env("TENSEI_FIXTURE_GENERATION", generation.to_string())
        .env("TENSEI_FIXTURE_SCOPE", hex(scope)).env("TENSEI_FIXTURE_CODE", hex(source))
        .env("TENSEI_FIXTURE_READY_SOCKET", &endpoint)
        .env("TENSEI_FIXTURE_DATA_SOCKET", &data)
        .stdin(Stdio::null()).stdout(log.try_clone()?).stderr(log);
    if let Some(root)=wordpress{
        use sha2::{Digest,Sha256};
        let parsed=crate::managed_plan_wire::Offer::read_owner_input(&input,scope,source)?;
        if !profile.accepts_offer(&parsed.plan)||Sha256::digest(fs::read(root.join("index.php"))?).as_slice()!=source.as_slice(){
            return Err(io::Error::other("fixture WordPress release does not match approved offer"));
        }
        let repo=Path::new(env!("CARGO_MANIFEST_DIR")).parent().unwrap();
        // Literal-plan descriptors are not passed to this executor. Choose
        // only repository-owned bootstrap code matching the checked recipe.
        for (relative,built) in [
            ("experiments/isekai-memory/retired-wordpress-adapter/src/Frontend.php",include_bytes!("../../experiments/isekai-memory/retired-wordpress-adapter/src/Frontend.php").as_slice()),
            ("experiments/isekai-memory/wordpress-early-bootstrap.php",include_bytes!("../../experiments/isekai-memory/wordpress-early-bootstrap.php").as_slice()),
            ("experiments/isekai-memory/wordpress-early-dispatch.php",include_bytes!("../../experiments/isekai-memory/wordpress-early-dispatch.php").as_slice()),
        ]{
            if fs::read(repo.join(relative))?!=built{
                return Err(io::Error::other("fixture adapter differs from its compiled recipe"));
            }
        }
        cmd.env("TENSEI_CI_PRIVATE_ONLY","1")
            .env("TENSEI_APP",root).env("TENSEI_BOOTSTRAP",repo.join("experiments/isekai-memory/wordpress-early-bootstrap.php"));
        if std::env::var("TENSEKAI_CI_WP_HTTP_COMPARE").as_deref()==Ok("1"){
            fs::write(&ini,"memory_limit=128M\nmax_execution_time=0\nmax_input_time=-1\nopcache.enable=0\nopcache.enable_cli=0\nsession.auto_start=0\nvariables_order=GPCS\ndisplay_errors=0\nlog_errors=1\nrealpath_cache_size=0\n")?;
            cmd.env("TENSEI_CI_WORDPRESS_EARLY_HTTP","1")
                .env("TENSEI_DISPATCH_SCRIPT",repo.join("experiments/isekai-memory/wordpress-early-dispatch.php"))
                .env("TENSEI_SCRIPT_SHUTDOWN","1").env("TENSEI_TRACKED_EPOCH","1")
                .env("TENSEI_NATIVE_COPY","block256").env("TENSEI_MAP_COPY","block256")
                .env("TENSEI_SCAN_VEC","128");
            if perf {
                let hosting=std::env::var("TENSEKAI_CI_WP_HOSTING_NEXT").as_deref()==Ok("1");
                let realpath=hosting&&std::env::var("TENSEKAI_CI_WP_BENCH_REALPATH").as_deref()==Ok("1");
                let policy=if realpath {WORDPRESS_PERF_INI.replace("realpath_cache_size=0","realpath_cache_size=4M")}else{WORDPRESS_PERF_INI.to_owned()};
                fs::write(&ini,policy)?;
                if hosting {cmd.env("TENSEI_CI_WP_SAMPLE_TRACE","1");}
                if realpath {cmd.env("TENSEI_CI_WP_REALPATH","1");}
                cmd.env("TENSEI_CI_WP_BENCH_MULTI","1")
                    .env("TENSEI_TRACKED_EPOCH","128")
                    .env("TENSEKAI_EXPERIMENTAL_FIXED32_ACCELERATOR","1");
            }
        }
    }else if let Some(fd)=fd{
        cmd.env("TENSEI_CI_MANAGED_PLAN_FRAME","1").env("TENSEI_CI_NEUTRAL_PLAN_FD",fd.to_string())
            .env("TENSEI_BOOTSTRAP",dir.join("must-not-be-read.php"));
    }

    unsafe {
        cmd.pre_exec(move || {
            if libc::prctl(libc::PR_SET_PDEATHSIG, libc::SIGKILL) < 0 {
                return Err(io::Error::last_os_error());
            }
            if libc::getppid() != parent {
                return Err(io::Error::from_raw_os_error(libc::ESRCH));
            }
            if let Some(fd)=fd{
                if libc::fcntl(fd, libc::F_SETFD, 0) < 0 {
                    return Err(io::Error::last_os_error());
                }
            }
            Ok(())
        });
    }
    // WordPress must not bind TCP. Holding this reservation makes an
    // accidental bind fail before the native worker can attest.
    let tcp_reservation=if wordpress.is_some(){Some(reserved)}else{drop(reserved);None};
    let child = cmd.spawn()?;
    drop(input);

    let expect = ExpectedOwner {
        pid: child.id(), uid: unsafe { libc::geteuid() }, gid: unsafe { libc::getegid() },
        port:if wordpress.is_some(){0}else{port}, generation, scope, code: source,
    };
    Ok(Spawned{child,listener,data,expect,_tcp_reservation:tcp_reservation,fixture_port:port})
}

struct Spawned {
    child:Child, listener:UnixListener, data:PathBuf, expect:ExpectedOwner,
    _tcp_reservation:Option<TcpListener>,fixture_port:u16,
}
impl Spawned {
    fn verify(self)->io::Result<Verified>{
        let mut child=self;
        let pinned=PinnedOwner::pin(child.expect,child.data.clone())?;
        let receipt=wait_for_receipt(&child.listener,&mut child.child)?;
        let owner=pinned.attest(receipt)?;
        Ok(Verified(child,owner))
    }
    fn stop_drained(&mut self)->io::Result<()>{
        if self.child.try_wait()?.is_some(){return Err(io::Error::other("owner exited before drain"))}
        if unsafe{libc::kill(self.child.id() as libc::pid_t,libc::SIGTERM)}!=0{return Err(io::Error::last_os_error())}
        let deadline=Instant::now()+Duration::from_secs(40);
        while Instant::now()<deadline{
            if let Some(status)=self.child.try_wait()?{
                return if status.success(){Ok(())}else{Err(io::Error::other(format!("owner drain failed: {status}")))};
            }
            thread::sleep(Duration::from_millis(50));
        }
        self.stop()?;
        Err(io::Error::other("owner drain timeout"))
    }
    fn stop(&mut self)->io::Result<()>{
        if self.child.try_wait()?.is_none(){self.child.kill()?;}
        self.child.wait()?;
        Ok(())
    }
}
impl Drop for Spawned{
    fn drop(&mut self){let _=self.stop();}
}
struct Verified(Spawned,AttestedOwner);
impl Verified{
    fn post(&self,body:&str,state:serde_json::Value)->io::Result<()>{
        fixture_post(self.1.connect()?,body,state)
    }
}

fn fixture_post(mut stream: UnixStream, body: &str, state:serde_json::Value) -> io::Result<()> {
    stream.set_read_timeout(Some(Duration::from_secs(2)))?;
    stream.set_write_timeout(Some(Duration::from_secs(2)))?;
    write!(stream, "POST /probe/ HTTP/1.1\r\nHost: fixture.test\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{}", body.len(), body)?;
    let mut response = String::new();
    stream.take(4097).read_to_string(&mut response)?;
    if response.len()>4096 {return Err(io::Error::other("fixture response limit"))}
    let (headers, payload) = response.split_once("\r\n\r\n").ok_or_else(||io::Error::other("missing fixture response"))?;
    if !headers.starts_with("HTTP/1.1 200 ") {
        return Err(io::Error::other(format!("fixture HTTP status: {headers}")));
    }
    let received:serde_json::Value = serde_json::from_str(payload).map_err(io::Error::other)?;
    if received != serde_json::json!([body,1,state]) {
        return Err(io::Error::other(format!("fixture response not restored: {received}")));
    }
    Ok(())
}

fn wait_for_receipt(listener: &UnixListener, child: &mut Child) -> io::Result<UnixStream> {
    let limit = Instant::now() + Duration::from_secs(if std::env::var("TENSEKAI_CI_WP_PERFORMANCE").as_deref()==Ok("1"){240}else{25});
    while Instant::now() < limit {
        if child.try_wait()?.is_some() {
            return Err(io::Error::other("native owner exited before readiness"));
        }
        match listener.accept() {
            Ok((peer, _)) => return Ok(peer),
            Err(e) if e.kind() == io::ErrorKind::WouldBlock => thread::sleep(Duration::from_millis(20)),
            Err(e) => return Err(e),
        }
    }
    Err(io::ErrorKind::TimedOut.into())
}

#[test]
#[ignore = "needs the pinned native SDK build in the snapshot CI job"]
fn native_owner_started_and_attested_by_supervisor() {
    assert_eq!(std::env::var("GITHUB_ACTIONS").as_deref(), Ok("true"));
    let binary = fs::canonicalize(std::env::var_os("TENSEKAI_CI_VERIFIED_OWNER_BINARY").unwrap()).unwrap();
    let libraries = fs::canonicalize(std::env::var_os("TENSEI_FIXTURE_LIBDIR").unwrap()).unwrap();
    let outputs = fs::canonicalize(std::env::var_os("TENSEKAI_CI_OWNER_TEST_OUTPUT").unwrap()).unwrap();
    let metadata = binary.metadata().unwrap();
    assert!(metadata.is_file() && metadata.mode() & 0o6022 == 0);
    assert!(metadata.uid() == unsafe { libc::geteuid() });
    assert_ne!(unsafe { libc::geteuid() }, 0, "fixture must never allow a root child");
    let mut entropy = [0u8; 16];
    getrandom::getrandom(&mut entropy).unwrap();
    let salt = entropy.iter().map(|n| format!("{n:02x}")).collect::<Vec<_>>().join("");
    let dir = PathBuf::from(format!("/tmp/tk-owner-{salt}"));
    DirBuilder::new().mode(0o700).create(&dir).unwrap();
    let _scratch = Scratch(dir.clone());
    let log = outputs.join("rust-supervisor-owner.log");
    let next_log = outputs.join("rust-supervisor-next-owner.log");
    let result=(||->io::Result<()>{
        let mut active=launch_fixture(&binary,&libraries,&dir.join("old"),&log,"native",1,None)?.verify()?;
        active.post("first-managed",serde_json::json!(["ready",1]))?;
        let pending=launch_fixture(&binary,&libraries,&dir.join("next"),&next_log,"next",2,None)?;
        assert_ne!(active.0.expect.scope,pending.expect.scope);
        assert_ne!(active.0.expect.code,pending.expect.code);
        assert_ne!(active.0.expect.pid,pending.expect.pid);
        // Keep selecting the old fixture until the successor attests.
        active.post("while-candidate-pending",serde_json::json!(["ready",1]))?;
        let next=pending.verify()?;
        let mut retired=std::mem::replace(&mut active,next);
        active.post("first-after-swap",serde_json::json!(["replacement",2]))?;
        active.post("second-after-swap",serde_json::json!(["replacement",2]))?;
        retired.0.stop()?;
        if UnixStream::connect(&retired.0.data).is_ok(){
            return Err(io::Error::other("retired owner still accepts connections"));
        }
        active.post("after-old-exit",serde_json::json!(["replacement",2]))?;
        Ok(())
    })();
    let evidence = fs::read_to_string(&log).unwrap_or_default();
    let next_evidence = fs::read_to_string(&next_log).unwrap_or_default();
    assert!(result.is_ok(), "owner swap failed: {result:?}\n{evidence}\n{next_evidence}");
    for log in [&evidence,&next_evidence]{
        assert!(log.contains("TENSEI_LITERAL_STATE_SEEDED owner=0"));
        assert!(log.contains("TENSEI_VERIFIED_FIXTURE_READY owner=0"));
    }
    println!("TENSEKAI_REAL_OFFER_SUPERVISOR_NATIVE_OWNER_READY_OK");
    println!("TENSEKAI_SUPERVISOR_NATIVE_FIRST_POST_AND_RESTORE_OK");
    println!("TENSEKAI_SUPERVISOR_NATIVE_GENERATION_SWAP_OK");
}

#[test]
#[ignore = "needs stock WordPress and pinned native SDK in the snapshot CI job"]
fn wordpress_early_adapter_attested_before_site_boot(){
    assert_eq!(std::env::var("GITHUB_ACTIONS").as_deref(),Ok("true"));
    assert_ne!(unsafe{libc::geteuid()},0);
    let path=|name|fs::canonicalize(std::env::var_os(name).unwrap()).unwrap();
    let binary=path("TENSEKAI_CI_VERIFIED_OWNER_BINARY");
    let libraries=path("TENSEI_FIXTURE_LIBDIR");
    let outputs=path("TENSEKAI_CI_OWNER_TEST_OUTPUT");
    let app=path("TENSEKAI_CI_MANAGED_WORDPRESS");
    let mut entropy=[0u8;16];
    getrandom::getrandom(&mut entropy).unwrap();
    let label=entropy.iter().map(|n|format!("{n:02x}")).collect::<Vec<_>>().join("");
    let root=PathBuf::from(format!("/tmp/tk-wp-owner-{label}"));
    DirBuilder::new().mode(0o700).create(&root).unwrap();
    let _scratch=Scratch(root.clone());
    let log=outputs.join("rust-supervisor-wordpress-owner.log");
    let result=launch_fixture(&binary,&libraries,&root.join("worker"),&log,"wordpress",1,Some(&app))
        .and_then(Spawned::verify);
    let evidence=fs::read_to_string(&log).unwrap_or_default();
    let mut owner=result.unwrap_or_else(|e|panic!("WordPress early owner refused: {e}\n{evidence}"));
    assert!(evidence.contains("TENSEI_VERIFIED_FIXTURE_READY owner=0"));
    assert!(!evidence.contains("TENSEI_LITERAL_STATE_SEEDED"));
    assert!(!app.join("unexpected-managed-wordpress-bootstrap").exists());
    if std::env::var("TENSEKAI_CI_WP_HTTP_COMPARE").as_deref()==Ok("1"){
        compare_wordpress_http(&owner,&outputs).unwrap_or_else(|e|panic!("WordPress HTTP comparison failed: {e}\n{}",fs::read_to_string(&log).unwrap_or_default()));
        assert!(app.join("unexpected-managed-wordpress-bootstrap").exists());
        println!("TENSEKAI_MANAGED_WORDPRESS_HTTP_CLASSIC_PARITY_OK");
        mixed_wordpress(&mut owner,&app,&root,&outputs)
            .unwrap_or_else(|e|panic!("mixed WordPress dispatch failed: {e}"));
        println!("TENSEKAI_MANAGED_WORDPRESS_MIXED_CLASSIC_ISEKAI_OK");
        println!("TENSEKAI_WORDPRESS_REAL_GATEWAY_CI_ONLY_OK");
    }
    owner.0.stop().unwrap();
    println!("TENSEKAI_MANAGED_WORDPRESS_EARLY_OWNER_READY_NO_SITE_BOOT_OK");
}

fn wp_http(worker:&Verified, target:&str, headers:&str)->io::Result<(u16,String,String)>{
    let mut sock=worker.1.connect()?;
    sock.set_read_timeout(Some(Duration::from_secs(10)))?;
    sock.set_write_timeout(Some(Duration::from_secs(5)))?;
    write!(sock,"GET {target} HTTP/1.1\r\nHost: fixture.test\r\n{headers}Connection: close\r\n\r\n")?;
    let mut response=String::new();
    sock.take(65_537).read_to_string(&mut response)?;
    if response.len()>65_536 {return Err(io::Error::other("WordPress fixture response too large"))}
    let (head,body)=response.split_once("\r\n\r\n").ok_or_else(||io::Error::other("missing HTTP header/body boundary"))?;
    let status=head.split_ascii_whitespace().nth(1).and_then(|s|s.parse().ok()).ok_or_else(||io::Error::other("missing status"))?;
    Ok((status,head.to_owned(),body.to_owned()))
}

fn compare_wordpress_http(worker:&Verified,outputs:&Path)->io::Result<()>{
    use std::collections::{BTreeMap,HashMap};
    let stock: BTreeMap<String,serde_json::Value> =
        serde_json::from_slice(&fs::read(outputs.join("wordpress-stock/native-reference.json"))?).map_err(io::Error::other)?;
    if stock.len()!=5{return Err(io::Error::other("stock WordPress suite is incomplete"))}
    let mut first_boot=None;
    for _ in 0..2{
        for (uri,reference) in &stock{
            let query=uri.strip_prefix('/').filter(|s|s.is_empty()||s.starts_with('?'))
                .ok_or_else(||io::Error::other("fixture path outside approved scope"))?;
            let (status,head,body)=wp_http(worker,&format!("/__sandbox/frontend{query}"),"")?;
            let headers:HashMap<_,_>=head.lines().skip(1).filter_map(|s|s.split_once(':'))
                .map(|(k,v)|(k.to_ascii_lowercase(),v.trim())).collect();
            if reference["status"].as_u64()!=Some(status as u64)
                || reference["content_type"].as_str()!=headers.get("content-type").copied()
                || reference["location"].as_str()!=headers.get("location").copied()
                || reference["body"].as_str()!=Some(body.as_str())
            {
                return Err(io::Error::other(format!("Classic response mismatch for {uri}, got {status}")));
            }
            let boot=headers.get("x-tensekai-boot").ok_or_else(||io::Error::other("missing early boot identity"))?;
            if first_boot.get_or_insert_with(||boot.to_string()).as_str()!=*boot{
                return Err(io::Error::other("early boot identity changed"));
            }
        }
    }
    for (path,headers) in [("/wp-admin/",""),("/__sandbox/frontend","Cookie: ci_demo=1\r\n"),
        ("/__sandbox/frontend","Authorization: Bearer fixture\r\n"),
        ("/__sandbox/frontend?rest_route=%2Fwp%2Fv2%2Fposts",""),
        ("/__sandbox/frontend?s=one&s=two",""),
        ("/__sandbox/frontend","Range: bytes=0-10\r\n")]{
        if wp_http(worker,path,headers)?.0!=404{return Err(io::Error::other("unqualified request was not rejected by the fixture"))}
    }
    let sql=Command::new("docker").args(["exec","tensekai-wp-ci-db","mysql","-h127.0.0.1","-P13306",
        "-uwordpress","-ptensekai-ci-fixture-only","wordpress","-N","-e",
        "SELECT uri, COUNT(*) FROM tensekai_wp_shutdown GROUP BY uri"]).output()?;
    if !sql.status.success(){return Err(io::Error::other("WordPress external shutdown audit unavailable"))}
    let audit=std::str::from_utf8(&sql.stdout).map_err(io::Error::other)?;
    let got:BTreeMap<_,_>=audit.lines().filter_map(|line|line.split_once('\t')).collect();
    let expected:BTreeMap<_,_>=stock.keys().map(|uri|(uri.as_str(),"2")).collect();
    if got!=expected{return Err(io::Error::other(format!("WordPress shutdown count mismatch: {got:?}")))}
    Ok(())
}

struct ClassicFixture(Child);
impl Drop for ClassicFixture{
    fn drop(&mut self){
        if matches!(self.0.try_wait(),Ok(None)){let _=self.0.kill();}
        let _=self.0.wait();
    }
}

fn start_gateway(app:&Path,dir:&Path,outputs:&Path,worker:Option<&Verified>,bench:bool)->io::Result<ClassicFixture>{
    let bin=fs::canonicalize(std::env::var_os("TENSEKAI_CI_CLASSIC_GATEWAY")
        .ok_or_else(||io::Error::other("missing Classic binary"))?)?;
    let app_root=app.parent().unwrap();
    let public=app.file_name().unwrap().to_string_lossy();
    let ini=dir.join("classic.ini");
    fs::write(&ini,"memory_limit=128M\nopcache.enable=0\nopcache.enable_cli=0\ndisplay_errors=0\nlog_errors=1\n")?;
    let perf=bench && std::env::var("TENSEKAI_CI_WP_PERFORMANCE").as_deref()==Ok("1");
    if perf {
        let hosting=std::env::var("TENSEKAI_CI_WP_HOSTING_NEXT").as_deref()==Ok("1");
        let policy=if hosting&&worker.is_none(){WORDPRESS_PERF_INI.replace("realpath_cache_size=0","realpath_cache_size=4M")}else{WORDPRESS_PERF_INI.to_owned()};
        fs::write(&ini,policy)?;
    }
    let config=dir.join("classic.toml");
    let q=|s:&str|serde_json::json!(s).to_string();
    fs::write(&config,format!("[server]\nlisten=\"127.0.0.1:18080\"\nphp_threads={}\n[application]\nroot={}\npublic={}\n[php]\nini={}\nentrypoints=[\"/index.php\",\"/wp-login.php\",\"/wp-admin/index.php\"]\npersistent=false\npersistent_auto=false\n",
        // The private snapshot bridge admits exactly one Classic fallback thread.
        // Isekai serves the timed routes through its four separately attested owners.
        if perf && worker.is_none() {4}else{1},q(&app_root.to_string_lossy()),q(&public),q(&ini.to_string_lossy())))?;
    if bench && !perf{
        fs::OpenOptions::new().append(true).open(&ini)?.write_all(
            b"max_execution_time=0\nmax_input_time=-1\nvariables_order=GPCS\nrealpath_cache_size=0\nsession.auto_start=0\n")?;
    }
    let log=File::create(outputs.join("rust-supervisor-wordpress-gateway.log"))?;
    let mut cmd=Command::new(bin);
    cmd.arg("--config").arg(&config).env_clear()
        .env("GITHUB_ACTIONS","true")
        .current_dir(dir).stdin(Stdio::null()).stdout(log.try_clone()?).stderr(log);
    let ready=if let Some(worker)=worker{
        let port=worker.0.fixture_port;
        let inflight=if bench {128}else{32};
        // The disposable timing arm gets a larger queue deadline.
        // Qualification and deployed gateway settings remain unchanged.
        let timeout_ms=if bench {60000}else{5000};
        let extra=format!("[proxy]\nmax_inflight={inflight}\nconnect_timeout_ms=800\ntimeout_ms={timeout_ms}\npool_idle_per_route=0\n[[proxy.routes]]\nprefix=\"/__sandbox/\"\naddress=\"127.0.0.1:{port}\"\nhost=\"fixture.test\"\n");
        fs::OpenOptions::new().append(true).open(&config)?.write_all(extra.as_bytes())?;
        let (tx,rx)=UnixStream::pair()?;
        fixture_readiness::write(tx,worker.1.receipt())?;
        let fd=rx.as_raw_fd();
        let scope=worker.0.expect.scope.iter().map(|n|format!("{n:02x}")).collect::<String>();
        cmd.env("TENSEKAI_CI_SNAPSHOT_BRIDGE","wordpress")
            .env("TENSEKAI_CI_SNAPSHOT_READY_FD",fd.to_string())
            .env("TENSEKAI_CI_SNAPSHOT_SCOPE",scope)
            .env("TENSEKAI_CI_SNAPSHOT_SOCKET",&worker.0.data);
        unsafe{cmd.pre_exec(move||{
            if libc::fcntl(fd,libc::F_SETFD,0)<0{return Err(io::Error::last_os_error())}
            Ok(())
        });}
        Some(rx)
    }else{None};
    let mut child=ClassicFixture(cmd.spawn()?);
    drop(ready);
    let limit=Instant::now()+Duration::from_secs(12);
    while Instant::now()<limit{
        if child.0.try_wait()?.is_some(){return Err(io::Error::other("Classic gateway exited"))}
        if TcpStream::connect(("127.0.0.1",18080)).is_ok(){return Ok(child)}
        thread::sleep(Duration::from_millis(25));
    }
    Err(io::ErrorKind::TimedOut.into())
}

fn gateway_get(target:&str,cookie:bool)->io::Result<(u16,String,String)>{
    let mut socket=TcpStream::connect(("127.0.0.1",18080))?;
    socket.set_read_timeout(Some(Duration::from_secs(10)))?;
    socket.set_write_timeout(Some(Duration::from_secs(5)))?;
    let headers=if cookie{"Cookie: ci_reader=1\r\n"}else{""};
    write!(socket,"GET {target} HTTP/1.1\r\nHost: 127.0.0.1:18080\r\n{headers}Connection: close\r\n\r\n")?;
    let mut response=String::new();
    let cap=if std::env::var("TENSEKAI_CI_WP_HOSTING_NEXT").as_deref()==Ok("1"){262_144}else{65_536};
    socket.take((cap+1) as u64).read_to_string(&mut response)?;
    if response.len()>cap{return Err(io::Error::other("Classic response limit"))}
    let (head,body)=response.split_once("\r\n\r\n").ok_or_else(||io::Error::other("missing Classic response"))?;
    let status=head.split_ascii_whitespace().nth(1).and_then(|s|s.parse().ok()).ok_or_else(||io::Error::other("missing Classic status"))?;
    Ok((status,head.to_owned(),body.to_owned()))
}

fn shutdown_total()->io::Result<u64>{
    let sql=Command::new("docker").args(["exec","tensekai-wp-ci-db","mysql","-h127.0.0.1","-P13306",
        "-uwordpress","-ptensekai-ci-fixture-only","wordpress","-N","-e","SELECT COUNT(*) FROM tensekai_wp_shutdown"]).output()?;
    if !sql.status.success(){return Err(io::Error::other("shutdown audit unavailable"))}
    String::from_utf8_lossy(&sql.stdout).trim().parse().map_err(io::Error::other)
}

fn mixed_wordpress(worker:&mut Verified,app:&Path,dir:&Path,outputs:&Path)->io::Result<()>{
    let _gateway=start_gateway(app,dir,outputs,Some(worker),false)?;
    let marker=|head:&str|head.lines().any(|s|s.to_ascii_lowercase().starts_with("x-tensekai-boot:"));
    for (target,cookie,want) in [
        ("/wp-login.php",false,"user_login"),
        ("/?rest_route=/wp/v2/posts&per_page=3&_fields=id,title",false,"TensekaiFixture"),
        ("/?s=TensekaiFixture",true,"TensekaiFixture"),
    ]{
        let (status,head,body)=gateway_get(target,cookie)?;
        if status!=200||marker(&head)||!body.contains(want){
            return Err(io::Error::other(format!("wrong Classic result for {target}: {status}")));
        }
    }
    let (status,head,_)=gateway_get("/wp-admin/index.php",false)?;
    if !matches!(status,301|302|303|307|308)||marker(&head)||!head.contains("wp-login.php"){
        return Err(io::Error::other(format!("Classic admin did not redirect to login: {status}")));
    }
    let (status,head,body)=gateway_get("/?s=TensekaiFixture",false)?;
    if status!=200||!marker(&head)||!body.contains("TensekaiFixture"){
        return Err(io::Error::other("supported anonymous request did not reach Isekai"));
    }
    let before=shutdown_total()?;
    if gateway_get("/__sandbox/frontend",false)?.0!=404||shutdown_total()?!=before{
        return Err(io::Error::other("private fixture route was directly addressable"));
    }
    worker.0.stop()?;
    if !matches!(gateway_get("/",false)?.0,502|503|504)||shutdown_total()?!=before{
        return Err(io::Error::other("retired Isekai dispatch was retried or produced an effect"));
    }
    let (status,head,_)=gateway_get("/wp-login.php",false)?;
    if status!=200||marker(&head){return Err(io::Error::other("Classic depended on retired owner"))}
    Ok(())
}

#[test]
#[ignore = "benchmark-only runner; requires disposable stock WordPress and pinned SDK"]
fn wordpress_comparison_serve_one_arm(){
    assert_eq!(std::env::var("GITHUB_ACTIONS").as_deref(),Ok("true"));
    assert_ne!(unsafe{libc::geteuid()},0);
    let mode=std::env::var("TENSEKAI_CI_WP_BENCH_ARM").expect("missing benchmark arm");
    assert!(matches!(mode.as_str(),"classic"|"isekai"));
    let path=|name|fs::canonicalize(std::env::var_os(name).unwrap()).unwrap();
    let app=path("TENSEKAI_CI_MANAGED_WORDPRESS");
    let outputs=path("TENSEKAI_CI_OWNER_TEST_OUTPUT");
    let mu=app.join("wp-content/mu-plugins");
    let plugins=fs::read_dir(&mu).unwrap().collect::<Result<Vec<_>,_>>().unwrap();
    assert!(plugins.len()==1&&plugins[0].file_name()=="tensekai-ci-request-marker.php",
        "timing permits only the shared request marker, not shutdown canary DB writes");
    let stop=outputs.join("stop-wordpress-bench-arm");
    assert!(!stop.exists(),"each arm needs a fresh output directory");
    let mut entropy=[0u8;16];
    getrandom::getrandom(&mut entropy).unwrap();
    let label=entropy.iter().map(|n|format!("{n:02x}")).collect::<String>();
    let root=PathBuf::from(format!("/tmp/tk-wp-bench-{label}"));
    DirBuilder::new().mode(0o700).create(&root).unwrap();
    let _scratch=Scratch(root.clone());
    let mut owner=if mode=="isekai"{
        assert_eq!(std::env::var("TENSEKAI_CI_WP_HTTP_COMPARE").as_deref(),Ok("1"));
        let binary=path("TENSEKAI_CI_VERIFIED_OWNER_BINARY");
        let libraries=path("TENSEI_FIXTURE_LIBDIR");
        Some(launch_fixture(&binary,&libraries,&root.join("worker"),
            &outputs.join("wordpress-bench-owner.log"),"wordpress",1,Some(&app))
            .and_then(Spawned::verify).expect("benchmark owner could not be attested"))
    }else{None};
    if owner.is_some() && std::env::var("TENSEKAI_CI_WP_PERFORMANCE").as_deref()==Ok("1") {
        let log=fs::read_to_string(outputs.join("wordpress-bench-owner.log")).unwrap();
        for id in 0..4 {let expected=format!("TENSEKAI_WP_BENCH_OWNER_READY id={id}"); assert!(log.lines().any(|line|line==expected.as_str()),"owner {id} was not independently verified");}
    }
    let mut gateway=start_gateway(&app,&root,&outputs,owner.as_ref(),true).unwrap();
    let (status,head,body)=gateway_get("/?s=TensekaiFixture",false).unwrap();
    let marked=head.lines().any(|s|s.to_ascii_lowercase().starts_with("x-tensekai-boot:"));
    assert!(status==200&&body.contains("TensekaiFixture")&&marked==(mode=="isekai"),
        "benchmark arm did not serve the selected mode: HTTP {status}, marker={marked}");
    fs::write(outputs.join("wordpress-bench-ready"),format!("{mode}\n")).unwrap();
    let deadline=Instant::now()+Duration::from_secs(900);
    while !stop.exists(){
        assert!(Instant::now()<deadline,"benchmark driver did not stop the arm");
        assert!(gateway.0.try_wait().unwrap().is_none(),"benchmark gateway exited");
        if let Some(owner)=owner.as_mut(){
            assert!(owner.0.child.try_wait().unwrap().is_none(),"benchmark owner exited");
        }
        thread::sleep(Duration::from_millis(100));
    }
    if std::env::var("TENSEKAI_CI_WP_HOSTING_NEXT").as_deref()==Ok("1"){
        // Stop admitting work before gracefully draining the owner. The
        // original gates and every restore/verification remain enforced.
        drop(gateway);
        if let Some(owner)=owner.as_mut(){
            owner.0.stop_drained().expect("verified WordPress timing owner drain");
            let log=fs::read_to_string(outputs.join("wordpress-bench-owner.log")).unwrap();
            assert_eq!(log.lines().filter(|l| l.starts_with("TENSEI_HTTP_OWNER_DRAINED ")).count(),4);
            assert!(log.lines().any(|l|l=="TENSEI_HTTP_DRAINED owners=4"));
        }
    }
}
