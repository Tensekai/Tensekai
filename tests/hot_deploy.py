#!/usr/bin/env python3
"""Actual inotify publication, cgroup overlap, candidate rejection and independent site."""
import http.client,json,os,pathlib,shutil,signal,subprocess,sys,tempfile,time,threading
ROOT=pathlib.Path(__file__).resolve().parents[1]
MASTER=pathlib.Path(sys.argv[2]).resolve(strict=True) if len(sys.argv)==3 else ROOT/'target/master/release/tensekai-kami'
RUNTIME=pathlib.Path(sys.argv[1]).resolve(strict=True) if len(sys.argv)==3 else ROOT/'target/release/tensekai-runtime'
CLASSIC_CACHE=os.environ.get('TENSEKAI_TEST_CLASSIC_CACHE')=='1'
PORT=18153
assert os.geteuid()==0
parent=pathlib.Path('/sys/fs/cgroup')/f'tensekai-deploy-ci-{os.getpid()}'
parent.mkdir()
try:
    (parent/'cgroup.subtree_control').write_text('+cpu +memory +pids')
    with tempfile.TemporaryDirectory(prefix='tensekai-deploy-',dir='/var/lib') as td:
        base=pathlib.Path(td);base.chmod(0o755)
        runtime=base/'runtime';shutil.copy2(RUNTIME,runtime);runtime.chmod(0o755)
        ini=base/'php.ini';shutil.copy2(ROOT/'php.ini',ini);ini.chmod(0o644)
        def revision(name,host,uid,version,invalid=False):
            app=base/name;(app/'public').mkdir(parents=True)
            (app/'public/index.php').write_text('<?php if(isset($_GET["slow"])){file_put_contents("/tmp/tensekai-deploy-'+str(os.getpid())+'","started"); usleep(2000000);} echo json_encode(["version"=>'+json.dumps(version)+',"pid"=>getmypid()]);')
            for path in (app,app/'public',app/'public/index.php'):os.chown(path,uid,uid)
            app.chmod(0o700);(app/'public').chmod(0o700);(app/'public/index.php').chmod(0o600)
            revision_ini=ini
            if CLASSIC_CACHE:
                # Each release preloads only its vendor declaration. No
                # application container, DB handle, request or user data.
                preload=app/'vendor-version.php'
                preload.write_text('<?php final class VendorGeneration { const VERSION = '+json.dumps(version)+'; }')
                os.chown(preload,uid,uid)
                preload.chmod(0o600)
                mode=app/'Madosho';mode.write_text('isekai=false\n')
                os.chown(mode,uid,uid);mode.chmod(0o600)
                entrypoint=app/'public/index.php'
                entrypoint.write_text(entrypoint.read_text().replace(
                    '"version"=>'+json.dumps(version),
                    '"version"=>VendorGeneration::VERSION,"zts"=>(bool)PHP_ZTS,"preloaded"=>count(opcache_get_status(false)["preload_statistics"]["classes"]??[])>0,"realpath"=>ini_get("realpath_cache_size")'
                ))
                revision_ini=base/(name+'.ini')
                revision_ini.write_text(ini.read_text().replace('opcache.validate_timestamps=1','opcache.validate_timestamps=0')
                                        +'\nopcache.preload='+str(preload)+'\nrealpath_cache_size=4M\n')
                revision_ini.chmod(0o644)
            cfg=base/(name+'.toml')
            cfg.write_text(f'[server]\nlisten="127.0.0.1:{PORT}"\nphp_threads=2\nmax_inflight=16\nhosts=["{host}"]\n[application]\nroot={json.dumps(str(app if not invalid else base/"missing-app"))}\n[php]\nini={json.dumps(str(revision_ini))}\n')
            os.chown(cfg,0,uid);cfg.chmod(0o640)
            return cfg
        a=revision('a-v1','a.test',23301,'v1')
        b=revision('b-v1','b.test',23302,'b')
        new=revision('a-v2','a.test',23301,'v2')
        bad=revision('a-bad','a.test',23301,'bad',True)
        wrong=revision('a-wrong','b.test',23301,'wrong')
        marker=base/'deploy.marker'
        def publish(name):
            tmp=base/'marker.tmp';tmp.write_text(name+'\n');tmp.chmod(0o600);tmp.replace(marker)
        publish(a.name)
        config=f'listen="127.0.0.1:{PORT}"\nisolate_users=true\nrestart_workers=true\ncgroup_parent={json.dumps(str(parent))}\n'
        for host,uid,cfg in [('a.test',23301,a),('b.test',23302,b)]:
            config+=f'[[sites]]\nhosts=["{host}"]\nruntime={json.dumps(str(runtime))}\nconfig={json.dumps(str(cfg))}\nuid={uid}\ngid={uid}\n[sites.limits]\ncpu_millis=2000\nmemory_mib=1024\npids_max=128\n'
            if host=='a.test':config+=f'[sites.deploy]\nmarker={json.dumps(str(marker))}\ngeneration_memory_mib=512\ngeneration_pids_max=64\n'
        cfg=base/'master.toml';cfg.write_text(config);cfg.chmod(0o600)
        logfile=base/'master.log'
        started=pathlib.Path('/tmp')/f'tensekai-deploy-{os.getpid()}'
        def get(host,path='/'):
            conn=http.client.HTTPConnection('127.0.0.1',PORT,timeout=8)
            try:
                conn.request('GET',path,headers={'Host':host});r=conn.getresponse()
                assert r.status==200,(host,r.status)
                value=json.loads(r.read())
                if CLASSIC_CACHE:
                    assert value['zts'] and value['preloaded'] and value['realpath'].lower()=='4m', value
                return value
            finally:conn.close()
        def wait_for(fn,seconds=15):
            end=time.monotonic()+seconds
            while time.monotonic()<end:
                if fn():return
                time.sleep(.05)
            raise AssertionError('timeout: '+logfile.read_text())
        with logfile.open('wb') as log:
            p=subprocess.Popen([str(MASTER),'--config',str(cfg)],cwd='/',stdout=log,stderr=subprocess.STDOUT)
            try:
                wait_for(lambda:'TENSEKAI_HANDOFF_READY' in logfile.read_text())
                old=get('a.test');other=get('b.test')
                assert old['version']=='v1'
                group=parent/'tensekai-site-23301'
                assert (group/'memory.max').read_text().strip()==str(1024*1024*1024)
                assert (group/'generation-0'/'memory.max').read_text().strip()==str(512*1024*1024)
                result=[];errors=[]
                def slow():
                    try:result.append(get('a.test','/?slow=1'))
                    except Exception as e:errors.append(str(e))
                t=threading.Thread(target=slow);t.start()
                wait_for(started.exists)
                publish(new.name)
                wait_for(lambda:'TENSEKAI_DEPLOY_ACTIVATED' in logfile.read_text())
                current=get('a.test')
                assert current['version']=='v2' and current['pid']!=old['pid']
                assert get('b.test')==other
                t.join(8)
                assert result==[old] and not errors,(result,errors)
                wait_for(lambda:not (group/'generation-0').exists())
                for index,revision_path in enumerate([bad,wrong]):
                    publish(revision_path.name)
                    wait_for(lambda:logfile.read_text().count('TENSEKAI_DEPLOY_REJECTED')>=index+1)
                    assert get('a.test')==current and get('b.test')==other
                publish(a.name)
                wait_for(lambda:logfile.read_text().count('TENSEKAI_DEPLOY_ACTIVATED')==2)
                rollback=get('a.test')
                assert rollback['version']=='v1' and rollback['pid']!=current['pid']
                assert get('b.test')==other
                state=base/'.deploy.marker.last-good'
                assert state.read_text().strip()==a.name
                assert state.stat().st_mode&0o777==0o600 and state.stat().st_uid==0
                # Keep a malformed desired revision across a complete master restart.
                publish('../invalid.toml')
                wait_for(lambda:'TENSEKAI_DEPLOY_MARKER_INVALID' in logfile.read_text())
                p.send_signal(signal.SIGTERM);p.wait(timeout=30)
                assert p.returncode==0
                assert not list(parent.glob('tensekai-site-*'))
                p=subprocess.Popen([str(MASTER),'--config',str(cfg)],cwd='/',stdout=log,stderr=subprocess.STDOUT)
                wait_for(lambda:logfile.read_text().count('TENSEKAI_HANDOFF_READY')==2)
                restored=get('a.test')
                assert restored['version']=='v1' and restored['pid']!=rollback['pid']
                assert get('b.test')['version']=='b'
                assert state.read_text().strip()==a.name
            finally:
                if p.poll() is None:p.send_signal(signal.SIGTERM)
                try:p.wait(timeout=30)
                except subprocess.TimeoutExpired:p.kill();p.wait()
                started.unlink(missing_ok=True)
            assert p.returncode==0,logfile.read_text()
            assert not list(parent.glob('tensekai-site-*')),list(parent.iterdir())
        # Corrupt committed state must not silently activate a new candidate.
        publish(new.name)
        state.write_text('../invalid.toml\n')
        rejected=subprocess.run([str(MASTER),'--config',str(cfg)],cwd='/',capture_output=True,timeout=10)
        assert rejected.returncode!=0,rejected.stdout
        assert not list(parent.glob('tensekai-site-*'))
        print('TENSEKAI_DEPLOY_RECOVERY_OK protected last-ready state survives master restart and corrupt state fails closed',flush=True)
        if CLASSIC_CACHE:
            print('TENSEKAI_CLASSIC_PRELOAD_HOT_DEPLOY_OK two PHP ZTS generations no stale class and rollback',flush=True)
        print('TENSEKAI_HOT_DEPLOY_OK inotify atomic revision swap drain active request candidate rejection rollback unchanged other site and aggregate cgroup',flush=True)
finally:
    for group in parent.glob('tensekai-site-*'):
        (group/'cgroup.kill').write_text('1')
        for leaf in group.glob('generation-*'):
            for _ in range(100):
                try:leaf.rmdir();break
                except OSError:time.sleep(.05)
        for _ in range(100):
            try:group.rmdir();break
            except OSError:time.sleep(.05)
    parent.rmdir()
