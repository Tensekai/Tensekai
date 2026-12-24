#!/usr/bin/env python3
"""Protected generation replacement of the *linked original owner*.

Real HTTP handoff through the existing PHP-free supervisor. No fake readiness,
no in-place code edits in the active release and no listener restart.
"""
import http.client
import concurrent.futures
from collections import Counter
import json
import os
import pathlib
import resource
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time

assert os.geteuid() == 0
runtime, master = map(lambda p: pathlib.Path(p).resolve(strict=True), sys.argv[1:3])
resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
owner_mode=os.getenv("TENSEKAI_TEST_PROTECTED_OWNERS","1")
owners=4 if owner_mode=="auto" else int(owner_mode)
assert owners in (1,4,6,8)
owner_setting="" if owner_mode=="auto" else f"php_threads={owners}\nmax_inflight=128\n"
uid = gid = 23367
classic_uid = classic_gid = 23368
parent = pathlib.Path("/sys/fs/cgroup") / f"tensekai-probe-deploy-{os.getpid()}"
parent.mkdir()
try:
    (parent / "cgroup.subtree_control").write_text("+cpu +memory +pids")
    with tempfile.TemporaryDirectory(prefix="tensekai-probe-deploy-", dir="/var/lib") as td, tempfile.TemporaryDirectory(prefix="tensekai-probe-source-", dir="/var/lib") as sd:
        base = pathlib.Path(td)
        base.chmod(0o755)
        scope = pathlib.Path(sd)
        scope.chmod(0o755)
        binary = base / "phrunner"
        master_binary = base / "phrunner-master"
        for src, dst in ((runtime,binary),(master,master_binary)):
            shutil.copy2(src,dst)
            dst.chmod(0o755)
        ini = base / "php.ini"
        ini.write_text("max_execution_time=0\nmax_input_time=-1\nvariables_order=GPCS\n"
                       "display_errors=0\nlog_errors=1\nopcache.enable=1\nopcache.enable_cli=1\n"
                       "opcache.validate_timestamps=0\nopcache.file_update_protection=0\n"
                       "opcache.force_restart_timeout=0\nopcache.memory_consumption=128\n"
                       "opcache.protect_memory=0\nopcache.jit=tracing\nopcache.jit_buffer_size=64M\n"
                       "realpath_cache_size=4M\nrealpath_cache_ttl=120\n")
        ini.chmod(0o644)
        signals = base / "signals"
        signals.mkdir()
        os.chown(signals,uid,gid)
        signals.chmod(0o700)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0))
            port=sock.getsockname()[1]
        def seal(root,owner,group):
            for path in [root,*root.rglob("*")]:
                os.chown(path,owner,group)
                path.chmod(0o750 if path.is_dir() else 0o640)
        app = base / "seed"
        (app / "public").mkdir(parents=True)
        (app / "Madosho").write_text("isekai=true\n")
        (app / ".phrunner-generation").write_text("1\n")
        (app / "version.php").write_text('<?php return "one";')
        (app / "late.php").write_text('<?php return "one";')
        (app / "realpath-only.txt").write_text("one")
        (app / "public/asset.json").write_text('{"asset":"one"}')
        front = """<?php
$GLOBALS['deploy_boot'] = [
    'version' => require dirname(__DIR__).'/version.php',
    'id' => bin2hex(random_bytes(12))
];
function tensei_http_dispatch(string $method, string $uri, string $body, array $headers): array {
    static $counter = 0;
    if (++$counter !== 1) throw new LogicException('dirty request static');
    $cache = dirname(__DIR__).'/realpath-only.txt';
    if (isset(realpath_cache_get()[$cache])) throw new LogicException('previous realpath entry');
    if (realpath($cache) !== $cache || !isset(realpath_cache_get()[$cache]))
        throw new LogicException('realpath cache unavailable');
    if (str_contains($uri, '?slow=1')) {
        file_put_contents(%s.'/started', '1');
        for ($i=0; $i<350; ++$i) {
            clearstatcache();
            if (is_file(%s.'/finish')) break;
            usleep(100000);
        }
        if (!is_file(%s.'/finish')) throw new LogicException('drain timeout');
    }
    // Load only on request, not at bootstrap: old inflight requests must still
    // read their own immutable release after the new generation is activated.
    $late = require dirname(__DIR__).'/late.php';
    return [200, [['Content-Type','application/json']],
        json_encode(['version'=>$GLOBALS['deploy_boot']['version'], 'late'=>$late,
                     'path'=>file_get_contents($cache), 'boot'=>$GLOBALS['deploy_boot']['id'],
                     'pid'=>getmypid(), 'counter'=>$counter], JSON_THROW_ON_ERROR)];
}
""" % (json.dumps(str(signals)),json.dumps(str(signals)),json.dumps(str(signals)))
        (app / "public/index.php").write_text(front)
        seal(app,0,gid)
        source = scope / "project"
        shutil.copytree(app,source)
        seal(source,uid,gid)
        cfg = base / "seed.toml"
        cfg.write_text(f'[server]\nlisten="127.0.0.1:{port}"\n{owner_setting}hosts=["a.test"]\n'
                       f'[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\npersistent=true\n')
        os.chown(cfg,0,gid);cfg.chmod(0o640)
        marker = base / "deploy.marker"
        marker.write_text(cfg.name+"\n");marker.chmod(0o600)
        # Another virtual host is Classic and must neither enter the probe
        # nor change process identity when a.test's observer fires.
        classic = base / "classic"
        (classic / "public").mkdir(parents=True)
        (classic / "public/index.php").write_text('<?php header("Content-Type: application/json"); echo json_encode(["pid"=>getmypid(),"classic"=>true]);')
        seal(classic,0,classic_gid)
        classic_cfg = base / "classic.toml"
        classic_cfg.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=1\nmax_inflight=4\nhosts=["b.test"]\n'
                               f'[application]\nroot={json.dumps(str(classic))}\n[php]\nini={json.dumps(str(ini))}\n')
        os.chown(classic_cfg,0,classic_gid);classic_cfg.chmod(0o640)
        config=base/"master.toml"
        config.write_text(f'listen="127.0.0.1:{port}"\nisolate_users=true\nrestart_workers=true\n'
                          f'cgroup_parent={json.dumps(str(parent))}\n'
                          '[[sites]]\nhosts=["a.test"]\n'
                          f'runtime={json.dumps(str(binary))}\nconfig={json.dumps(str(cfg))}\nuid={uid}\ngid={gid}\n'
                          '[sites.limits]\ncpu_millis=2000\nmemory_mib=4096\npids_max=128\n'
                          f'[sites.deploy]\nmarker={json.dumps(str(marker))}\n'
                          'generation_memory_mib=2048\ngeneration_pids_max=64\n'
                          'require_k128=true\n'
                          f'source_root={json.dumps(str(source))}\n'
                          '[[sites]]\nhosts=["b.test"]\n'
                          f'runtime={json.dumps(str(binary))}\nconfig={json.dumps(str(classic_cfg))}\nuid={classic_uid}\ngid={classic_gid}\n'
                          '[sites.limits]\ncpu_millis=1000\nmemory_mib=1024\npids_max=64\n')
        config.chmod(0o600)
        log=base/"master.log"
        def get(path="/",host="a.test"):
            conn=http.client.HTTPConnection("127.0.0.1",port,timeout=65)
            try:
                conn.request("GET",path,headers={"Host":host,"Connection":"close"})
                r=conn.getresponse()
                b=r.read()
                assert r.status==200,(r.status,b)
                if host=="a.test" and path!="/asset.json":
                    assert int(r.getheader("x-tensei-owner")) in range(owners),r.getheaders()
                if host=="b.test":
                    assert r.getheader("x-tensei-owner") is None
                return json.loads(b)
            finally: conn.close()
        def activations():
            return log.read_text().count("TENSEKAI_SOURCE_DEPLOY_ACTIVATED ")
        def drained():
            return log.read_text().count("TENSEKAI_DEPLOY_DRAINED host=a.test")
        def replace(relative, text):
            dest=source/relative
            tmp=dest.with_suffix(dest.suffix+".next")
            tmp.write_text(text)
            os.chown(tmp,uid,gid);tmp.chmod(0o640)
            tmp.replace(dest)
        with log.open("wb") as output:
            p=subprocess.Popen([str(master_binary),"--config",str(config)],
                                 stdout=output,stderr=subprocess.STDOUT,cwd="/")
            def wait_for(fn, seconds=50):
                end=time.monotonic()+seconds
                while time.monotonic()<end:
                    assert p.poll() is None,log.read_text()
                    if fn(): return
                    time.sleep(.05)
                raise AssertionError(log.read_text())
            slow_result,errors=[],[]
            def slow():
                try: slow_result.append(get("/?slow=1"))
                except Exception as e: errors.append(str(e))
            t=None
            try:
                wait_for(lambda:activations()==1)
                wait_for(lambda:drained()>=1)
                old=get();classic_before=get(host="b.test")
                assert old["version"]==old["late"]==old["path"]=="one"
                assert get("/asset.json")=={"asset":"one"}
                assert f"TENSEKAI_PROBE_DEPLOY_BOOTSTRAP_READY owners={owners} contexts={owners}" in log.read_text()
                def cover_epoch():
                    counts=Counter()
                    with concurrent.futures.ThreadPoolExecutor(max_workers=owners*4) as pool:
                        for _ in range(64):
                            for response in pool.map(lambda _:get(),range(owners*32)):
                                assert response["counter"]==1
                                counts[response["boot"]]+=1
                            if len(counts)==owners and min(counts.values())>=128:return
                    raise AssertionError(counts)
                # Exercise the old generation at the real K128 boundary.
                cover_epoch()
                t=threading.Thread(target=slow)
                t.start()
                wait_for(lambda:(signals/"started").exists())
                replace("version.php",'<?php return "two";')
                replace("late.php",'<?php return "two";')
                replace("realpath-only.txt","two")
                replace("public/asset.json",'{"asset":"two"}')
                wait_for(lambda:activations()==2)
                new=get()
                assert new["version"]==new["late"]==new["path"]=="two"
                assert new["pid"]!=old["pid"] and new["boot"]!=old["boot"]
                assert get("/asset.json")=={"asset":"two"}
                assert get(host="b.test")==classic_before
                # Complete old request after the legacy 10s drain deadline.
                time.sleep(11)
                assert t.is_alive() and get()["pid"]==new["pid"]
                (signals/"finish").touch()
                os.chown(signals/"finish",uid,gid)
                t.join(12)
                assert not errors and len(slow_result)==1, (errors,slow_result)
                assert slow_result[0]["version"]==slow_result[0]["late"]==slow_result[0]["path"]=="one"
                assert slow_result[0]["pid"]==old["pid"]
                wait_for(lambda:drained()>=2)
                # A candidate that throws during bootstrap must never publish
                # its handoff route, and must not change last-good state.
                last_good=(base/".deploy.marker.last-good").read_text()
                replace("public/index.php",'<?php throw new LogicException("intentional broken bootstrap");')
                wait_for(lambda:"TENSEKAI_SOURCE_DEPLOY_REJECTED host=a.test" in log.read_text())
                assert get()["pid"]==new["pid"]
                assert (base/".deploy.marker.last-good").read_text()==last_good
                assert get("/asset.json")=={"asset":"two"}
                # Recover using a normal source write, then trigger the
                # authenticated application's existing public reset path.
                replace("public/index.php",front)
                wait_for(lambda:activations()==3)
                wait_for(lambda:drained()>=3)
                recovered=get()
                assert recovered["version"]=="two" and recovered["pid"]!=new["pid"]
                reset=subprocess.run([str(binary),"reset"],cwd=source,user=uid,group=gid,extra_groups=[],capture_output=True,text=True,timeout=10)
                assert reset.returncode==0 and "TENSEKAI_RESET_REQUESTED" in reset.stdout,reset.stderr
                wait_for(lambda:activations()==4)
                reset_generation=get()
                assert reset_generation["version"]=="two" and reset_generation["pid"]!=recovered["pid"]
                cover_epoch()
                assert get(host="b.test")==classic_before
                assert "TENSEKAI_DEPLOY_DRAIN_TIMEOUT" not in log.read_text()
                assert "TENSEKAI_DEPLOY_DRAIN_FAILED" not in log.read_text()
                epochs=re.findall(r"TENSEI_EPOCH_PROFILE K=128 requests=(\d+).*?rearms=(\d+)",log.read_text())
                assert any(int(n)>=128 and int(rearms)>=1 for n,rearms in epochs),epochs
                assert "TENSEI_TRACKED_PROFILE mode=tracked " in log.read_text(),log.read_text()[-8000:]
                print("TENSEKAI_PROBE_HOT_DEPLOY_OK immutable source observer manual reset PHP+static+realpath replacement old generation drain rejected candidate last-good classic host",flush=True)
            finally:
                if p.poll() is None:p.send_signal(signal.SIGTERM)
                try:p.wait(timeout=30)
                except subprocess.TimeoutExpired:p.kill();p.wait()
                if t is not None:t.join(5)
                print(log.read_text(),end="")
            assert p.returncode==0,p.returncode
            assert not list(parent.glob("saker-site-*"))
finally:
    for group in parent.glob("saker-site-*"):
        (group/"cgroup.kill").write_text("1")
        for leaf in group.glob("generation-*"):
            for _ in range(100):
                try:leaf.rmdir();break
                except OSError:time.sleep(.05)
        for _ in range(100):
            try:group.rmdir();break
            except OSError:time.sleep(.05)
    parent.rmdir()
