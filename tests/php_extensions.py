#!/usr/bin/env python3
"""Actual inotify publication, cgroup overlap, candidate rejection and independent site."""
import http.client,json,os,pathlib,shutil,signal,subprocess,tempfile,time,threading
ROOT=pathlib.Path(__file__).resolve().parents[1]
MASTER=ROOT/'target/master/release/tensekai-kami'
PORT=18153
assert os.geteuid()==0
parent=pathlib.Path('/sys/fs/cgroup')/f'tensekai-deploy-ci-{os.getpid()}'
parent.mkdir()
try:
    (parent/'cgroup.subtree_control').write_text('+cpu +memory +pids')
    with tempfile.TemporaryDirectory(prefix='tensekai-deploy-',dir='/var/lib') as td:
        base=pathlib.Path(td);base.chmod(0o755)
        runtime=base/'runtime';shutil.copy2(ROOT/'target/release/tensekai-runtime',runtime);runtime.chmod(0o755)
        runtime84=base/'runtime84';shutil.copy2(ROOT/'target/php84/release/tensekai-runtime',runtime84);runtime84.chmod(0o755)
        ini=base/'php.ini';shutil.copy2(ROOT/'php.ini',ini);ini.chmod(0o644)
        modules={}
        for version in ('8.5.13','8.4.28'):
            module=base/(version+'-tensekai_test_ext.so')
            shutil.copy2(ROOT/'target/test-extensions'/version/'modules/tensekai_test_ext.so',module);module.chmod(0o644)
            modules[version]=module
        def revision(name,host,uid,version,invalid=False,runtime_id=None,extension=None):
            app=base/name;(app/'public').mkdir(parents=True)
            (app/'public/index.php').write_text('<?php if(isset($_GET["slow"])){file_put_contents("/tmp/tensekai-deploy-'+str(os.getpid())+'","started"); usleep(2000000);} echo json_encode(["version"=>'+json.dumps(version)+',"php"=>PHP_VERSION,"ext"=>extension_loaded("tensekai_test_ext")?tensekai_test_version():null,"pid"=>getmypid()]);')
            for path in (app,app/'public',app/'public/index.php'):os.chown(path,uid,uid)
            app.chmod(0o700);(app/'public').chmod(0o700);(app/'public/index.php').chmod(0o600)
            effective_ini=ini
            if extension is not None:
                effective_ini=base/(name+'.ini');shutil.copy2(ini,effective_ini)
                module=modules.get(extension,base/'missing-extension.so')
                with effective_ini.open('a') as stream:stream.write('\nextension='+str(module)+'\n')
                effective_ini.chmod(0o644)
            cfg=base/(name+'.toml')
            cfg.write_text(f'[server]\nlisten="127.0.0.1:{PORT}"\nphp_threads=2\nmax_inflight=16\nhosts=["{host}"]\n[application]\nroot={json.dumps(str(app if not invalid else base/"missing-app"))}\n[php]\nini={json.dumps(str(effective_ini))}\n')
            if extension is not None:
                with cfg.open('a') as stream:stream.write('required_extensions=["tensekai_test_ext"]\n')
            if runtime_id:
                with cfg.open('a') as stream:stream.write('runtime_id='+json.dumps(runtime_id)+'\n')
            os.chown(cfg,0,uid);cfg.chmod(0o640)
            return cfg
        a=revision('a-v1','a.test',23301,'v1')
        b=revision('b-v1','b.test',23302,'b',extension='8.5.13')
        new=revision('a-v2','a.test',23301,'v2',runtime_id='php84',extension='8.4.28')
        bad=revision('a-bad','a.test',23301,'bad',True)
        wrong=revision('a-wrong','b.test',23301,'wrong')
        unknown=revision('a-unknown','a.test',23301,'unknown',runtime_id='unknown')
        mismatch=revision('a-mismatch','a.test',23301,'mismatch',runtime_id='mismatch')
        missing_ext=revision('a-missing-ext','a.test',23301,'missing-ext',runtime_id='php84',extension='missing')
        wrong_ext=revision('a-wrong-ext','a.test',23301,'wrong-ext',runtime_id='php84',extension='8.5.13')
        marker=base/'deploy.marker'
        def publish(name):
            tmp=base/'marker.tmp';tmp.write_text(name+'\n');tmp.chmod(0o600);tmp.replace(marker)
        publish(a.name)
        config=f'listen="127.0.0.1:{PORT}"\nisolate_users=true\nrestart_workers=true\ncgroup_parent={json.dumps(str(parent))}\n'
        config+=f'[runtimes.php85]\nbinary={json.dumps(str(runtime))}\nphp_version="8.5.13"\n[runtimes.php84]\nbinary={json.dumps(str(runtime84))}\nphp_version="8.4.28"\n[runtimes.mismatch]\nbinary={json.dumps(str(runtime84))}\nphp_version="8.5.13"\n'
        for host,uid,cfg in [('a.test',23301,a),('b.test',23302,b)]:
            config+=f'[[sites]]\nhosts=["{host}"]\nruntime_id="php85"\nconfig={json.dumps(str(cfg))}\nuid={uid}\ngid={uid}\n[sites.limits]\ncpu_millis=2000\nmemory_mib=1024\npids_max=128\n'
            if host=='a.test':config+=f'[sites.deploy]\nmarker={json.dumps(str(marker))}\ngeneration_memory_mib=512\ngeneration_pids_max=64\n'
        cfg=base/'master.toml';cfg.write_text(config);cfg.chmod(0o600)
        logfile=base/'master.log'
        started=pathlib.Path('/tmp')/f'tensekai-deploy-{os.getpid()}'
        def get(host,path='/'):
            conn=http.client.HTTPConnection('127.0.0.1',PORT,timeout=8)
            try:
                conn.request('GET',path,headers={'Host':host});r=conn.getresponse()
                assert r.status==200,(host,r.status)
                return json.loads(r.read())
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
                assert old['version']=='v1' and old['php']=='8.5.13' and other['php']=='8.5.13' and old['ext'] is None and other['ext']=='8.5.13'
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
                assert current['version']=='v2' and current['php']=='8.4.28' and current['ext']=='8.4.28' and current['pid']!=old['pid']
                assert get('b.test')==other
                t.join(8)
                assert result==[old] and not errors,(result,errors)
                wait_for(lambda:not (group/'generation-0').exists())
                for index,revision_path in enumerate([bad,wrong,unknown,mismatch,missing_ext,wrong_ext]):
                    publish(revision_path.name)
                    wait_for(lambda:logfile.read_text().count('TENSEKAI_DEPLOY_REJECTED')>=index+1)
                    assert get('a.test')==current and get('b.test')==other
                assert logfile.read_text().count('TENSEKAI_REQUIRED_EXTENSION_MISSING: tensekai_test_ext')>=2
                publish(a.name)
                wait_for(lambda:logfile.read_text().count('TENSEKAI_DEPLOY_ACTIVATED')==2)
                rollback=get('a.test')
                assert rollback['version']=='v1' and rollback['php']=='8.5.13' and rollback['ext'] is None and rollback['pid']!=current['pid']
                assert get('b.test')==other
                state=base/'.deploy.marker.last-good'
                assert state.read_text().strip()==a.name
                assert state.stat().st_mode&0o777==0o600 and state.stat().st_uid==0
                # Persist the alternate runtime across a master restart.
                publish(new.name)
                wait_for(lambda:logfile.read_text().count('TENSEKAI_DEPLOY_ACTIVATED')==3)
                switched=get('a.test');assert switched['php']=='8.4.28'
                assert state.read_text().strip()==new.name
                # Keep a malformed desired revision across a complete master restart.
                publish('../invalid.toml')
                wait_for(lambda:'TENSEKAI_DEPLOY_MARKER_INVALID' in logfile.read_text())
                p.send_signal(signal.SIGTERM);p.wait(timeout=30)
                assert p.returncode==0
                assert not list(parent.glob('tensekai-site-*'))
                p=subprocess.Popen([str(MASTER),'--config',str(cfg)],cwd='/',stdout=log,stderr=subprocess.STDOUT)
                wait_for(lambda:logfile.read_text().count('TENSEKAI_HANDOFF_READY')==2)
                restored=get('a.test')
                assert restored['version']=='v2' and restored['php']=='8.4.28' and restored['ext']=='8.4.28' and restored['pid']!=switched['pid']
                assert get('b.test')['version']=='b'
                assert state.read_text().strip()==new.name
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
        print('TENSEKAI_SHARED_EXTENSION_OK inotify atomic revision swap drain active request candidate rejection rollback unchanged other site and aggregate cgroup',flush=True)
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
