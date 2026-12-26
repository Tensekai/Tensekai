#!/usr/bin/env python3
"""Kernel cgroup v2 integration test. Requires disposable root Linux CI."""
import http.client,json,os,pathlib,shutil,signal,subprocess,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
MASTER=ROOT/'target/master/release/tensekai-kami'
PORT=18151
assert os.geteuid()==0
cgroot=pathlib.Path('/sys/fs/cgroup')
parent=cgroot/f'tensekai-ci-{os.getpid()}'
parent.mkdir()
try:
    (parent/'cgroup.subtree_control').write_text('+cpu +memory +pids')
    with tempfile.TemporaryDirectory(prefix='tensekai-cgroup-',dir='/var/lib') as td:
        base=pathlib.Path(td);base.chmod(0o755)
        runtime=base/'runtime';shutil.copy2(ROOT/'target/release/tensekai-runtime',runtime);runtime.chmod(0o755)
        ini=base/'php.ini';shutil.copy2(ROOT/'php.ini',ini);ini.chmod(0o644)
        config=f'listen="127.0.0.1:{PORT}"\nisolate_users=true\nrestart_workers=true\ncgroup_parent={json.dumps(str(parent))}\n'
        sites=[('a.test',23201),('b.test',23202)]
        for host,uid in sites:
            app=base/host;(app/'public').mkdir(parents=True)
            # A real descendant must inherit the site cgroup, not the master.
            (app/'public/index.php').write_text('<?php $child=null; if(isset($_GET["spawn"])) { $p=proc_open(["/bin/sleep","120"],[0=>["file","/dev/null","r"],1=>["file","/dev/null","w"],2=>["file","/dev/null","w"]],$pipes); $child=proc_get_status($p)["pid"]; $GLOBALS["child_process"]=$p; } echo json_encode(["site"=>'+json.dumps(host)+',"pid"=>getmypid(),"child"=>$child]);')
            for path in (app,app/'public',app/'public/index.php'):os.chown(path,uid,uid)
            app.chmod(0o700);(app/'public').chmod(0o700);(app/'public/index.php').chmod(0o600)
            worker=base/f'{host}.toml'
            worker.write_text(f'[server]\nlisten="127.0.0.1:{PORT}"\nphp_threads=2\nmax_inflight=16\nhosts=["{host}"]\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\n')
            os.chown(worker,0,uid);worker.chmod(0o640)
            config+=f'[[sites]]\nhosts=["{host}"]\nruntime={json.dumps(str(runtime))}\nconfig={json.dumps(str(worker))}\nuid={uid}\ngid={uid}\n[sites.limits]\ncpu_millis=500\nmemory_mib=512\npids_max=64\n'
        cfg=base/'master.toml';cfg.write_text(config);cfg.chmod(0o600)
        bad=base/'bad.toml';bad.write_text(config.replace('cpu_millis=500','cpu_millis=0'));bad.chmod(0o600)
        assert subprocess.run([str(MASTER),'--config',str(bad)],capture_output=True,timeout=8).returncode!=0
        assert not list(parent.glob('tensekai-site-*'))
        logfile=base/'master.log'
        def get(host):
            c=http.client.HTTPConnection('127.0.0.1',PORT,timeout=2)
            try:
                c.request('GET','/',headers={'Host':host});r=c.getresponse();assert r.status==200
                d=json.loads(r.read());assert d['site']==host;return d['pid']
            finally:c.close()
        with logfile.open('wb') as log:
            p=subprocess.Popen([str(MASTER),'--config',str(cfg)],cwd='/',stdout=log,stderr=subprocess.STDOUT)
            try:
                for _ in range(400):
                    if p.poll() is not None:raise RuntimeError(logfile.read_text())
                    if 'TENSEKAI_HANDOFF_READY' in logfile.read_text():break
                    time.sleep(.05)
                else:raise RuntimeError('readiness timeout')
                pids={}
                for host,uid in sites:
                    pid=get(host);pids[host]=pid
                    group=parent/f'tensekai-site-{uid}'
                    assert (group/'cpu.max').read_text().strip()=='50000 100000'
                    assert (group/'memory.max').read_text().strip()==str(512*1024*1024)
                    assert (group/'memory.swap.max').read_text().strip()=='0'
                    assert (group/'pids.max').read_text().strip()=='64'
                    assert (group/'memory.oom.group').read_text().strip()=='1'
                    assert str(pid) in (group/'cgroup.procs').read_text().split()
                    assert str(p.pid) not in (group/'cgroup.procs').read_text().split()
                    assert str(group.relative_to(cgroot)) in pathlib.Path(f'/proc/{pid}/cgroup').read_text()
                a=pids['a.test'];b=pids['b.test']
                # A disposable process in A's envelope proves cgroup.kill cleans
                # more than the tracked HTTP worker PID.
                leftover=subprocess.Popen(['/bin/sleep','120'])
                try:
                    (parent/'tensekai-site-23201'/'cgroup.procs').write_text(str(leftover.pid))
                    os.kill(a,signal.SIGKILL)
                    deadline=time.monotonic()+15
                    while time.monotonic()<deadline:
                        assert get('b.test')==b
                        try:
                            new=get('a.test')
                            if new!=a:break
                        except (OSError,http.client.HTTPException):pass
                        time.sleep(.05)
                    else:raise RuntimeError('worker not recovered')
                    assert leftover.wait(timeout=5)==-signal.SIGKILL
                    assert str(new) in (parent/'tensekai-site-23201'/'cgroup.procs').read_text().split()
                    assert get('b.test')==b
                finally:
                    if leftover.poll() is None:leftover.kill();leftover.wait()
            finally:
                if p.poll() is None:p.send_signal(signal.SIGTERM)
                try:p.wait(timeout=20)
                except subprocess.TimeoutExpired:p.kill();p.wait()
            assert p.returncode==0,logfile.read_text()
            assert not list(parent.glob('tensekai-site-*')),list(parent.iterdir())
        print('TENSEKAI_CGROUP_OK real kernel cpu memory swap pids limits membership descendant cleanup recovery and site independence',flush=True)
finally:
    for group in parent.glob('tensekai-site-*'):
        (group/'cgroup.kill').write_text('1')
        for _ in range(100):
            try:group.rmdir();break
            except OSError:time.sleep(.05)
    parent.rmdir()
