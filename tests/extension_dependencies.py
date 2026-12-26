#!/usr/bin/env python3
"""Actual inotify publication, cgroup overlap, candidate rejection and independent site."""
import hashlib,http.client,json,os,pathlib,shutil,signal,subprocess,tempfile,time,threading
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
        dependency=base/'tensekai_test_dep.so'
        shutil.copy2(ROOT/'target/test-extensions/dependent-8.4.28/modules/tensekai_test_dep.so',dependency);dependency.chmod(0o644)
        def revision(name,host,uid,version,invalid=False,runtime_id=None,extension=None):
            app=base/name;(app/'public').mkdir(parents=True)
            (app/'public/index.php').write_text('<?php if(isset($_GET["slow"])){file_put_contents("/tmp/tensekai-deploy-'+str(os.getpid())+'","started"); usleep(2000000);} echo json_encode(["version"=>'+json.dumps(version)+',"php"=>PHP_VERSION,"ext"=>extension_loaded("tensekai_test_ext")?tensekai_test_version():null,"dep"=>extension_loaded("tensekai_test_dep")?tensekai_dep_version():null,"pid"=>getmypid()]);')
            for path in (app,app/'public',app/'public/index.php'):os.chown(path,uid,uid)
            app.chmod(0o700);(app/'public').chmod(0o700);(app/'public/index.php').chmod(0o600)
            cfg=base/(name+'.toml')
            cfg.write_text(f'[server]\nlisten="127.0.0.1:{PORT}"\nphp_threads=2\nmax_inflight=16\nhosts=["{host}"]\n[application]\nroot={json.dumps(str(app if not invalid else base/"missing-app"))}\n[php]\nini={json.dumps(str(ini))}\n')
            if extension is not None:
                with cfg.open('a') as stream:stream.write('extensions='+json.dumps(['missing' if extension=='missing' else 'tensekai_test_dep' if extension=='dependent' else 'tensekai_test_ext'])+'\n')
            if runtime_id:
                with cfg.open('a') as stream:stream.write('runtime_id='+json.dumps(runtime_id)+'\n')
            os.chown(cfg,0,uid);cfg.chmod(0o640)
            return cfg
        a=revision('a-v1','a.test',23301,'v1')
        b=revision('b-v1','b.test',23302,'b',extension='8.5.13')
        new=revision('a-v2','a.test',23301,'v2',runtime_id='php84',extension='dependent')
        bad=revision('a-bad','a.test',23301,'bad',True)
        wrong=revision('a-wrong','b.test',23301,'wrong')
        unknown=revision('a-unknown','a.test',23301,'unknown',runtime_id='unknown')
        mismatch=revision('a-mismatch','a.test',23301,'mismatch',runtime_id='mismatch')
        missing_ext=revision('a-missing-ext','a.test',23301,'missing-ext',runtime_id='php84',extension='missing')
        wrong_ext=revision('a-wrong-ext','a.test',23301,'wrong-ext',runtime_id='wrongabi',extension='8.5.13')
        wrong_version=revision('a-wrong-version','a.test',23301,'wrong-version',runtime_id='wrongversion',extension='8.4.28')
        marker=base/'deploy.marker'
        def publish(name):
            tmp=base/'marker.tmp';tmp.write_text(name+'\n');tmp.chmod(0o600);tmp.replace(marker)
        publish(a.name)
        catalog_marker=base/'catalog.marker'
        def publish_catalog(name):
            tmp=base/'catalog.tmp';tmp.write_text(name+'\n');tmp.chmod(0o600);tmp.replace(catalog_marker)
        def catalog_revision(name,with_module=True,bad_hash=False,wrong_version=False):
            path=base/(name+'.toml')
            data=f'[runtimes.php84]\nbinary={json.dumps(str(runtime84))}\nphp_version="8.4.28"\n'
            if with_module:
                digest='0'*64 if bad_hash else hashlib.sha256(modules['8.4.28'].read_bytes()).hexdigest()
                version='9.9.9' if wrong_version else '1.0.0'
                data+=f'[runtimes.php84.extensions.tensekai_test_ext]\npath={json.dumps(str(modules["8.4.28"]))}\nversion="{version}"\nsha256="{digest}"\n'
            path.write_text(data);path.chmod(0o600);return path
        initial_catalog=catalog_revision('catalog-v1',False)
        valid_catalog=catalog_revision('catalog-v2')
        corrupt_catalog=catalog_revision('catalog-invalid',bad_hash=True)
        removal_catalog=catalog_revision('catalog-removal',False)
        changed_catalog=catalog_revision('catalog-change',wrong_version=True)
        publish_catalog(initial_catalog.name)
        config=f'listen="127.0.0.1:{PORT}"\nisolate_users=true\nrestart_workers=true\ncatalog_marker={json.dumps(str(catalog_marker))}\ncgroup_parent={json.dumps(str(parent))}\n'
        for rid,binary,php,module,ext_version in [('php85',runtime,'8.5.13',modules['8.5.13'],'1.0.0'),('mismatch',runtime84,'8.5.13',None,None),('wrongabi',runtime84,'8.4.28',modules['8.5.13'],'1.0.0'),('wrongversion',runtime84,'8.4.28',modules['8.4.28'],'9.9.9')]:
            config+=f'[runtimes.{rid}]\nbinary={json.dumps(str(binary))}\nphp_version={json.dumps(php)}\n'
            if module:
                digest=hashlib.sha256(module.read_bytes()).hexdigest()
                config+=f'[runtimes.{rid}.extensions.tensekai_test_ext]\npath={json.dumps(str(module))}\nversion={json.dumps(ext_version)}\nsha256="{digest}"\n'
        for host,uid,cfg in [('a.test',23301,a),('b.test',23302,b)]:
            config+=f'[[sites]]\nhosts=["{host}"]\nruntime_id="php85"\nconfig={json.dumps(str(cfg))}\nuid={uid}\ngid={uid}\n[sites.limits]\ncpu_millis=2000\nmemory_mib=1024\npids_max=128\n'
            if host=='a.test':config+=f'[sites.deploy]\nmarker={json.dumps(str(marker))}\ngeneration_memory_mib=512\ngeneration_pids_max=64\n'
        cfg=base/'master.toml';cfg.write_text(config);cfg.chmod(0o600)
        invalid_cfg=base/'bad-checksum.toml';invalid_cfg.write_text(config.replace(hashlib.sha256(modules['8.5.13'].read_bytes()).hexdigest(),'0'*64));invalid_cfg.chmod(0o600)
        rejected=subprocess.run([str(MASTER),'--config',str(invalid_cfg)],cwd='/',capture_output=True,timeout=10)
        assert rejected.returncode!=0 and b'extension artifact checksum mismatch' in rejected.stderr,rejected.stderr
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
                master_pid=p.pid
                publish_catalog(corrupt_catalog.name)
                wait_for(lambda:'TENSEKAI_CATALOG_REJECTED: extension artifact checksum mismatch' in logfile.read_text())
                assert get('a.test')==old and get('b.test')==other
                store=base/'extensions';store.mkdir(mode=0o755)
                digest=hashlib.sha256(modules['8.4.28'].read_bytes()).hexdigest()
                args=[str(MASTER),'extension-import',str(cfg),'php84','tensekai_test_ext','1.0.0',str(modules['8.4.28']),str(store),digest]
                def reject(args,reason,**kwargs):
                    result=subprocess.run(args,capture_output=True,timeout=15,**kwargs)
                    assert result.returncode!=0 and reason in result.stderr,(result.stdout,result.stderr)
                reject(args,b'publication pending or rejected')
                publish_catalog(initial_catalog.name)
                reject(args[:-1]+['0'*64],b'source checksum mismatch')
                fake=base/'fake.so';fake.write_bytes(b'not ELF')
                reject(args[:6]+[str(fake),str(store),hashlib.sha256(fake.read_bytes()).hexdigest()],b'native ELF shared object')
                link=base/'symlink.so';link.symlink_to(modules['8.4.28'])
                reject(args[:6]+[str(link),str(store),digest],b'protected root-owned paths')
                assert not list(store.iterdir())
                # Execute a copy from a traversable directory as a nonprivileged user.
                cli=base/'master-cli';shutil.copy2(MASTER,cli);cli.chmod(0o755)
                reject([str(cli)]+args[1:],b'requires root administrator',user=23303,group=23303,extra_groups=[])
                # Real PHP module startup must reject incorrect ABI and version before publication.
                wrong_digest=hashlib.sha256(modules['8.5.13'].read_bytes()).hexdigest()
                reject(args[:6]+[str(modules['8.5.13']),str(store),wrong_digest],b'compatibility probe rejected')
                reject(args[:5]+['9.9.9']+args[6:],b'compatibility probe rejected')
                assert catalog_marker.read_text().strip()==initial_catalog.name
                assert (base/'.catalog.marker.last-good').read_text().strip()==initial_catalog.name
                # Failed probes may leave immutable, unreferenced artifacts.
                (store/(wrong_digest+'.so')).unlink()
                imported=subprocess.run(args,capture_output=True,timeout=15)
                assert imported.returncode==0 and b'TENSEKAI_EXTENSION_IMPORT_PUBLISHED' in imported.stdout,(imported.stdout,imported.stderr)
                valid_catalog=base/catalog_marker.read_text().strip()
                artifact=store/(digest+'.so')
                assert hashlib.sha256(artifact.read_bytes()).hexdigest()==digest and artifact.stat().st_uid==0
                assert artifact.stat().st_mode&0o022==0
                # Restoring the initial marker can itself emit ACTIVATED. Wait for
                # the exact durable revision produced by this import, not an old log.
                wait_for(lambda:(base/'.catalog.marker.last-good').read_text().strip()==valid_catalog.name)
                reject(args,b'extension already registered')
                assert catalog_marker.read_text().strip()==valid_catalog.name
                assert list(store.iterdir())==[artifact]
                dep_digest=hashlib.sha256(dependency.read_bytes()).hexdigest()
                dep_args=[str(MASTER),'extension-import',str(cfg),'php84','tensekai_test_dep','1.0.0',str(dependency),str(store),dep_digest]
                reject(dep_args,b'compatibility probe rejected')
                reject(dep_args+['missing'],b'extension not approved')
                reject(dep_args+['tensekai_test_dep'],b'invalid extension dependencies')
                reject(dep_args+['tensekai_test_ext','tensekai_test_ext'],b'invalid extension dependencies')
                assert catalog_marker.read_text().strip()==valid_catalog.name
                # Install the dependency through the checksum-pinned package entrypoint.
                package=base/'verified-package'
                package.mkdir(mode=0o755)
                module=package/'module.so'
                module.write_bytes(dependency.read_bytes())
                manifest=package/'manifest.toml'
                contents=(
                    'schema = 1\n'
                    'runtime_id = "php84"\n'
                    'php_version = "8.4.28"\n'
                    'module = "tensekai_test_dep"\n'
                    'version = "1.0.0"\n'
                    f'sha256 = "{dep_digest}"\n'
                    'requires = ["tensekai_test_ext"]\n'
                )
                def package_args(text):
                    manifest.write_text(text)
                    return [str(MASTER),'extension-install',str(cfg),str(manifest),str(store),
                            hashlib.sha256(manifest.read_bytes()).hexdigest()]
                original=package_args(contents)
                reject(original[:-1]+['0'*64],b'manifest checksum mismatch')
                reject(package_args(contents.replace('8.4.28','8.5.13')),b'PHP version mismatch')
                reject(package_args(contents.replace('schema = 1','schema = 2')),b'unsupported extension package schema')
                reject(package_args(contents+'artifact = "../outside.so"\n'),b'unknown field')
                reject(package_args(contents.replace(dep_digest,'0'*64)),b'extension source checksum mismatch')
                reject(package_args(contents.replace('["tensekai_test_ext"]','["missing"]')),b'extension not approved')
                assert catalog_marker.read_text().strip()==valid_catalog.name
                original=package_args(contents)
                imported=subprocess.run(original,capture_output=True,timeout=15)
                assert imported.returncode==0 and b'TENSEKAI_EXTENSION_IMPORT_PUBLISHED' in imported.stdout,(imported.stdout,imported.stderr)
                valid_catalog=base/catalog_marker.read_text().strip()
                wait_for(lambda:(base/'.catalog.marker.last-good').read_text().strip()==valid_catalog.name)
                assert (store/(dep_digest+'.so')).is_file()
                assert get('a.test')['dep'] is None and get('b.test')['dep'] is None
                assert p.pid==master_pid and get('a.test')==old and get('b.test')==other
                catalog_state=base/'.catalog.marker.last-good'
                assert catalog_state.read_text().strip()==valid_catalog.name
                for index,revision_path in enumerate([removal_catalog,changed_catalog],2):
                    publish_catalog(revision_path.name)
                    wait_for(lambda:logfile.read_text().count('TENSEKAI_CATALOG_REJECTED')>=index)
                    assert catalog_state.read_text().strip()==valid_catalog.name
                    assert get('a.test')==old and get('b.test')==other
                result=[];errors=[]
                def slow():
                    try:result.append(get('a.test','/?slow=1'))
                    except Exception as e:errors.append(str(e))
                t=threading.Thread(target=slow);t.start()
                wait_for(started.exists)
                publish(new.name)
                wait_for(lambda:'TENSEKAI_DEPLOY_ACTIVATED' in logfile.read_text())
                current=get('a.test')
                assert current['version']=='v2' and current['php']=='8.4.28' and current['ext']=='8.4.28' and current['dep']=='8.4.28' and current['pid']!=old['pid']
                assert get('b.test')==other
                t.join(8)
                assert result==[old] and not errors,(result,errors)
                wait_for(lambda:not (group/'generation-0').exists())
                for index,revision_path in enumerate([bad,wrong,unknown,mismatch,missing_ext,wrong_ext,wrong_version]):
                    publish(revision_path.name)
                    wait_for(lambda:logfile.read_text().count('TENSEKAI_DEPLOY_REJECTED')>=index+1)
                    assert get('a.test')==current and get('b.test')==other
                assert 'extension not approved for selected PHP runtime' in logfile.read_text()
                assert logfile.read_text().count('TENSEKAI_MANAGED_EXTENSION_MISMATCH: tensekai_test_ext')>=2
                publish(a.name)
                wait_for(lambda:logfile.read_text().count('TENSEKAI_DEPLOY_ACTIVATED')==2)
                rollback=get('a.test')
                assert rollback['version']=='v1' and rollback['php']=='8.5.13' and rollback['ext'] is None and rollback['dep'] is None and rollback['pid']!=current['pid']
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
                assert restored['version']=='v2' and restored['php']=='8.4.28' and restored['ext']=='8.4.28' and restored['dep']=='8.4.28' and restored['pid']!=switched['pid']
                assert get('b.test')['version']=='b'
                assert state.read_text().strip()==new.name
                assert catalog_state.read_text().strip()==valid_catalog.name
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
        print('TENSEKAI_EXTENSION_DEPENDENCIES_OK native dependency probe ordered transitive activation missing and duplicate rejection rollback recovery',flush=True)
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
