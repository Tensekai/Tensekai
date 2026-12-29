#!/usr/bin/env python3
"""Signed APT first-install, upgrade and coexistence on disposable GitHub VM only."""
import hashlib,http.client,http.server,json,os,pathlib,pwd,shutil,socket,subprocess as sp,threading
assert os.geteuid()==0 and os.environ.get('GITHUB_ACTIONS')=='true' and os.environ.get('TENSEKAI_DISPOSABLE_CI')=='1'
V1=os.environ.get('TENSEKAI_CANDIDATE_DEB_V1','0.3.0~rc3.1');V2=os.environ.get('TENSEKAI_CANDIDATE_DEB_V2','0.3.0~rc3.2');expected_php=os.environ.get('TENSEKAI_EXPECTED_PHP_VERSION','8.5.14')
paths=[pathlib.Path(x) for x in ('/etc/tensekai','/var/lib/tensekai','/var/lib/tensekai-runtime','/var/www/tensekai','/opt/tensekai','/usr/bin/tensekai','/usr/local/bin/tensekai','/usr/lib/tensekai','/usr/lib/systemd/system/tensekai.service','/etc/systemd/system/tensekai.service')]
assert not any(os.path.lexists(p) for p in paths),'preflight: unexpected existing installation'
assert sp.run(['getent','passwd','tensekai-default']).returncode!=0
def run(*a,check=True,timeout=400):
    r=sp.run(list(map(str,a)),text=True,capture_output=True,timeout=timeout)
    if check and r.returncode:
        print('FAILED',a,r.returncode,r.stdout,r.stderr,flush=True);r.check_returncode()
    return r
def ctl(*a,check=True):return run('systemctl',*a,'tensekai.service',check=check,timeout=110)
def timer(*a,check=True):return run('systemctl',*a,'tensekai-acme-renew.timer',check=check,timeout=110)
current_host='127.0.0.1'
def get(path='/',host=None):
    host=host or current_host
    c=http.client.HTTPConnection('127.0.0.1',80,timeout=5)
    try:
        c.request('GET',path,headers={'Host':host});r=c.getresponse();return r.status,r.read()
    finally:c.close()
class Occupier(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200);self.end_headers();self.wfile.write(b'foreign listener unchanged')
    def log_message(self,*a):pass
