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
        def revision(name,host,uid,version,invalid=False,runtime_id=None,ini_path=ini):
            app=base/name;(app/'public').mkdir(parents=True)
            (app/'public/index.php').write_text('<?php if(isset($_GET["slow"])){file_put_contents("/tmp/tensekai-deploy-'+str(os.getpid())+'","started"); usleep(2000000);} echo json_encode(["version"=>'+json.dumps(version)+',"php"=>PHP_VERSION,"pid"=>getmypid(),"memory"=>ini_get("memory_limit"),"precision"=>ini_get("precision")]);')
            for path in (app,app/'public',app/'public/index.php'):os.chown(path,uid,uid)
            app.chmod(0o700);(app/'public').chmod(0o700);(app/'public/index.php').chmod(0o600)
            cfg=base/(name+'.toml')
            cfg.write_text(f'[server]\nlisten="127.0.0.1:{PORT}"\nphp_threads=2\nmax_inflight=16\nhosts=["{host}"]\n[application]\nroot={json.dumps(str(app if not invalid else base/"missing-app"))}\n[php]\nini={json.dumps(str(ini_path))}\n')
            if runtime_id:
                with cfg.open('a') as stream:stream.write('runtime_id='+json.dumps(runtime_id)+'\n')
            os.chown(cfg,0,uid);cfg.chmod(0o640)
            return cfg
        a=revision('a-v1','a.test',23301,'v1')
        b=revision('b-v1','b.test',23302,'b')
        migrated=base/'migrated.ini';migrated.write_text(ini.read_text().replace('memory_limit=128M','memory_limit=256M')+'\nprecision=12\n');migrated.chmod(0o644)
        invalid_ini=base/'invalid.ini';invalid_ini.write_text(migrated.read_text().replace('date.timezone=UTC','date.timezone=Invalid/Timezone'));invalid_ini.chmod(0o644)
        new=revision('a-v2','a.test',23301,'v2',runtime_id='php84',ini_path=migrated)
        bad_ini=revision('a-bad-ini','a.test',23301,'invalid-ini',runtime_id='php84',ini_path=invalid_ini)
        bad=revision('a-bad','a.test',23301,'bad',True)
        wrong=revision('a-wrong','b.test',23301,'wrong')
        unknown=revision('a-unknown','a.test',23301,'unknown',runtime_id='unknown')
        mismatch=revision('a-mismatch','a.test',23301,'mismatch',runtime_id='mismatch')
        marker=base/'deploy.marker'
        def publish(name):
            tmp=base/'marker.tmp';tmp.write_text(name+'\n');tmp.chmod(0o600);tmp.replace(marker)
        publish(a.name)
        config=f'listen="127.0.0.1:{PORT}"\nisolate_users=true\nrestart_workers=true\ncgroup_parent={json.dumps(str(parent))}\n'
        config+=f'[runtimes.php85]\nbinary={json.dumps(str(runtime))}\nphp_version="8.5.13"\n[runtimes.php84]\nbinary={json.dumps(str(runtime84))}\nphp_version="8.4.28"\n[runtimes.mismatch]\nbinary={json.dumps(str(runtime84))}\nphp_version="8.5.13"\n'
        for host,uid,cfg in [('a.test',23301,a),('b.test',23302,b)]:
            config+=f'[[sites]]\nhosts=["{host}"]\nruntime_id="php85"\nvalidate_portable_ini={str(host=="a.test").lower()}\nconfig={json.dumps(str(cfg))}\nuid={uid}\ngid={uid}\n[sites.limits]\ncpu_millis=2000\nmemory_mib=1024\npids_max=128\n'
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
                assert old['version']=='v1' and old['php']=='8.5.13' and other['php']=='8.5.13'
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
                assert current['version']=='v2' and current['php']=='8.4.28' and current['pid']!=old['pid']
                assert current['memory']=='256M' and current['precision']=='12',current
                assert get('b.test')==other
                t.join(8)
                assert result==[old] and not errors,(result,errors)
                wait_for(lambda:not (group/'generation-0').exists())
                for index,revision_path in enumerate([bad_ini,bad,wrong,unknown,mismatch]):
                    publish(revision_path.name)
                    wait_for(lambda:logfile.read_text().count('TENSEKAI_DEPLOY_REJECTED')>=index+1)
                    assert get('a.test')==current and get('b.test')==other
                assert 'portable INI startup validation rejected candidate' in logfile.read_text(),logfile.read_text()
                publish(a.name)
                wait_for(lambda:logfile.read_text().count('TENSEKAI_DEPLOY_ACTIVATED')==2)
                rollback=get('a.test')
                assert rollback['version']=='v1' and rollback['php']=='8.5.13' and rollback['pid']!=current['pid']
                assert rollback['memory']=='128M',rollback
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
                assert restored['version']=='v2' and restored['php']=='8.4.28' and restored['pid']!=switched['pid']
                assert get('b.test')['version']=='b'
                assert state.read_text().strip()==new.name
                # Compose a fresh revision from the last-good generation,
                # retaining explicit overrides while taking the new defaults.
                old_defaults=base/'old-defaults.ini';old_defaults.write_text('memory_limit=256M\nprecision=14\n')
                target_defaults=base/'target-defaults.ini';target_defaults.write_text('memory_limit=384M\nprecision=15\ndate.timezone=UTC\ndisplay_errors=Off\n')
                overrides=base/'overrides.ini';overrides.write_text('precision=12\n');overrides.chmod(0o600)
                policy=base/'policy.ini';policy.write_text('display_errors=Off\n');policy.chmod(0o600)
                inventory=base/'inventory.txt';inventory.write_text('memory_limit\nprecision\ndate.timezone\ndisplay_errors\n')
                staged=base/'a-generated.toml';staged_ini=base/'a-generated.ini'
                args=[str(MASTER),'php-config-stage',str(cfg),'a.test','php85',str(old_defaults),str(overrides),str(target_defaults),str(inventory),str(policy),staged.name]
                before=marker.read_bytes()
                result=subprocess.run(args,capture_output=True,text=True,timeout=15)
                assert result.returncode==0,(result.stdout,result.stderr)
                assert 'TENSEKAI_PHP_REVISION_STAGED' in result.stdout
                assert marker.read_bytes()==before and state.read_text().strip()==new.name
                assert get('a.test')==restored
                for artifact in (staged,staged_ini):
                    assert artifact.stat().st_uid==0 and artifact.stat().st_gid==23301 and artifact.stat().st_mode&0o777==0o640
                assert 'precision=12' in staged_ini.read_text() and 'memory_limit=384M' in staged_ini.read_text()
                assert subprocess.run(args,capture_output=True,timeout=15).returncode!=0
                false_inventory=base/'false-inventory.txt';false_inventory.write_text('made_up_directive\n')
                invalid_args=args.copy();invalid_args[-3]=str(false_inventory);invalid_args[-1]='false-inventory.toml'
                result=subprocess.run(invalid_args,capture_output=True,text=True,timeout=15)
                assert result.returncode!=0 and 'provided inventory does not match' in result.stderr,result.stderr
                assert not (base/'false-inventory.toml').exists() and not (base/'false-inventory.ini').exists()
                receipt=base/'.a-generated.toml.stage-receipt'
                assert receipt.stat().st_uid==0 and receipt.stat().st_mode&0o777==0o600
                approve=[str(MASTER),'php-config-approve',str(cfg),'a.test',staged.name]
                # Malformed desired marker is not silently overwritten.
                assert subprocess.run(approve,capture_output=True,timeout=15).returncode!=0
                assert marker.read_bytes()==before and get('a.test')==restored
                publish(new.name)
                # Tampering with either staged artifact prevents publication.
                original=staged_ini.read_bytes();staged_ini.write_bytes(original+b'\n; modified\n')
                rejected=subprocess.run(approve,capture_output=True,text=True,timeout=15)
                assert rejected.returncode!=0 and 'checksum mismatch' in rejected.stderr,rejected.stderr
                assert marker.read_text().strip()==new.name
                staged_ini.write_bytes(original)
                # A second candidate prepared from the same source must become stale.
                stale_args=args.copy();stale_args[-1]='a-stale.toml'
                assert subprocess.run(stale_args,capture_output=True,timeout=15).returncode==0
                result=subprocess.run(approve,capture_output=True,text=True,timeout=15)
                assert result.returncode==0 and 'TENSEKAI_PHP_REVISION_REQUESTED' in result.stdout,(result.stdout,result.stderr)
                wait_for(lambda:state.read_text().strip()==staged.name)
                wait_for(lambda:get('a.test')['php']=='8.5.13')
                generated=get('a.test')
                assert generated['memory']=='384M' and generated['precision']=='12' and generated['version']=='v2',generated
                assert get('b.test')['version']=='b'
                assert overrides.read_text()=='precision=12\n'
                stale_approve=approve.copy();stale_approve[-1]='a-stale.toml'
                rejected=subprocess.run(stale_approve,capture_output=True,text=True,timeout=15)
                assert rejected.returncode!=0 and 'stale' in rejected.stderr,rejected.stderr
                assert marker.read_text().strip()==staged.name and get('a.test')==generated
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
        print('TENSEKAI_PHP_HOT_SWITCH_OK inotify atomic revision swap drain active request candidate rejection rollback unchanged other site and aggregate cgroup',flush=True)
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
