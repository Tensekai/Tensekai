#!/usr/bin/env python3
"""Install a pinned PHP runtime into a live catalog; explicit stage/approve only."""
import hashlib,http.client,json,os,pathlib,platform,shutil,signal,subprocess,tempfile,time,sys
ROOT=pathlib.Path(__file__).resolve().parents[1]
MASTER=pathlib.Path(sys.argv[1]).resolve()
OLD=pathlib.Path(sys.argv[2]).resolve()
NEW=pathlib.Path(sys.argv[3]).resolve()
PORT=18153
assert os.geteuid()==0 and os.environ.get('GITHUB_ACTIONS')=='true' and os.environ.get('TENSEKAI_DISPOSABLE_CI')=='1'
def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()
parent=pathlib.Path('/sys/fs/cgroup')/f'tensekai-runtime-install-{os.getpid()}'
parent.mkdir()
try:
    (parent/'cgroup.subtree_control').write_text('+cpu +memory +pids')
    with tempfile.TemporaryDirectory(prefix='tensekai-runtime-install-',dir='/var/lib') as td:
        base=pathlib.Path(td);base.chmod(0o755)
        store=base/'store';store.mkdir(mode=0o755)
        def package(version,source):
            directory=base/version
            shutil.copytree(source,directory)
            directory.chmod(0o755)
            return directory/'manifest.toml'
        old=package('8.5.14',OLD)
        new=package('8.4.29',NEW)
        import tomllib
        assert tomllib.loads(old.read_text())['schema']==2
        assert tomllib.loads(new.read_text())['schema']==3
        assert sha(new.with_name('opcache.so'))==tomllib.loads(new.read_text())['opcache_sha256']
        initial=base/'catalog-initial.toml';initial.write_text('[runtimes]\n');initial.chmod(0o600)
        catalog_marker=base/'catalog.marker';catalog_marker.write_text(initial.name+'\n');catalog_marker.chmod(0o600)
        catalog_state=base/'.catalog.marker.last-good'
        marker=base/'site.marker';state=base/'.site.marker.last-good'
        ini=base/'initial.ini';ini.write_text('memory_limit=128M\nprecision=12\ndate.timezone=UTC\n')
        config=f'listen="127.0.0.1:{PORT}"\nisolate_users=true\nrestart_workers=true\ncgroup_parent={json.dumps(str(parent))}\ncatalog_marker={json.dumps(str(catalog_marker))}\n'
        config+=f'[runtimes.php85]\nbinary={json.dumps(str(old.with_name("runtime")))}\nphp_version="8.5.14"\npackage={{manifest={json.dumps(str(old))},sha256="{sha(old)}"}}\ncli={{binary={json.dumps(str(old.with_name("php-cli")))},sha256="{sha(old.with_name("php-cli"))}"}}\n'
        for host,uid in [('a.test',23301),('b.test',23302)]:
            app=base/host;(app/'public').mkdir(parents=True)
            script=app/'public/index.php'
            script.write_text('<?php echo json_encode(["php"=>PHP_VERSION,"pid"=>getmypid(),"memory"=>ini_get("memory_limit"),"precision"=>ini_get("precision"),"opcache"=>phpversion("Zend OPcache")]);')
            for p in (app,app/'public',script):os.chown(p,uid,uid)
            app.chmod(0o700);(app/'public').chmod(0o700);script.chmod(0o600)
            worker=base/(host+'.toml')
            worker.write_text(f'[server]\nlisten="127.0.0.1:{PORT}"\nphp_threads=2\nmax_inflight=16\nhosts=["{host}"]\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\n')
            os.chown(worker,0,uid);worker.chmod(0o640)
            config+=f'[[sites]]\nhosts=["{host}"]\nruntime_id="php85"\nvalidate_portable_ini={str(host=="a.test").lower()}\nconfig={json.dumps(str(worker))}\nuid={uid}\ngid={uid}\n[sites.limits]\ncpu_millis=2000\nmemory_mib=1024\npids_max=128\n'
            if host=='a.test':
                marker.write_text(worker.name+'\n');marker.chmod(0o600)
                config+=f'[sites.deploy]\nmarker={json.dumps(str(marker))}\ngeneration_memory_mib=512\ngeneration_pids_max=64\n'
        cfg=base/'master.toml';cfg.write_text(config);cfg.chmod(0o600)
        logfile=base/'master.log'
        def run(*args):
            return subprocess.run([str(MASTER),*map(str,args)],capture_output=True,text=True,timeout=40)
        def get(host):
            c=http.client.HTTPConnection('127.0.0.1',PORT,timeout=3)
            try:
                c.request('GET','/',headers={'Host':host});r=c.getresponse()
                assert r.status==200,(host,r.status);return json.loads(r.read())
            finally:c.close()
        def wait(fn):
            end=time.monotonic()+30
            while time.monotonic()<end:
                try:
                    if fn():return
                except (OSError,http.client.HTTPException):pass
                time.sleep(.05)
            raise AssertionError(logfile.read_text())
        with logfile.open('wb') as log:
            p=subprocess.Popen([str(MASTER),'--config',str(cfg)],cwd='/',stdout=log,stderr=subprocess.STDOUT)
            try:
                wait(lambda:state.exists() and catalog_state.exists() and get('a.test')['php']=='8.5.14' and get('b.test')['php']=='8.5.14')
                before=get('a.test');other=get('b.test')
                assert before['opcache']=='8.5.14' and other['opcache']=='8.5.14'
                old_marker=catalog_marker.read_bytes()
                bad=base/'wrong-module';shutil.copytree(new.parent,bad)
                bad_manifest=bad/'manifest.toml';bad_manifest.chmod(0o644)
                bad_manifest.write_text(bad_manifest.read_text().replace(sha(new.with_name('opcache.so')),'0'*64))
                assert run('runtime-package-check',bad_manifest,sha(bad_manifest)).returncode!=0
                assert run('runtime-package-check',new,sha(new)).returncode==0
                args=['runtime-install',cfg,'php84',new,store,sha(new)]
                wrong=args.copy();wrong[-1]='0'*64
                assert run(*wrong).returncode!=0
                assert catalog_marker.read_bytes()==old_marker
                r=run(*args);assert r.returncode==0 and 'TENSEKAI_RUNTIME_INSTALL_REQUESTED' in r.stdout,(r.stdout,r.stderr)
                wait(lambda:catalog_state.read_bytes()==catalog_marker.read_bytes() and catalog_marker.read_bytes()!=old_marker)
                installed=store/sha(new)
                for name in ('runtime','php-cli','opcache.so','defaults.ini','manifest.toml'):
                    assert sha(installed/name)==sha(new.with_name(name))
                assert (installed/'php-cli').stat().st_mode&0o777==0o555
                catalog_text=(base/catalog_state.read_text().strip()).read_text()
                assert str(installed/'php-cli') in catalog_text and sha(installed/'php-cli') in catalog_text
                assert get('a.test')==before and get('b.test')==other
                accepted=catalog_marker.read_bytes()
                assert run(*args).returncode!=0 and catalog_marker.read_bytes()==accepted
                # Stage using both pinned default files, without manual paths.
                overrides=base/'overrides.ini';overrides.write_text('memory_limit=256M\nprecision=12\n');overrides.chmod(0o600)
                policy=base/'policy.ini';policy.write_text('display_errors=Off\n');policy.chmod(0o600)
                stage=['php-config-stage',cfg,'a.test','php84','auto',overrides,'auto','auto',policy,'generated.toml']
                r=run(*stage);assert r.returncode==0,(r.stdout,r.stderr)
                assert get('a.test')==before
                r=run('php-config-approve',cfg,'a.test','generated.toml');assert r.returncode==0,(r.stdout,r.stderr)
                wait(lambda:state.read_text().strip()=='generated.toml' and get('a.test')['php']=='8.4.29')
                active=get('a.test')
                assert active['memory']=='256M' and active['precision']=='12' and active['opcache']=='8.4.29' and active['pid']!=before['pid'],active
                assert get('b.test')==other
                # Verify the real installed CLI under the same unprivileged
                # site identity, against the exact approved generated INI.
                import tomllib
                revision=tomllib.loads((base/'generated.toml').read_text())
                effective=base/revision['php']['ini']
                assert 'zend_extension='+str(installed/'opcache.so') in effective.read_text().splitlines()
                cli_result=subprocess.run(['/usr/bin/setpriv','--reuid=23301','--regid=23301','--clear-groups','--no-new-privs',
                    str(installed/'php-cli'),'-c',str(effective),'-r','echo json_encode([PHP_VERSION,PHP_SAPI,ini_get("memory_limit"),ini_get("precision"),phpversion("Zend OPcache")]);'],
                    capture_output=True,text=True,timeout=15,cwd=str(base/'a.test'),env={'PHP_INI_SCAN_DIR':''})
                assert cli_result.returncode==0,cli_result.stderr
                assert json.loads(cli_result.stdout)==['8.4.29','cli','256M','12','8.4.29'],cli_result.stdout
                # New identity can reuse verified content, without overwrite.
                same=args.copy();same[2]='php84-alias'
                r=run(*same);assert r.returncode==0,(r.stdout,r.stderr)
                wait(lambda:catalog_state.read_bytes()==catalog_marker.read_bytes() and catalog_marker.read_bytes()!=accepted)
                assert get('a.test')==active and get('b.test')==other
                # Original generation stays available for rollback.
                tmp=base/'rollback.tmp';tmp.write_text('a.test.toml\n');tmp.chmod(0o600);tmp.replace(marker)
                wait(lambda:state.read_text().strip()=='a.test.toml' and get('a.test')['php']=='8.5.14')
                assert get('a.test')['memory']=='128M' and get('b.test')==other
            finally:
                if p.poll() is None:p.send_signal(signal.SIGTERM)
                try:p.wait(timeout=30)
                except subprocess.TimeoutExpired:p.kill();p.wait()
            assert p.returncode==0,logfile.read_text()
        print('TENSEKAI_RUNTIME_OPCACHE_PACKAGE_OK verified legacy module, protected catalog, actual HTTP and CLI, explicit activation and rollback',flush=True)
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
