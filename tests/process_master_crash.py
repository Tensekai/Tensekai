#!/usr/bin/env python3
"""Real master SIGKILL/restart acceptance in a disposable isolated cgroup."""
import hashlib,http.client,json,os,pathlib,shutil,signal,socket,subprocess,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
MASTER=ROOT/'target/master/release/tensekai-kami'
RUNTIME=ROOT/'target/release/tensekai-runtime'
assert os.geteuid()==0
UID=24671
HOST='crash.test'
def quote(v):return json.dumps(str(v))
def wait(fn,seconds=25):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        try:
            value=fn()
            if value:return value
        except (OSError,subprocess.SubprocessError,http.client.HTTPException,ValueError):pass
        time.sleep(.1)
    raise AssertionError('master crash recovery condition timed out')
with socket.socket() as sock:
    sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
with tempfile.TemporaryDirectory(prefix='tensekai-crash-',dir='/var/lib') as td:
    base=pathlib.Path(td);base.chmod(0o755)
    runtime=base/'runtime';shutil.copyfile(RUNTIME,runtime);runtime.chmod(0o755)
    php_cli=base/'php-cli';shutil.copyfile(ROOT/'dist/tensekai-linux-x86_64/php-cli',php_cli);php_cli.chmod(0o555)
    cli_sha=hashlib.sha256(php_cli.read_bytes()).hexdigest()
    ini=base/'php.ini';shutil.copyfile(ROOT/'php.ini',ini);ini.chmod(0o644)
    app=base/'app';public=app/'public';public.mkdir(parents=True)
    script=public/'index.php';script.write_text('<?php echo "crash-fixture";')
    for p in (app,public,script):os.chown(p,UID,UID)
    app.chmod(0o700);public.chmod(0o700);script.chmod(0o600)
    state=base/'state';state.mkdir(mode=0o700)
    worker=base/'worker.toml'
    worker.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=2\nmax_inflight=8\nhosts=["{HOST}"]\n[application]\nroot={quote(app)}\n[php]\nini={quote(ini)}\n')
    os.chown(worker,0,UID);worker.chmod(0o640)
    marker=base/'worker.marker';marker.write_text(worker.name+'\n');marker.chmod(0o600)
    parent=pathlib.Path('/sys/fs/cgroup')/f'tensekai-crash-ci-{os.getpid()}';parent.mkdir()
    cfg=base/'master.toml';log=base/'master.log'
    proc=None
    def request():
        c=http.client.HTTPConnection('127.0.0.1',port,timeout=2)
        try:
            c.request('GET','/',headers={'Host':HOST});r=c.getresponse()
            return r.status==200 and r.read()==b'crash-fixture'
        finally:c.close()
    def launch():
        with log.open('ab') as output:
            return subprocess.Popen([str(MASTER),'--config',str(cfg)],stdout=output,stderr=subprocess.STDOUT,cwd='/')
    def cli(*args):
        r=subprocess.run([str(MASTER),'process','--state-dir',str(state),*args],capture_output=True,text=True,timeout=15)
        if r.returncode:raise subprocess.CalledProcessError(r.returncode,r.args,r.stdout,r.stderr)
        return json.loads(r.stdout)
    def status(name):
        return cli('status','--site',HOST,'--name',name)
    def groups():
        return set(p.name for p in parent.iterdir() if p.is_dir())
    def register(name):
        # Foreground shell with a detached child; both stay in the
        # supervisor-owned cgroup after an abrupt master exit.
        return cli('start','--site',HOST,'--name',name,'--cwd',str(app),'--','/bin/sh','-c','/usr/bin/setsid /bin/sleep 120 & wait')
    try:
        (parent/'cgroup.subtree_control').write_text('+cpu +memory +pids')
        cfg.write_text(f'listen="127.0.0.1:{port}"\nisolate_users=true\nrestart_workers=true\ncgroup_parent={quote(parent)}\nprocess_state_dir={quote(state)}\n[runtimes.php85]\nbinary={quote(runtime)}\nphp_version="8.5.13"\n[runtimes.php85.cli]\nbinary={quote(php_cli)}\nsha256="{cli_sha}"\n[[sites]]\nhosts=["{HOST}"]\nruntime_id="php85"\nconfig={quote(worker)}\nuid={UID}\ngid={UID}\n[sites.limits]\ncpu_millis=2000\nmemory_mib=512\npids_max=96\n[sites.deploy]\nmarker={quote(marker)}\ngeneration_memory_mib=256\ngeneration_pids_max=48\n')
        cfg.chmod(0o600)
        proc=launch();wait(request);wait(lambda:cli('list')==[])
        cli('start','--site',HOST,'--name','php-probe','--cwd',str(app),'--restart','never','--','php','-r','echo PHP_VERSION,"|",PHP_SAPI,"|",PHP_ZTS,"|",php_ini_loaded_file();')
        wait(lambda:status('php-probe')['state']['phase']=='completed')
        assert (state/f'site-{UID}-php-probe/stdout.log').read_text()==f'8.5.13|cli|1|{ini}'
        print('TENSEKAI_MANAGED_PHP_CLI_OK',flush=True)
        register('keep');register('stop')
        wait(lambda:status('keep')['state']['phase']=='running' and status('stop')['state']['phase']=='running')
        cli('stop','--site',HOST,'--name','stop')
        wait(lambda:status('stop')['state']['phase']=='stopped')
        cli('save')
        old=groups();assert any(x.startswith('tensekai-http-') for x in old)
        assert any(x.startswith(f'tensekai-process-{UID}-keep-') for x in old)
        proc.kill();proc.wait(timeout=10);proc=None
        # A partial event append represents an interrupted journal write.
        with (state/f'site-{UID}-keep/events.jsonl').open('ab') as file:file.write(b'{"incomplete"')
        proc=launch();wait(request)
        wait(lambda:status('keep')['state']['phase']=='running')
        assert status('stop')['state']['phase']=='stopped'
        assert status('php-probe')['state']['phase']=='completed'
        assert not old.intersection(groups()), 'old cgroup ownership not cleaned'
        assert len([x for x in groups() if x.startswith(f'tensekai-process-{UID}-keep-')])==1
        print('TENSEKAI_MASTER_CRASH_RESTORE_OK',flush=True)
        proc.send_signal(signal.SIGTERM);proc.wait(timeout=35);proc=None
        wait(lambda:not groups())
    except Exception:
        if log.exists():print(log.read_text(errors='replace')[-12000:],flush=True)
        raise
    finally:
        if proc is not None:
            if proc.poll() is None:proc.kill()
            proc.wait(timeout=10)
        # Only the test's freshly created private subtree.
        try:(parent/'cgroup.kill').write_text('1')
        except OSError:pass
        for p in sorted((p for p in parent.rglob('*') if p.is_dir()),key=lambda p:len(p.parts),reverse=True):
            try:p.rmdir()
            except OSError:pass
        parent.rmdir()
