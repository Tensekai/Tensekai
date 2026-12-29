#!/usr/bin/env python3
"""Actual DNF/pacman transactions in disposable native distro containers."""
import hashlib,http.client,json,os,pathlib,pwd,signal,socket,subprocess as sp,sys,tempfile,time
assert os.geteuid()==0 and os.environ.get('TENSEKAI_DISPOSABLE_CI')=='1'
backend=sys.argv[1];v1=pathlib.Path(sys.argv[2]);v2=pathlib.Path(sys.argv[3])
assert backend in ('rpm','pacman') and v1.is_file() and v2.is_file()
root=pathlib.Path('/var/www/tensekai');config=pathlib.Path('/etc/tensekai/kamisho.toml')
assert not config.exists() and not root.exists()
def run(*args,check=True):
    r=sp.run(list(map(str,args)),stdout=sp.PIPE,stderr=sp.STDOUT,text=True,timeout=300)
    print(r.stdout,flush=True)
    if check:
        r.check_returncode()
        assert 'error: command failed to execute correctly' not in r.stdout and 'scriptlet failed' not in r.stdout.lower(),r.stdout
    return r
def install(p):run(*(['dnf','install','-y',p] if backend=='rpm' else ['pacman','-U','--noconfirm',p]))
def remove():run(*(['dnf','remove','-y','tensekai'] if backend=='rpm' else ['pacman','-R','--noconfirm','tensekai']))
def no_listener(port):
    with socket.socket() as s:s.settimeout(.3);assert s.connect_ex(('127.0.0.1',port))!=0
def installed():
    assert config.is_file() and (root/'htdocs/index.html').is_file()
    account=pwd.getpwnam('tensekai-default');assert account.pw_uid>=1000 and account.pw_shell.endswith('nologin')
    assert '/usr/lib/tensekai/tensekai-kami' in pathlib.Path('/usr/lib/systemd/system/tensekai.service').read_text()
    assert pathlib.Path('/usr/lib/systemd/system/tensekai-acme-renew.timer').is_file()
    no_listener(80);no_listener(443)
    assert not pathlib.Path('/etc/systemd/system/multi-user.target.wants/tensekai.service').exists()
    assert not pathlib.Path('/etc/systemd/system/timers.target.wants/tensekai-acme-renew.timer').exists()
    return account
install(v1);account=installed()
site=pathlib.Path('/etc/tensekai/sites/default/initial.toml')
(root/'htdocs/hello.php').write_text('<?php echo json_encode(["version"=>PHP_VERSION,"pid"=>getmypid()]);')
(root/'htdocs/hello.php').chmod(0o644)
before={p:p.read_bytes() for p in (config,site,root/'htdocs/index.html',root/'htdocs/hello.php')}
# An unrelated administrator unit must abort the real upgrade transaction.
external=pathlib.Path('/etc/systemd/system/tensekai.service')
assert not external.exists()
external.parent.mkdir(parents=True,exist_ok=True);external.write_text('[Unit]\nDescription=Foreign sentinel\n')
old_version=sp.check_output(['rpm','-q','tensekai'] if backend=='rpm' else ['pacman','-Q','tensekai'],text=True)
blocked=run(*(['dnf','install','-y',v2] if backend=='rpm' else ['pacman','-U','--noconfirm',v2]),check=False)
assert blocked.returncode!=0 and 'Foreign sentinel' in external.read_text()
assert sp.check_output(['rpm','-q','tensekai'] if backend=='rpm' else ['pacman','-Q','tensekai'],text=True)==old_version
external.unlink()
install(v2);assert installed().pw_uid==account.pw_uid
if os.environ.get('TENSEKAI_NOTICE_REQUIRED')=='1':
    notices=pathlib.Path('/usr/share/licenses/tensekai/rust-dependencies')
    assert (notices/'source-dependencies.cdx.json').is_file()
    assert (notices/'source-license-inventory.json').is_file()
    assert len(list(notices.rglob('*'))) > 286
    print('NATIVE_NOTICE_INSTALL_OK',flush=True)
assert all(p.read_bytes()==b for p,b in before.items())
with tempfile.TemporaryDirectory(prefix='tensekai-distro-test-',dir='/var/lib') as td:
    td=pathlib.Path(td);td.chmod(0o755)
    ini=pathlib.Path('/etc/tensekai/sites/default/php.ini')
    local=td/'server.toml'
    local.write_text('[server]\nlisten="127.0.0.1:6100"\nphp_threads=2\nmax_inflight=128\n[application]\nroot="/var/www/tensekai"\npublic="htdocs"\n[php]\nini='+json.dumps(str(ini))+'\n')
    local.chmod(0o644)
    log=td/'runtime.log'
    with log.open('w') as stream:
        p=sp.Popen(['setpriv',f'--reuid={account.pw_uid}',f'--regid={account.pw_gid}','--clear-groups','--no-new-privs','/usr/lib/tensekai/tensekai-runtime','--config',str(local)],stdout=stream,stderr=sp.STDOUT)
        try:
            until=time.monotonic()+60
            while True:
                assert p.poll() is None and time.monotonic()<until,log.read_text()
                c=http.client.HTTPConnection('127.0.0.1',6100,timeout=3)
                try:
                    c.request('GET','/hello.php');r=c.getresponse();body=r.read()
                    assert r.status==200,(r.status,body)
                    data=json.loads(body);assert data['version']==os.environ.get('TENSEKAI_TEST_EXPECTED_PHP_VERSION','8.5.14')
                    uid=next(l for l in pathlib.Path(f"/proc/{data['pid']}/status").read_text().splitlines() if l.startswith('Uid:')).split()[1]
                    assert uid==str(account.pw_uid)
                    break
                except OSError:time.sleep(.2)
                finally:c.close()
        finally:
            if p.poll() is None:p.send_signal(signal.SIGTERM);p.wait(timeout=20)
remove();assert all(p.read_bytes()==b for p,b in before.items())
install(v2);assert installed().pw_uid==account.pw_uid
assert all(p.read_bytes()==b for p,b in before.items())
print('TENSEKAI_NATIVE_DISTRO_PACKAGE_OK',backend,'first install, upgrade, Classic real UID, removal/reinstall retention',flush=True)
