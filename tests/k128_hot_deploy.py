#!/usr/bin/env python3
"""Protected full-generation K128 hot deploy, using the exact packaged artifact.
The old and new release trees are independent, not edited in place."""
import http.client, json, os, pathlib, re, resource, shutil, signal, socket, subprocess, sys, tempfile, threading, time

assert os.geteuid() == 0
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
runtime, master = map(lambda p: pathlib.Path(p).resolve(strict=True), sys.argv[1:3])
uid = gid = 23361
parent = pathlib.Path("/sys/fs/cgroup") / f"tensekai-k128-deploy-{os.getpid()}"
parent.mkdir()
try:
    (parent / "cgroup.subtree_control").write_text("+cpu +memory +pids")
    with tempfile.TemporaryDirectory(prefix="tensekai-k128-", dir="/var/lib") as td:
        base = pathlib.Path(td)
        base.chmod(0o755)
        binary = base / "tensekai-runtime"
        master_binary = base / "tensekai-kami"
        for src, dst in ((runtime, binary), (master, master_binary)):
            shutil.copy2(src, dst)
            dst.chmod(0o755)
        signals = base / "signals"
        signals.mkdir()
        os.chown(signals, uid, gid)
        signals.chmod(0o700)
        ini = base / "php.ini"
        ini.write_text("max_execution_time=0\nmax_input_time=-1\nvariables_order=GPCS\n"
                       "display_errors=0\nlog_errors=1\nopcache.enable=1\nopcache.enable_cli=1\n"
                       "opcache.validate_timestamps=0\nopcache.file_update_protection=0\n"
                       "opcache.force_restart_timeout=0\nopcache.memory_consumption=128\n"
                       "opcache.protect_memory=0\nopcache.jit=tracing\nopcache.jit_buffer_size=64M\n"
                       "realpath_cache_size=4M\nrealpath_cache_ttl=120\n")
        ini.chmod(0o644)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            port = sock.getsockname()[1]
        def revision(name, version, fail=False, mutable=False, host="a.test", release_gid=gid):
            app = base / name
            (app / "public").mkdir(parents=True)
            (app / "Madosho").write_text("isekai=true\n")
            (app / ".tensekai-generation").write_text("1\n")
            (app / "cache-probe.php").write_text("<?php return true;")
            (app / "public/asset.json").write_text(json.dumps({"asset":version}))
            (app / "version.php").write_text("<?php return " + json.dumps(version) + ";")
            (app / "public/index.php").write_text("""<?php
final class DeployState { public static int $n = 0; }
$boot = tensekai_run_once(static function() {
    %s
    return ['version' => require dirname(__DIR__).'/version.php', 'id' => bin2hex(random_bytes(12))];
});
tensekai_on_request(static function() use ($boot) {
    if (DeployState::$n !== 0) throw new LogicException('dirty state');
    DeployState::$n = 1;
    // Realpath uses libc-backed allocations, outside the Zend epoch.
    // This path is never touched by bootstrap. Each logical request must
    // start without the previous request's entry and may cache it locally.
    $probe = dirname(__DIR__).'/cache-probe.php';
    if (isset(realpath_cache_get()[$probe])) throw new LogicException('stale realpath entry across epoch');
    if (realpath($probe) !== $probe || !isset(realpath_cache_get()[$probe]))
        throw new LogicException('realpath cache not active');
    if (ini_get('realpath_cache_size') !== '4M' || realpath_cache_size() === 0)
        throw new LogicException('realpath cache profile missing');
    if (isset($_GET['slow'])) {
        file_put_contents(%s.'/started', '1');
        for ($i = 0; $i < 450; ++$i) {
            clearstatcache();
            if (is_file(%s.'/finish')) break;
            if (Fiber::suspend(100) !== true) throw new LogicException('resume');
        }
        if (!is_file(%s.'/finish')) throw new LogicException('drain timeout');
        if (DeployState::$n !== 1) throw new LogicException('suspended state lost');
    }
    header('Content-Type: application/json');
    echo json_encode(['version'=>$boot['version'], 'boot'=>$boot['id'], 'pid'=>getmypid()], JSON_THROW_ON_ERROR);
}, true);
""" % ("throw new LogicException('broken bootstrap');" if fail else "",
       json.dumps(str(signals)), json.dumps(str(signals)), json.dumps(str(signals))))
            for p in [app, *app.rglob("*")]:
                os.chown(p, 0, release_gid)
                p.chmod(0o750 if p.is_dir() else 0o640)
            if mutable:
                os.chown(app / "version.php", uid, gid)
            cfg = base / (name + ".toml")
            cfg.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=1\n'
                           f'max_inflight=32\nhosts=["{host}"]\n'
                           f'[application]\nroot={json.dumps(str(app))}\n'
                           f'[php]\nini={json.dumps(str(ini))}\npersistent=true\n'
                           '[php.isekai]\ncount=32\nprewarm=32\nadaptive=false\n')
            os.chown(cfg, 0, release_gid)
            cfg.chmod(0o640)
            return cfg
        a = revision("v1", "one")
        b = revision("v2", "two")
        invalid = revision("fail", "bad", fail=True)
        mutable = revision("mutable", "bad", mutable=True)
        marker = base / "deploy.marker"
        def publish(cfg):
            tmp = base / "marker.tmp"
            tmp.write_text(cfg.name + "\n")
            tmp.chmod(0o600)
            tmp.replace(marker)
        publish(a)
        config = base / "master.toml"
        config.write_text(f'listen="127.0.0.1:{port}"\nisolate_users=true\nrestart_workers=true\n'
                          f'cgroup_parent={json.dumps(str(parent))}\n'
                          '[[sites]]\nhosts=["a.test"]\n'
                          f'runtime={json.dumps(str(binary))}\nconfig={json.dumps(str(a))}\nuid={uid}\ngid={gid}\n'
                          '[sites.limits]\ncpu_millis=2000\nmemory_mib=4096\npids_max=128\n'
                          f'[sites.deploy]\nmarker={json.dumps(str(marker))}\n'
                          'generation_memory_mib=2048\ngeneration_pids_max=64\nrequire_k128=true\n')
        config.chmod(0o600)
        log = base / "master.log"
        def get(path="/",host="a.test"):
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=65)
            try:
                conn.request("GET", path, headers={"Host":host, "Connection":"close"})
                r = conn.getresponse()
                body = r.read()
                assert r.status == 200, (r.status, body)
                return json.loads(body)
            finally:
                conn.close()
        with log.open("wb") as output:
            p = subprocess.Popen([str(master_binary), "--config", str(config)],
                                 stdout=output, stderr=subprocess.STDOUT, cwd="/")
            def wait_for(fn, seconds=35):
                end = time.monotonic() + seconds
                while time.monotonic() < end:
                    assert p.poll() is None, log.read_text()
                    if fn(): return
                    time.sleep(.05)
                raise AssertionError(log.read_text())
            slow_result, errors = [], []
            def slow():
                try: slow_result.append(get("/?slow=1"))
                except Exception as e: errors.append(str(e))
            t = None
            try:
                wait_for(lambda: "TENSEKAI_HANDOFF_READY" in log.read_text())
                old = get()
                assert old["version"] == "one"
                assert get("/asset.json")=={"asset":"one"}
                assert "TENSEKAI_K128_DEPLOY_BOOTSTRAP_READY owners=1 contexts=32" in log.read_text()
                t = threading.Thread(target=slow)
                t.start()
                wait_for(lambda: (signals / "started").exists())
                publish(b)
                wait_for(lambda: log.read_text().count("TENSEKAI_DEPLOY_ACTIVATED") == 1)
                new = get()
                assert new["version"] == "two" and new["pid"] != old["pid"]
                assert get("/asset.json")=={"asset":"two"}
                assert new["boot"] != old["boot"]
                # More than the old supervisor's 10s kill deadline, after
                # activation. The old suspended request must still finish.
                time.sleep(12)
                assert t.is_alive() and get()["version"] == "two"
                (signals / "finish").touch()
                os.chown(signals / "finish", uid, gid)
                t.join(12)
                assert not errors and len(slow_result) == 1 and slow_result[0]["version"] == "one" and slow_result[0]["pid"] == old["pid"], (errors, slow_result)
                group = parent / f"tensekai-site-{uid}"
                wait_for(lambda: not (group / "generation-0").exists())
                assert "TENSEKAI_DEPLOY_DRAIN_TIMEOUT" not in log.read_text()
                assert "TENSEKAI_DEPLOY_DRAIN_FAILED" not in log.read_text()
                for i, bad in enumerate((mutable, invalid), 1):
                    publish(bad)
                    wait_for(lambda: log.read_text().count("TENSEKAI_DEPLOY_REJECTED") >= i)
                    assert get()["pid"] == new["pid"] and get()["version"] == "two"
                state = base / ".deploy.marker.last-good"
                assert state.read_text().strip() == b.name
                # Round-robin dispatch crosses the real K128 boundary in every
                # world of the new generation, with normal Zend cleanup.
                for _ in range(129 * 32):
                    assert get()["version"] == "two"
                epochs = re.findall(r"TENSEKAI_HTTP_EPOCH_REARM slot=(\d+) restores=(\d+) rearms=(\d+)", log.read_text())
                assert {int(slot) for slot, restores, rearms in epochs if int(restores)>=128 and int(rearms)>=1}==set(range(32)), epochs
                publish(a)
                wait_for(lambda: log.read_text().count("TENSEKAI_DEPLOY_ACTIVATED") == 2)
                restored = get()
                assert get("/asset.json")=={"asset":"one"}
                assert restored["version"] == "one" and restored["pid"] != new["pid"]
                assert state.read_text().strip() == a.name
                print("TENSEKAI_K128_HOT_DEPLOY_OK prewarm drain immutable candidate rejection rollback epoch", flush=True)
            finally:
                if p.poll() is None: p.send_signal(signal.SIGTERM)
                try: p.wait(timeout=30)
                except subprocess.TimeoutExpired: p.kill(); p.wait()
                if t is not None: t.join(5)
                print(log.read_text(), end="")
            assert p.returncode == 0, p.returncode
            assert not list(parent.glob("tensekai-site-*"))
        # Automatic source publication uses a separate tenant-writable tree;
        # the active generation is always the protected copy, never this tree.
        with tempfile.TemporaryDirectory(prefix="tensekai-source-", dir="/var/lib") as incoming:
            scope = pathlib.Path(incoming)
            scope.chmod(0o755)
            source = scope / "project"
            shutil.copytree(base / "v1", source)
            child_uid=child_gid=23362
            child_seed=revision("child-v1","nested-one",host="b.test",release_gid=child_gid)
            classic=source/"v2"
            classic.mkdir()
            (classic/"Madosho").write_text("isekai=false\n")
            child_source=classic/"deep/api"
            child_source.parent.mkdir()
            shutil.copytree(base/"child-v1",child_source)
            (source/"Madosho").write_text('isekai=true\n[observer]\nextra_files=["www/api/index.php"]\n')
            extra = scope / "www/api/index.php"
            extra.parent.mkdir(parents=True)
            extra.write_text("<?php // initial public wrapper")
            for item in [scope/"www", extra.parent, extra]:
                os.chown(item, uid, gid)
                item.chmod(0o750 if item.is_dir() else 0o640)
            for item in [source, *source.rglob("*")]:
                os.chown(item, uid, gid)
                item.chmod(0o750 if item.is_dir() else 0o640)
            child_marker=base/"child.marker"
            child_marker.write_text(child_seed.name+"\n");child_marker.chmod(0o600)
            config.write_text(config.read_text()+f'source_root={json.dumps(str(source))}\nsource_observer_root={json.dumps(str(scope))}\n'
                '[[sites]]\nhosts=["b.test"]\n'
                f'runtime={json.dumps(str(binary))}\nconfig={json.dumps(str(child_seed))}\nuid={child_uid}\ngid={child_gid}\n'
                '[sites.limits]\ncpu_millis=2000\nmemory_mib=4096\npids_max=128\n'
                f'[sites.deploy]\nmarker={json.dumps(str(child_marker))}\n'
                'generation_memory_mib=2048\ngeneration_pids_max=64\nrequire_k128=true\n'
                f'source_root={json.dumps(str(child_source))}\nsource_observer_root={json.dumps(str(scope))}\nsource_owner_uid={uid}\n')
            launcher=base/"tensekai"
            shutil.copy2(runtime.parent/"tensekai",launcher)
            launcher.chmod(0o755)
            def activations(path):
                # The producer may append while we read. Only parse complete records;
                # still fail on malformed JSON in a complete activation line.
                lines=log.read_text().split("\n")[:-1]
                prefix="TENSEKAI_SOURCE_DEPLOY_ACTIVATED "
                return sum(json.loads(line[len(prefix):])["source"]==str(path)
                           for line in lines if line.startswith(prefix))
            def reset(path):
                return subprocess.run([str(launcher),"reset"],cwd=path,user=uid,group=gid,extra_groups=[],capture_output=True,text=True,timeout=10)
            config.chmod(0o600)
            with log.open("wb") as output:
                p=subprocess.Popen([str(master_binary),"--config",str(config)],
                                   stdout=output,stderr=subprocess.STDOUT,cwd="/")
                try:
                    wait_for(lambda: activations(source) == 1)
                    wait_for(lambda:activations(child_source)==1)
                    first=get();child_first=get(host="b.test")
                    assert first["version"]=="one" and child_first["version"]=="nested-one"
                    assert first["pid"]!=child_first["pid"]
                    assert "TENSEKAI_SOURCE_NESTED_DISCOVERED" in log.read_text()
                    # Parent owns neither this Classic subtree nor the deeper ISEKAI.
                    (classic/"classic.php").write_text("classic update")
                    os.chown(classic/"classic.php",uid,gid)
                    time.sleep(1)
                    assert get()["pid"]==first["pid"] and get(host="b.test")["pid"]==child_first["pid"]
                    (child_source/"version.php").write_text('<?php return "nested-two";')
                    wait_for(lambda:activations(child_source)==2)
                    child_second=get(host="b.test")
                    assert child_second["version"]=="nested-two" and child_second["pid"]!=child_first["pid"]
                    assert get()["pid"]==first["pid"] and activations(source)==1
                    declaration=child_source/"Madosho"
                    before=declaration.read_bytes()
                    before_mtime=declaration.stat().st_mtime_ns
                    requested=reset(child_source)
                    assert requested.returncode==0 and "TENSEKAI_RESET_REQUESTED" in requested.stdout,requested.stderr
                    assert declaration.read_bytes()==before
                    assert declaration.stat().st_mtime_ns!=before_mtime
                    wait_for(lambda:activations(child_source)==3)
                    child_third=get(host="b.test")
                    assert child_third["pid"]!=child_second["pid"] and get()["pid"]==first["pid"]
                    assert reset(classic).returncode!=0
                    dynamic=classic/"new/deeper"
                    dynamic.mkdir(parents=True)
                    (dynamic/"Madosho").write_text("isekai=true\n")
                    for item in [classic/"new",dynamic,dynamic/"Madosho"]:
                        os.chown(item,uid,gid)
                    wait_for(lambda:"project/v2/new/deeper" in log.read_text())
                    time.sleep(1)
                    assert activations(source)==1 and activations(child_source)==3
                    temp=source/"version.next"
                    temp.write_text('<?php return "three";')
                    os.chown(temp,uid,gid);temp.chmod(0o640)
                    temp.replace(source/"version.php")
                    wait_for(lambda: activations(source) == 2)
                    third=get()
                    assert third["version"]=="three" and third["pid"]!=first["pid"]
                    assert "version.php" in log.read_text()
                    unrelated=extra.parent/"other.php"
                    unrelated.write_text("unrelated")
                    os.chown(unrelated,uid,gid)
                    time.sleep(1)
                    assert get()["pid"]==third["pid"]
                    replacement=extra.parent/"upload.tmp"
                    replacement.write_text("<?php // changed wrapper")
                    os.chown(replacement,uid,gid);replacement.chmod(0o640)
                    replacement.replace(extra)
                    wait_for(lambda:activations(source)==3)
                    wrapper=get()
                    assert wrapper["version"]=="three" and wrapper["pid"]!=third["pid"]
                    assert "www/api/index.php" in log.read_text()
                    # An unsafe source entry must not be followed/copied. The
                    # current protected generation continues to serve traffic.
                    (source/"escape").symlink_to("/etc/shadow")
                    wait_for(lambda:"TENSEKAI_SOURCE_DEPLOY_REJECTED" in log.read_text())
                    assert get()["pid"]==wrapper["pid"]
                    (source/"escape").unlink()
                    time.sleep(1)
                    assert get()["pid"]==wrapper["pid"]
                    requested=reset(source)
                    assert requested.returncode==0,requested.stderr
                    wait_for(lambda:activations(source)==4)
                    assert get()["version"]=="three" and get()["pid"]!=wrapper["pid"]
                    assert get(host="b.test")["pid"]==child_third["pid"]
                    assert (base/".deploy.marker.last-good").read_text().startswith("tensekai-auto-")
                    assert a.is_file() and b.is_file(), "manual revisions must not be pruned"
                    print("TENSEKAI_K128_SOURCE_HOT_DEPLOY_OK event snapshot immutable rejection recovery",flush=True)
                    print("TENSEKAI_K128_NESTED_RESET_OK independent sites Classic boundary discovery exact reset",flush=True)
                finally:
                    if p.poll() is None:p.send_signal(signal.SIGTERM)
                    try:p.wait(timeout=30)
                    except subprocess.TimeoutExpired:p.kill();p.wait()
                    print(log.read_text(),end="")
                assert p.returncode==0, p.returncode
                assert not list(parent.glob("tensekai-site-*"))
finally:
    for group in parent.glob("tensekai-site-*"):
        (group / "cgroup.kill").write_text("1")
        for leaf in group.glob("generation-*"):
            for _ in range(100):
                try: leaf.rmdir(); break
                except OSError: time.sleep(.05)
        for _ in range(100):
            try: group.rmdir(); break
            except OSError: time.sleep(.05)
    parent.rmdir()
