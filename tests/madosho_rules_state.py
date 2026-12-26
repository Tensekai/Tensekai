#!/usr/bin/env python3
"""Protected, revision-scoped Madosho.rules state under real isolated cgroups."""
import http.client,json,os,pathlib,shutil,signal,subprocess,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
MASTER=ROOT/'target/master/release/tensekai-kami'
PORT=18156
assert os.geteuid()==0
parent=pathlib.Path('/sys/fs/cgroup')/f'tensekai-state-ci-{os.getpid()}'
parent.mkdir()
try:
    (parent/'cgroup.subtree_control').write_text('+cpu +memory +pids')
    with tempfile.TemporaryDirectory(prefix='tensekai-state-',dir='/var/lib') as td:
        base=pathlib.Path(td);base.chmod(0o755)
        runtime=base/'runtime';shutil.copy2(ROOT/'target/release/tensekai-runtime',runtime);runtime.chmod(0o755)
        ini=base/'php.ini';shutil.copy2(ROOT/'php.ini',ini);ini.chmod(0o644)
        sites=[('a.test',23401),('b.test',23402)]
        states={h:base/f'.{h}.toml.{uid}.madosho_rules-state' for h,uid in sites}
        text=f'listen="127.0.0.1:{PORT}"\nisolate_users=true\nrestart_workers=true\ncgroup_parent={json.dumps(str(parent))}\n'
        def publish(host,source):
            app=base/host;uid=dict(sites)[host]
            tmp=app/'rules.tmp';tmp.write_text(source);os.chown(tmp,uid,uid);tmp.chmod(0o600);tmp.replace(app/'Madosho.rules')
        for host,uid in sites:
            app=base/host;(app/'public').mkdir(parents=True)
            (app/'public/index.php').write_text('<?php echo json_encode(["pid"=>getmypid(),"site"=>'+json.dumps(host)+',"state"=>@file_get_contents('+json.dumps(str(states[host]))+'),"other"=>@file_get_contents('+json.dumps(str(states[sites[1 if host=="a.test" else 0][0]]))+')]);')
            (app/'public/secret.txt').write_text('restricted')
            for path in (app,app/'public',app/'public/index.php',app/'public/secret.txt'):os.chown(path,uid,uid)
            app.chmod(0o700);(app/'public').chmod(0o700)
            publish(host,'Deny ^/secret\\.txt$\n' if host=='a.test' else '')
            cfg=base/f'{host}.toml'
            cfg.write_text(f'[server]\nlisten="127.0.0.1:{PORT}"\nphp_threads=2\nmax_inflight=16\nhosts=["{host}"]\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\n')
            os.chown(cfg,0,uid);cfg.chmod(0o640)
            text+=f'[[sites]]\nhosts=["{host}"]\nruntime={json.dumps(str(runtime))}\nconfig={json.dumps(str(cfg))}\nuid={uid}\ngid={uid}\npersist_madosho_rules=true\n[sites.limits]\ncpu_millis=1000\nmemory_mib=512\npids_max=64\n'
        cfg=base/'master.toml';cfg.write_text(text);cfg.chmod(0o600)
        logfile=base/'master.log'
        def get(host,path='/'):
            c=http.client.HTTPConnection('127.0.0.1',PORT,timeout=2)
            try:
                c.request('GET',path,headers={'Host':host})
                r=c.getresponse();return r.status,r.read()
            finally:c.close()
        def info(host):
            status,body=get(host);assert status==200
            d=json.loads(body);assert d['site']==host and d['state'] is False and d['other'] is False,d
            return d['pid']
        def wait_for(fn):
            end=time.monotonic()+20
            while time.monotonic()<end:
                try:
                    if fn():return
                except (OSError,http.client.HTTPException):pass
                time.sleep(.1)
            raise AssertionError('timeout: '+logfile.read_text())
        with logfile.open('wb') as log:
            def start():
                return subprocess.Popen([str(MASTER),'--config',str(cfg)],cwd='/',stdout=log,stderr=subprocess.STDOUT)
            def stop(p):
                if p.poll() is None:p.send_signal(signal.SIGTERM)
                try:p.wait(timeout=30)
                except subprocess.TimeoutExpired:p.kill();p.wait()
                assert p.returncode==0,logfile.read_text()
            p=start()
            try:
                wait_for(lambda:'TENSEKAI_HANDOFF_READY' in logfile.read_text())
                a=info('a.test');b=info('b.test')
                for state in states.values():assert state.stat().st_uid==0 and state.stat().st_mode&0o777==0o600
                assert get('a.test','/secret.txt')[0]==403 and get('b.test','/secret.txt')[0]==200
                publish('a.test','Deny ^/secret\\.txt$\nRedirect ^/old$ /new [R=301]')
                wait_for(lambda:get('a.test','/old')[0]==301)
                committed=states['a.test'].read_bytes()
                assert b'Redirect' in committed
                publish('a.test','Deny [')
                wait_for(lambda:'E_PATTERN' in (base/'a.test'/'Madosho.rules.errors.log').read_text() if (base/'a.test'/'Madosho.rules.errors.log').exists() else False)
                assert states['a.test'].read_bytes()==committed
                os.kill(a,signal.SIGKILL)
                wait_for(lambda:info('a.test')!=a)
                assert get('a.test','/secret.txt')[0]==403 and get('a.test','/old')[0]==301
                assert info('b.test')==b and get('b.test','/secret.txt')[0]==200
                (base/'a.test'/'Madosho.rules').unlink()
                stop(p)
                p=start()
                wait_for(lambda:logfile.read_text().count('TENSEKAI_HANDOFF_READY')==2)
                assert get('a.test','/secret.txt')[0]==403 and get('a.test','/old')[0]==301
                publish('a.test','')
                wait_for(lambda:get('a.test','/secret.txt')[0]==200)
                assert states['a.test'].read_bytes()==b''
                stop(p)
                p=start()
                wait_for(lambda:logfile.read_text().count('TENSEKAI_HANDOFF_READY')==3)
                assert get('a.test','/secret.txt')[0]==200 and get('b.test','/secret.txt')[0]==200
            finally:stop(p)
        assert not list(parent.glob('tensekai-site-*'))
        # Corrupt committed state must not silently enable a permissive policy.
        states['a.test'].write_text('Deny [')
        rejected=subprocess.run([str(MASTER),'--config',str(cfg)],cwd='/',capture_output=True,timeout=25)
        assert rejected.returncode!=0
        assert not list(parent.glob('tensekai-site-*'))
    print('TENSEKAI_MADOSHO_RULES_STATE_OK root-owned state live update worker crash master restart missing source explicit empty reset tenant read veto corrupt state rejection',flush=True)
finally:
    for g in parent.glob('tensekai-site-*'):
        (g/'cgroup.kill').write_text('1')
        for _ in range(100):
            try:g.rmdir();break
            except OSError:time.sleep(.05)
    parent.rmdir()