server=http.server.ThreadingHTTPServer(('0.0.0.0',80),Occupier)
thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
installed=False
config=pathlib.Path('/etc/tensekai/kamisho.toml');site=pathlib.Path('/etc/tensekai/sites/default/initial.toml');doc=pathlib.Path('/var/www/tensekai/htdocs')
try:
    assert get()==(200,b'foreign listener unchanged')
    doc.parent.mkdir(parents=True);(doc.parent/'sentinel').write_text('keep')
    denied=run('apt-get','install','-y','tensekai='+V1,check=False)
    assert denied.returncode and (doc.parent/'sentinel').read_text()=='keep',denied
    (doc.parent/'sentinel').unlink();doc.parent.rmdir()
    run('apt-get','install','-y','tensekai='+V1);installed=True
    assert run('dpkg-query','-W','-f=$'+'{Version}','tensekai').stdout==V1
    assert get()==(200,b'foreign listener unchanged')
    assert ctl('is-active',check=False).returncode!=0 and ctl('is-enabled',check=False).returncode!=0
    assert timer('is-active',check=False).returncode!=0 and timer('is-enabled',check=False).returncode!=0
    assert run('systemctl','show','-p','FragmentPath','--value','tensekai-acme-renew.timer').stdout.strip()=='/usr/lib/systemd/system/tensekai-acme-renew.timer'
    denied_plan=run('tensekai','tls','renew-all',str(config),'--plan',check=False)
    assert denied_plan.returncode!=0 and 'scheduled ACME requires isolated public HTTP:80 and HTTPS:443' in denied_plan.stderr
    assert config.is_file() and config.stat().st_mode&0o777==0o600
    assert site.is_file() and (doc/'index.html').is_file()
    account=pwd.getpwnam('tensekai-default');assert account.pw_uid>=1000 and account.pw_gid>=1000 and account.pw_shell.endswith('nologin')
    assert site.stat().st_uid==0 and site.stat().st_gid==account.pw_gid and site.stat().st_mode&0o777==0o640
    assert doc.stat().st_uid==0 and doc.stat().st_mode&0o777==0o755
    master_text=config.read_text()
    catalog_marker=pathlib.Path("/etc/tensekai/runtimes/current")
    assert catalog_marker.read_text().strip()=="initial.toml" and catalog_marker.stat().st_mode&0o777==0o600
    assert 'listen = "0.0.0.0:80"' in master_text and 'public_http = true' in master_text
    assert 'acme_email' not in master_text and '[tls]' not in master_text
    failed=ctl('start',check=False);assert failed.returncode,failed.stdout+failed.stderr
    assert get()==(200,b'foreign listener unchanged')
    ctl('stop')
    assert ctl('is-active',check=False).returncode!=0
    assert ctl('show','-p','MainPID','--value').stdout.strip()=='0'
    server.shutdown();server.server_close();thread.join(timeout=5)
    ctl('start');assert ctl('is-active').stdout.strip()=='active'
    status,body=get();assert status==200 and b'Tensekai' in body and b'Your server is ready' in body,(status,body)
    try:
        assert get(host='unknown.invalid')[0]!=200
    except (ConnectionResetError,http.client.RemoteDisconnected):
        # The exact-host ingress may close an unrecognized connection
        # before dispatching HTTP. Only this negative probe allows a close.
        pass
    assert get()[0]==200
    assert any(line.split()[:2]==['default_php',expected_php] for line in run('tensekai','versions',str(config)).stdout.splitlines())
    with socket.socket() as check443:
        check443.settimeout(.5);assert check443.connect_ex(('127.0.0.1',443))!=0,'fresh install must not bind TLS without a certificate'
    (doc/'hello.php').write_text('<?php echo json_encode(["version"=>PHP_VERSION,"pid"=>getmypid()]);')
    (doc/'hello.php').chmod(0o644)
    ctl('restart')
    code,payload=get('/hello.php');assert code==200,(code,payload)
    php=json.loads(payload);assert php['version']==expected_php
    status=pathlib.Path(f"/proc/{php['pid']}/status").read_text()
    assert next(l for l in status.splitlines() if l.startswith('Uid:')).split()[1]==str(account.pw_uid)
    # Explicitly configure a pending native TLS virtual host (no enrolled
    # ACME account/email or external order). HTTP remains available.
    ctl('stop')
    current_host='timer.tensekai.test'
    import re
    acme=site.parent/'acme'
    (acme/'.well-known/acme-challenge').mkdir(parents=True,mode=0o755)
    master=config.read_text().replace('listen = "0.0.0.0:80"','listen = "0.0.0.0:443"\nhttp_listen = "0.0.0.0:80"\ntls = true\npublic_tls = true').replace('public_http = true\n','')
    master=re.sub(r'(?m)^hosts = .*$',f'hosts = ["{current_host}"]\ntransport = "both"\ninitial_tls = true\nacme_webroot = "{acme}"',master)
    config.write_text(master)
    worker=site.read_text().replace('listen = "0.0.0.0:80"','listen = "0.0.0.0:443"')
    worker=re.sub(r'(?m)^hosts = .*$',f'hosts = ["{current_host}"]',worker)
    site.write_text(worker)
    ctl('start');assert json.loads(get('/hello.php')[1])['version']==expected_php
    assert run('tensekai','tls','renew-all',str(config),'--plan').returncode==0
    run('systemctl','start','tensekai-acme-renew.service')
    before={p:p.read_bytes() for p in (config,site,catalog_marker,pathlib.Path('/etc/tensekai/runtimes/initial.toml'),doc/'index.html',doc/'hello.php')}
    sha=hashlib.sha256(pathlib.Path('/usr/lib/tensekai/release-manifest.json').read_bytes()).hexdigest()
    inode=(pathlib.Path('/var/lib/tensekai-runtime/releases')/sha/'php-cli').stat().st_ino
    # Explicit enrollment of only the scheduler in this disposable VM;
    # no site has acme_email, so no external ACME order may be made.
    timer('enable','--now');assert timer('is-active').stdout.strip()=='active'
    run('apt-get','install','-y','tensekai='+V2)
    assert timer('is-active').stdout.strip()=='active' and timer('is-enabled').stdout.strip()=='enabled'
    assert not pathlib.Path('/var/lib/tensekai/.apt-acme-timer-resume').exists()
    assert ctl('is-active').stdout.strip()=='active'
    assert all(p.read_bytes()==content for p,content in before.items())
    assert (pathlib.Path('/var/lib/tensekai-runtime/releases')/sha/'php-cli').stat().st_ino==inode
    assert pwd.getpwnam('tensekai-default').pw_uid==account.pw_uid
    assert json.loads(get('/hello.php')[1])['version']==expected_php
    ctl('stop');run('apt-get','install','-y','--allow-downgrades','tensekai='+V1)
    assert ctl('is-active',check=False).returncode!=0 and all(p.read_bytes()==content for p,content in before.items())
    run('apt-get','remove','-y','tensekai');installed=False
    assert timer('is-active',check=False).returncode!=0 and timer('is-enabled',check=False).returncode!=0
    assert not pathlib.Path('/usr/bin/tensekai').exists() and all(p.read_bytes()==content for p,content in before.items())
    run('apt-get','install','-y','tensekai='+V2);installed=True
    assert timer('is-active',check=False).returncode!=0 and timer('is-enabled',check=False).returncode!=0
    assert ctl('is-active',check=False).returncode!=0 and all(p.read_bytes()==content for p,content in before.items())
    run('apt-get','purge','-y','tensekai');installed=False
    assert all(p.read_bytes()==content for p,content in before.items())
    print('TENSEKAI_DEFAULT_APT_PRODUCTION_PROFILE_OK no_autostart conflict_preserved static_php isolated_uid upgrade_downgrade_reinstall',flush=True)
except Exception:
    sp.run(['journalctl','-u','tensekai.service','--no-pager','-n','180'],check=False)
    raise
finally:
    if thread.is_alive():server.shutdown();server.server_close();thread.join(timeout=5)
    ctl('stop',check=False)
    if installed or pathlib.Path('/usr/lib/tensekai').exists():run('apt-get','purge','-y','tensekai',check=False)
    # All paths verified absent on this disposable VM; retention tested above.
    for p in (pathlib.Path('/etc/tensekai'),pathlib.Path('/var/lib/tensekai'),pathlib.Path('/var/lib/tensekai-runtime'),doc.parent):
        if p.is_dir() and not p.is_symlink():shutil.rmtree(p)
    run('userdel','tensekai-default',check=False)
    run('systemctl','daemon-reload',check=False)
