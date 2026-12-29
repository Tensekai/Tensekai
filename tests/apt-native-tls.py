#!/usr/bin/env python3
"""Verify primary native HTTPS on an already qualified .deb in a disposable CI VM."""
import http.client,json,os,pathlib,pwd,re,shutil,socket,ssl,subprocess as sp,sys
assert os.geteuid()==0 and os.environ.get('GITHUB_ACTIONS')=='true' and os.environ.get('TENSEKAI_DISPOSABLE_CI')=='1'
package=pathlib.Path(sys.argv[1]).resolve()
config=pathlib.Path('/etc/tensekai/kamisho.toml')
first=pathlib.Path('/etc/tensekai/sites/default')
second=pathlib.Path('/etc/tensekai/sites/tls-test-second')
doc=pathlib.Path('/var/www/tensekai')
doc2=pathlib.Path('/var/www/tensekai-tls-test-second')
for p in (config,first,second,doc,doc2,pathlib.Path('/var/lib/tensekai'),pathlib.Path('/var/lib/tensekai-runtime'),pathlib.Path('/usr/lib/tensekai')):
    assert not os.path.lexists(p),p
def run(*args,check=True):
    p=sp.run(list(map(str,args)),text=True,capture_output=True,timeout=180)
    if check and p.returncode:print(p.stdout,p.stderr,flush=True);p.check_returncode()
    return p
def ctl(*args,check=True):return run('systemctl',*args,'tensekai.service',check=check)
def absent(port):
    with socket.socket() as s:
        s.settimeout(.5);assert s.connect_ex(('127.0.0.1',port))!=0,port
def write(path,text,gid,mode=0o640):
    path.write_text(text);os.chown(path,0,gid);path.chmod(mode)
def cert(directory,host,gid):
    crt=directory/'site.crt';key=directory/'site.key'
    run('openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','2','-subj','/CN='+host,'-addext','subjectAltName=DNS:'+host,'-keyout',key,'-out',crt)
    for p in (crt,key):os.chown(p,0,gid);p.chmod(0o640)
    return crt,key
def request(host,crt=None):
    port=443 if crt else 80
    raw=socket.create_connection(('127.0.0.1',port),timeout=5)
    conn=ssl.create_default_context(cafile=str(crt)).wrap_socket(raw,server_hostname=host) if crt else raw
    try:
        conn.sendall(('GET /hello.php HTTP/1.1\r\nHost: '+host+'\r\nConnection: close\r\n\r\n').encode())
        r=http.client.HTTPResponse(conn);r.begin()
        return r.status,r.read(),r.getheader('Location')
    finally:conn.close()
try:
    absent(80);absent(443)
    run('apt-get','install','-y',package)
    assert ctl('is-active',check=False).returncode!=0
    account=pwd.getpwnam('tensekai-default')
    run('useradd','--no-create-home','--user-group','--home-dir','/nonexistent','--shell','/usr/sbin/nologin','tensekai-tls-test-second')
    account2=pwd.getpwnam('tensekai-tls-test-second')
    assert account.pw_uid!=account2.pw_uid
    second.mkdir(mode=0o755);doc2.mkdir(mode=0o755);(doc2/'htdocs').mkdir(mode=0o755)
    shutil.copyfile(first/'php.ini',second/'php.ini');os.chown(second/'php.ini',0,account2.pw_gid);(second/'php.ini').chmod(0o640)
    original=config.read_text()
    head,site=original.split('[[sites]]',1)
    head=head.replace('listen = "0.0.0.0:80"','listen = "0.0.0.0:443"\nhttp_listen = "0.0.0.0:80"\ntls = true\npublic_tls = true').replace('public_http = true\n','')
    master=head
    for host,directory,root,identity in [('first.tensekai.test',first,doc,account),('second.tensekai.test',second,doc2,account2)]:
        crt,key=cert(directory,host,identity.pw_gid)
        worker=(first/'initial.toml').read_text().replace('listen = "0.0.0.0:80"','listen = "0.0.0.0:443"')
        worker=re.sub(r'(?m)^hosts = .*$',f'hosts = ["{host}"]',worker)
        worker=worker.replace(str(doc),str(root)).replace(str(first/'php.ini'),str(directory/'php.ini'))
        worker=worker.replace('[application]',f'[server.tls]\ncertificate = {json.dumps(str(crt))}\nprivate_key = {json.dumps(str(key))}\n[application]')
        write(directory/'tls-live.toml',worker,identity.pw_gid)
        marker=directory/'current';write(marker,'tls-live.toml\n',0,0o600)
        script=root/'htdocs/hello.php'
        script.write_text('<?php echo json_encode(["site"=>'+json.dumps(host)+',"pid"=>getmypid(),"https"=>$_SERVER["HTTPS"]??"off","version"=>PHP_VERSION]);')
        script.chmod(0o644)
        block=re.sub(r'(?m)^hosts = .*$',f'hosts = ["{host}"]\ntransport = "both"',site)
        block=block.replace(str(first/'initial.toml'),str(directory/'tls-live.toml')).replace(str(first/'current'),str(marker))
        block=re.sub(r'(?m)^uid = \d+$',f'uid = {identity.pw_uid}',block)
        block=re.sub(r'(?m)^gid = \d+$',f'gid = {identity.pw_gid}',block)
        master+='[[sites]]'+block
    config.write_text(master)
    # A foreign TLS listener must remain bound; Tensekai must not partially start HTTP.
    with socket.socket() as foreign:
        foreign.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        foreign.bind(('0.0.0.0',443));foreign.listen()
        assert ctl('start',check=False).returncode!=0
        ctl('stop');absent(80)
        assert foreign.getsockname()[1]==443
        with socket.create_connection(('127.0.0.1',443),timeout=2) as client:
            peer,_=foreign.accept();peer.close()
    ctl('reset-failed',check=False)
    ctl('start');assert ctl('is-active').stdout.strip()=='active'
    for host,directory,identity in [('first.tensekai.test',first,account),('second.tensekai.test',second,account2)]:
        for crt in (None,directory/'site.crt'):
            code,body,_=request(host,crt);assert code==200,(code,body)
            data=json.loads(body);assert data['site']==host and data['version']==os.environ.get('TENSEKAI_EXPECTED_PHP_VERSION','8.5.14')
            assert data['https']==('on' if crt else 'off'),data
            status=pathlib.Path('/proc')/str(data['pid'])/'status'
            assert next(l for l in status.read_text().splitlines() if l.startswith('Uid:')).split()[1]==str(identity.pw_uid)
    ctl('stop');absent(80);absent(443)
    print('TENSEKAI_APT_NATIVE_TLS_OK two verified TLS domains, real PHP UID, HTTP, foreign port 443 preserved',flush=True)
except Exception:
    sp.run(['journalctl','-u','tensekai.service','--no-pager','-n','180'],check=False)
    raise
finally:
    ctl('stop',check=False)
