#!/usr/bin/env python3
"""One master, distinct public HTTP and TLS sites, independent generation swap."""
import http.client,http.server,json,os,pathlib,shutil,signal,socket,ssl,subprocess,tempfile,threading,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
MASTER=ROOT/'target/master/release/tensekai-kami'
HTTP=18183
HTTPS=18184
assert os.geteuid()==0
with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as probe:
    probe.connect(('192.0.2.1',80));ADDRESS=probe.getsockname()[0]
assert not ADDRESS.startswith('127.')
parent=pathlib.Path('/sys/fs/cgroup')/f'tensekai-dual-{os.getpid()}'
parent.mkdir()
try:
    (parent/'cgroup.subtree_control').write_text('+cpu +memory +pids')
    with tempfile.TemporaryDirectory(prefix='tensekai-dual-',dir='/var/lib') as td:
        base=pathlib.Path(td);base.chmod(0o755)
        runtime=base/'runtime';shutil.copyfile(ROOT/'target/release/tensekai-runtime',runtime);runtime.chmod(0o755)
        ini=base/'php.ini';shutil.copyfile(ROOT/'php.ini',ini);ini.chmod(0o644)
        cert=base/'b.crt';key=base/'b.key'
        subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','2','-subj','/CN=b.test','-addext','subjectAltName=DNS:b.test','-keyout',str(key),'-out',str(cert)],check=True,capture_output=True)
        os.chown(key,0,23302);key.chmod(0o640)
        text=f'listen="0.0.0.0:{HTTPS}"\nhttp_listen="0.0.0.0:{HTTP}"\ntls=true\npublic_tls=true\nisolate_users=true\nrestart_workers=true\naudit_log=true\ncgroup_parent={json.dumps(str(parent))}\n[runtimes.php85]\nbinary={json.dumps(str(runtime))}\nphp_version="8.5.13"\n'
        class ProxyBackend(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                body=json.dumps({'upstream':self.headers.get('Host'),'ip':self.headers.get('X-Forwarded-For'),'scheme':self.headers.get('X-Forwarded-Proto')}).encode()
                self.send_response(200);self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
            def log_message(self,*args):pass
        proxy_backend=http.server.ThreadingHTTPServer(('127.0.0.1',0),ProxyBackend)
        threading.Thread(target=proxy_backend.serve_forever,daemon=True).start()
        proxy_second=http.server.ThreadingHTTPServer(('127.0.0.1',0),ProxyBackend)
        threading.Thread(target=proxy_second.serve_forever,daemon=True).start()
        for host,uid,port,transport in [('a.test',23301,HTTP,'http'),('b.test',23302,HTTPS,'https')]:
            app=base/host;(app/'public').mkdir(parents=True)
            script=app/'public/index.php'
            script.write_text('<?php echo json_encode(["host"=>'+json.dumps(host)+',"pid"=>getmypid(),"ip"=>$_SERVER["REMOTE_ADDR"],"https"=>$_SERVER["HTTPS"]??"off"]);')
            for p in (app,app/'public',script):os.chown(p,uid,uid)
            app.chmod(0o700);(app/'public').chmod(0o700);script.chmod(0o600)
            worker=base/(host+'.toml')
            worker_text=f'[server]\nlisten="0.0.0.0:{port}"\nphp_threads=2\nmax_inflight=16\nhosts=["{host}"]\n'
            if transport=='https':
                worker_text+=f'[server.tls]\ncertificate={json.dumps(str(cert))}\nprivate_key={json.dumps(str(key))}\n'
            worker.write_text(worker_text+f'[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\n')
            with worker.open('a') as out:
                out.write(f'\n[[proxy.routes]]\nprefix="/upstream/"\naddress="127.0.0.1:{proxy_backend.server_port}"\nhost="{host}"\n')
                out.write('\n[[proxy.routes]]\nprefix="/balanced/"\n')
                for endpoint in (proxy_backend,proxy_second):
                    out.write(f'[[proxy.routes.upstreams]]\naddress="127.0.0.1:{endpoint.server_port}"\nhost="{host}"\n')
            os.chown(worker,0,uid);worker.chmod(0o640)
            marker=base/(host+'.marker');marker.write_text(worker.name+'\n');marker.chmod(0o600)
            text+=f'[[sites]]\nhosts=["{host}"]\ntransport="{transport}"\nruntime_id="php85"\nconfig={json.dumps(str(worker))}\nuid={uid}\ngid={uid}\n[sites.limits]\ncpu_millis=2000\nmemory_mib=1024\npids_max=128\n[sites.deploy]\nmarker={json.dumps(str(marker))}\ngeneration_memory_mib=512\ngeneration_pids_max=64\n'
        POLICY=os.environ.get('TENSEKAI_TEST_HTTP_POLICY')=='1'
        INITIAL=os.environ.get('TENSEKAI_TEST_INITIAL_TLS')=='1'
        DUAL_ACME=os.environ.get('TENSEKAI_TEST_DUAL_ACME')=='1' or INITIAL
        DUAL=os.environ.get('TENSEKAI_TEST_DUAL_SITE')=='1' or DUAL_ACME
        assert not (POLICY and DUAL)
        GHOST=not (POLICY or DUAL)
        if GHOST:
            # Managed downloads are exercised by the existing base dual-ingress
            # test. Other modes keep their original cache/ACME fixtures.
            text=text.replace('transport="https"\n','transport="https"\nshared_downloads=true\n')
            app=base/'b.test';private=app/'private';private.mkdir()
            os.chown(private,23302,23302);private.chmod(0o700)
            source=private/'report.pdf';source.write_bytes(b'0123456789'*20000)
            os.chown(source,23302,23302);source.chmod(0o600)
            script=app/'public/index.php'
            script.write_text("""<?php
$path=parse_url($_SERVER['REQUEST_URI'],PHP_URL_PATH);
if ($path==='/issue' || $path==='/dynamic' || $path==='/revoke') {
    if (($_SERVER['HTTP_AUTHORIZATION']??'')!=='Bearer fixture') {http_response_code(403);return;}
    header('Content-Type: application/json');
    if ($path==='/revoke') {echo json_encode(['revoked'=>server_revoke_download($_GET['url']??'')]);return;}
    $url=$path==='/dynamic' ? server_create_download_from_data(str_repeat('abc',100000),'generated.pdf') : server_create_download('files/report.pdf');
    echo json_encode(['url'=>$url,'pid'=>getmypid()]);return;
}
echo json_encode(['host'=>'b.test','pid'=>getmypid(),'ip'=>$_SERVER['REMOTE_ADDR'],'https'=>$_SERVER['HTTPS']??'off']);
""")
            worker=base/'b.test.toml'
            with worker.open('a') as out:out.write('\n[private_delivery]\nallow_php=true\nghost_links=true\ndynamic_spool_mapping="files"\n[private_delivery.mappings]\nfiles="private"\n')
        if DUAL:
            text=text.replace('transport="https"','transport="both"')
            app=base/'b.test';rules=app/'Madosho.rules'
            rules.write_text('Cache On\nCache Exact /cached TTL=60\n');os.chown(rules,23302,23302);rules.chmod(0o600)
            script=app/'public/index.php'
            script.write_text('<?php if ($_SERVER["REQUEST_URI"]==="/cached") header("Cache-Control: public, s-maxage=60"); echo json_encode(["host"=>"b.test","pid"=>getmypid(),"ip"=>$_SERVER["REMOTE_ADDR"],"https"=>$_SERVER["HTTPS"]??"off","scheme"=>$_SERVER["REQUEST_SCHEME"],"port"=>$_SERVER["SERVER_PORT"],"nonce"=>$_SERVER["REQUEST_URI"]==="/cached"?bin2hex(random_bytes(8)):null]);')
        if DUAL and not INITIAL:
            worker=base/'b.test.toml'
            worker.write_text(worker.read_text().replace('[server.tls]\n','http2_max_streams=4\n[server.tls]\n')+'\n[access.connections]\nmax_total=8\nmax_per_ip=4\n')
        token='abcDEF0123456789_abcdefghijklmnop'
        challenge=base/'acme-b'/'.well-known/acme-challenge';challenge.mkdir(parents=True)
        (challenge/token).write_text(token+'.'+'x'*43)
        if DUAL_ACME:
            text=text.replace('transport="both"\n','transport="both"\nacme_webroot='+json.dumps(str(challenge.parent.parent))+'\n')
            for directory in (challenge.parent.parent,challenge.parent,challenge):directory.chmod(0o755)
            (challenge/token).chmod(0o644)
            # A malicious/unrelated file, symlink and bad authorization must never be served.
            (challenge/('y'*32)).symlink_to(challenge/token)
            (challenge/('z'*32)).write_text('invalid')
            (challenge/('w'*32)).write_text('w'*32+'.'+'x'*43);os.chown(challenge/('w'*32),23302,23302)
        if INITIAL:
            text=text.replace('transport="both"\n','transport="both"\ninitial_tls=true\n')
            pending=base/'b.pending.toml';pending.write_text((base/'b.test.toml').read_text().split('[server.tls]')[0]+'[application]\n'+(base/'b.test.toml').read_text().split('[application]\n')[1]);os.chown(pending,0,23302);pending.chmod(0o640)
            (base/'b.test.marker').write_text(pending.name+'\n')
            source_key=base/'initial-private.pem';shutil.copyfile(key,source_key);source_key.chmod(0o600)
        if POLICY:
            text=text.replace('transport="https"\n','transport="https"\nredirect_https=true\nacme_webroot='+json.dumps(str(challenge.parent.parent))+'\n')
        cfg=base/'master.toml';cfg.write_text(text);cfg.chmod(0o600)
        for label,bad in [('missing-mode',text.replace('transport="http"\n','')),('same-port',text.replace(f'http_listen="0.0.0.0:{HTTP}"',f'http_listen="0.0.0.0:{HTTPS}"')),('invalid-mode',text.replace('transport="http"','transport="invalid"'))]:
            path=base/(label+'.toml');path.write_text(bad);path.chmod(0o600)
            r=subprocess.run([str(MASTER),'--config',str(path)],capture_output=True,timeout=10)
            assert r.returncode!=0,(label,r.stdout,r.stderr)
        if DUAL:
            invalid=base/'dual-policy.toml';invalid.write_text(text.replace('transport="both"','transport="both"\nredirect_https=true'));invalid.chmod(0o600)
            r=subprocess.run([str(MASTER),'--config',str(invalid)],capture_output=True,timeout=10);assert r.returncode!=0
        ctx=ssl.create_default_context(cafile=str(cert))
        def get(host,tls,path='/',extra='',cache_probe=False):
            with socket.create_connection((ADDRESS,HTTPS if tls else HTTP),timeout=3) as raw:
                s=ctx.wrap_socket(raw,server_hostname=host) if tls else raw
                try:
                    connection='' if cache_probe else 'Connection: close\r\n'
                    s.sendall(f'GET {path} HTTP/1.1\r\nHost: {host}\r\n{extra}{connection}\r\n'.encode())
                    r=http.client.HTTPResponse(s);r.begin();assert r.status==200
                    body=json.loads(r.read())
                    return (body,r.getheader('Age')) if cache_probe else body
                finally:
                    if tls:s.close()
        def download_request(path,headers=None,method='GET'):
            with socket.create_connection((ADDRESS,HTTPS),timeout=5) as raw:
                with ctx.wrap_socket(raw,server_hostname='b.test') as s:
                    extra=''.join(f'{k}: {v}\r\n' for k,v in (headers or {}).items())
                    s.sendall(f'{method} {path} HTTP/1.1\r\nHost: b.test\r\n{extra}Connection: close\r\n\r\n'.encode())
                    r=http.client.HTTPResponse(s,method=method);r.begin()
                    return r.status,{k.lower():v for k,v in r.getheaders()},r.read()
        def issue_ghost(path):
            status,h,data=download_request(path,{'Authorization':'Bearer fixture'})
            obj=json.loads(data)
            assert status==200 and isinstance(obj['url'],str),obj
            proof={'Cookie':h['set-cookie'].split(';',1)[0]}
            assert download_request(obj['url'])[0]==404
            return obj['url'],proof
        logfile=base/'master.log'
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
                wait(lambda:logfile.read_text().count('TENSEKAI_HANDOFF_READY')==2)
                a=get('a.test',False)
                if INITIAL:
                    before=get('b.test',False);assert before['https']=='off' and before['scheme']=='http' and int(before['port'])==HTTP
                    def tls_unavailable():
                        try:get('b.test',True);raise AssertionError('TLS available without a certificate')
                        except (OSError,http.client.HTTPException):pass
                    tls_unavailable()
                    c=http.client.HTTPConnection(ADDRESS,HTTP,timeout=3)
                    try:
                        c.request('GET','/.well-known/acme-challenge/'+token,headers={'Host':'b.test'});r=c.getresponse();assert r.status==200 and r.read()==(token+'.'+'x'*43).encode()
                    finally:c.close()
                    marker=base/'b.test.marker';old=marker.read_bytes()
                    def reconcile(private):
                        return subprocess.run([str(MASTER),'tls-reconcile',str(cfg),'b.test',str(cert),str(private),str(cert)],capture_output=True,text=True,timeout=15)
                    bad=reconcile(cert);assert bad.returncode!=0 and marker.read_bytes()==old,(bad.stdout,bad.stderr)
                    assert get('b.test',False)==before;tls_unavailable()
                    ok=reconcile(source_key);assert ok.returncode==0,(ok.stdout,ok.stderr)
                    state=base/'.b.test.marker.last-good'
                    wait(lambda:state.read_bytes()==marker.read_bytes() and get('b.test',True)['pid']!=before['pid'])
                    assert get('b.test',False)['pid']==get('b.test',True)['pid'] and get('a.test',False)==a
                    # Already activated: reject replay of pre-certificate revision.
                    accepted=marker.read_bytes();tmp=base/'publish.tmp';tmp.write_bytes(old);tmp.chmod(0o600);tmp.replace(marker)
                    wait(lambda:'cannot downgrade activated TLS' in logfile.read_text())
                    assert state.read_bytes()==accepted and get('b.test',True)['https']=='on'
                    tmp=base/'publish.tmp';tmp.write_bytes(accepted);tmp.chmod(0o600);tmp.replace(marker)
                b=get('b.test',True)
                assert a['host']=='a.test' and a['https']=='off' and b['host']=='b.test' and b['https']=='on'
                assert a['ip']==b['ip']==ADDRESS
                for host,tls in [('a.test',False),('b.test',True)]:
                    assert get(host,tls,'/upstream/echo')=={'upstream':f'{host}:{proxy_backend.server_port}','ip':ADDRESS,'scheme':'https' if tls else 'http'}
                    assert {get(host,tls,'/balanced/echo')['upstream'] for _ in range(2)}=={f'{host}:{proxy_backend.server_port}',f'{host}:{proxy_second.server_port}'}
                for host,tls in ([('a.test',True)] if POLICY or DUAL else [('a.test',True),('b.test',False)]):
                    try:get(host,tls);raise AssertionError('wrong transport routed')
                    except (OSError,http.client.HTTPException):pass
                if DUAL and not INITIAL:
                    from h2_settings import advertised_limit
                    assert advertised_limit(ADDRESS,HTTPS,'b.test',str(cert))==4
                    # Both listeners share one site TCP admission table. Keep
                    # two HTTP and two TLS connections open, then try a fifth.
                    held=[]
                    try:
                        for secure in (False,True,False,True):
                            raw=socket.create_connection((ADDRESS,HTTPS if secure else HTTP),timeout=3)
                            conn=ctx.wrap_socket(raw,server_hostname='b.test') if secure else raw
                            held.append(conn)
                            conn.sendall(b'GET / HTTP/1.1\r\nHost: b.test\r\n\r\n')
                            response=http.client.HTTPResponse(conn);response.begin();assert response.status==200;response.read()
                        for secure in (False,True):
                            raw=socket.create_connection((ADDRESS,HTTPS if secure else HTTP),timeout=3)
                            conn=raw
                            try:
                                if secure:conn=ctx.wrap_socket(raw,server_hostname='b.test')
                                conn.sendall(b'GET / HTTP/1.1\r\nHost: b.test\r\n\r\n')
                                assert conn.recv(1)==b'', 'fifth site connection accepted'
                            except (ConnectionResetError,BrokenPipeError,ssl.SSLError):pass
                            finally:conn.close()
                        assert get('a.test',False)==a
                    finally:
                        for conn in held:conn.close()
                    time.sleep(.2)
                    assert get('b.test',True)['pid']==b['pid']
                if DUAL:
                    plain=get('b.test',False,extra='X-Forwarded-Proto: https\r\n')
                    secure=get('b.test',True,extra='X-Forwarded-Proto: http\r\n')
                    assert plain['pid']==secure['pid']==b['pid'] and plain['https']=='off' and secure['https']=='on'
                    assert plain['scheme']=='http' and secure['scheme']=='https' and int(plain['port'])==HTTP and int(secure['port'])==HTTPS
                    # Connection-nominated headers intentionally bypass the cache.
                    # Use ordinary HTTP/1.1 persistent requests for cache probes,
                    # and require Age to prove hits rather than infer from bodies.
                    clear,age=get('b.test',False,'/cached',cache_probe=True)
                    encrypted,age_tls=get('b.test',True,'/cached',cache_probe=True)
                    assert age is None and age_tls is None,(clear,encrypted,age,age_tls)
                    assert clear['https']=='off' and encrypted['https']=='on' and clear['nonce']!=encrypted['nonce']
                    for tls,expected in [(False,clear),(True,encrypted)]:
                        hit,age=get('b.test',tls,'/cached',cache_probe=True)
                        assert hit==expected and age is not None,(tls,expected,hit,age,logfile.read_text())
                        bypass=get('b.test',tls,'/cached')
                        assert bypass['nonce']!=expected['nonce']
                        hit,age=get('b.test',tls,'/cached',cache_probe=True)
                        assert hit==expected and age is not None,(tls,expected,hit,age)
                if DUAL_ACME:
                    prefix='/.well-known/acme-challenge/'
                    c=http.client.HTTPConnection(ADDRESS,HTTP,timeout=3)
                    def request(path,host='b.test',method='GET',headers=None):
                        c.request(method,path,headers={'Host':host,**(headers or {})})
                        r=c.getresponse();return r.status,r.getheader('Cache-Control'),r.read()
                    try:
                        assert json.loads(request('/')[2])['pid']==b['pid']
                        sock=c.sock;assert sock is not None
                        assert request(prefix+token)==(200,'no-store',(token+'.'+'x'*43).encode())
                        assert c.sock is sock
                        for invalid in ('y'*32,'z'*32,'w'*32,'q'*32):
                            assert request(prefix+invalid)==(404,'no-store',b'')
                        assert request(prefix+token+'?q=1')[0]==400
                        assert request(prefix+token,method='POST')[0]==400
                        assert request(prefix+token,host='a.test')[0]==421
                        assert c.sock is sock
                        (challenge/token).unlink()
                        assert request(prefix+token)==(404,'no-store',b'')
                        assert json.loads(request('/')[2])['pid']==b['pid']
                        assert c.sock is sock
                    finally:c.close()
                    with socket.create_connection((ADDRESS,HTTPS),timeout=3) as raw:
                        with ctx.wrap_socket(raw,server_hostname='b.test') as secure:
                            secure.sendall(f'GET {prefix}{token} HTTP/1.1\r\nHost: b.test\r\nConnection: close\r\n\r\n'.encode())
                            r=http.client.HTTPResponse(secure);r.begin();assert r.status==404 and r.read()==b''
                    # Challenge handling remains enabled after a new generation.
                    (challenge/token).write_text(token+'.'+'x'*43);(challenge/token).chmod(0o644)
                if POLICY:
                    def response(host,path,method='GET',headers=None):
                        c=http.client.HTTPConnection(ADDRESS,HTTP,timeout=3)
                        try:
                            c.request(method,path,headers={'Host':host,**(headers or {})})
                            r=c.getresponse();return r.status,r.getheader('Location'),r.read()
                        finally:c.close()
                    prefix='/.well-known/acme-challenge/'
                    assert response('b.test','/shop?q=1')==(308,f'https://b.test:{HTTPS}/shop?q=1',b'')
                    assert response('b.test',prefix+token)==(200,None,(token+'.'+'x'*43).encode())
                    assert response('b.test',prefix+'z'*32)==(404,None,b'')
                    assert response('b.test',prefix+token,headers={'Content-Length':'1'})[0]==400
                    assert response('b.test','/',method='POST')[0]==400
                    (challenge/token).unlink()
                    assert response('b.test',prefix+token)==(404,None,b'')
                    # Offline issuance plan derives only configured domains and
                    # never executes Certbot. Use public standard ports in a
                    # separate protected config; no sockets are opened by plan.
                    plan=base/'issue-plan.toml'
                    plan_text=text.replace(f'0.0.0.0:{HTTP}','0.0.0.0:80').replace(f'0.0.0.0:{HTTPS}','0.0.0.0:443')
                    plan.write_text(plan_text);plan.chmod(0o600)
                    def issue(host='b.test',email='admin@example.com',mode='--plan',config=plan):
                        return subprocess.run([str(MASTER),'tls-issue',str(config),host,email,mode],capture_output=True,text=True,timeout=5)
                    marker_before=(base/'b.test.marker').read_bytes()
                    good=issue();assert good.returncode==0,(good.stdout,good.stderr)
                    audit=[json.loads(l.split('TENSEKAI_AUDIT ',1)[1]) for l in good.stderr.splitlines() if l.startswith('TENSEKAI_AUDIT ')]
                    assert any(e['kind']=='management' and e['event']=='tls-issue' and e['success'] is True for e in audit),good.stderr
                    assert 'domains=b.test' in good.stdout and 'lineage=tensekai-' in good.stdout and 'TENSEKAI_ACME_CLIENT native' in good.stdout
                    for denied in [issue('a.test'),issue('unknown.test'),issue(email='--force-renewal'),issue(mode='--unexpected'),issue(config=cfg)]:
                        assert denied.returncode!=0,(denied.stdout,denied.stderr)
                        audit=[json.loads(l.split('TENSEKAI_AUDIT ',1)[1]) for l in denied.stderr.splitlines() if l.startswith('TENSEKAI_AUDIT ')]
                        assert any(e['kind']=='management' and e['event']=='tls-issue' and e['success'] is False for e in audit),denied.stderr
                    assert (base/'b.test.marker').read_bytes()==marker_before
                    assert get('a.test',False)==a and get('b.test',True)==b
                for host,uid,tls in [('a.test',23301,False),('b.test',23302,True)]:
                    other='b.test' if host=='a.test' else 'a.test'
                    other_tls=not tls;other_before=get(other,other_tls);before=get(host,tls)
                    if GHOST and host=='b.test':
                        url,proof=issue_ghost('/issue')
                        dynamic,dproof=issue_ghost('/dynamic')
                        revoked,rproof=issue_ghost('/issue')
                        s,h,data=download_request(url,{**proof,'Range':'bytes=0-99999'})
                        assert s==206 and data==b'0123456789'*10000
                    revision=base/(host+'.next.toml');shutil.copyfile(base/(base/('.'+host+'.marker.last-good')).read_text().strip(),revision);os.chown(revision,0,uid);revision.chmod(0o640)
                    tmp=base/'publish.tmp';tmp.write_text(revision.name+'\n');tmp.chmod(0o600);tmp.replace(base/(host+'.marker'))
                    state=base/('.'+host+'.marker.last-good')
                    wait(lambda:state.read_text().strip()==revision.name and get(host,tls)['pid']!=before['pid'])
                    assert get(other,other_tls)==other_before
                    assert get(host,tls,'/upstream/echo')['upstream']==f'{host}:{proxy_backend.server_port}'
                    assert {get(host,tls,'/balanced/echo')['upstream'] for _ in range(2)}=={f'{host}:{proxy_backend.server_port}',f'{host}:{proxy_second.server_port}'}
                    if GHOST and host=='b.test':
                        status,headers,body=download_request(url,proof,'HEAD')
                        assert status==200 and int(headers['content-length'])==200000 and body==b'',(status,headers,len(body))
                        s,h,data=download_request(url,{**proof,'Range':'bytes=100000-'})
                        assert s==206 and data==b'0123456789'*10000
                        assert download_request(url,proof)[0]==404
                        s,h,data=download_request(dynamic,dproof)
                        assert s==200 and data==b'abc'*100000 and h['content-disposition']=='attachment; filename="generated.pdf"'
                        assert download_request(dynamic,dproof)[0]==404
                        import urllib.parse
                        s,h,data=download_request('/revoke?'+urllib.parse.urlencode({'url':revoked}),{'Authorization':'Bearer fixture'})
                        assert s==200 and json.loads(data)['revoked'] is True
                        assert download_request(revoked,rproof)[0]==404
                        restart_url,restart_proof=issue_ghost('/issue')
                        old=get(host,True)['pid'];os.kill(old,signal.SIGKILL)
                        wait(lambda:get(host,True)['pid']!=old)
                        assert download_request(restart_url,restart_proof)[::2]==(200,b'0123456789'*20000)
                        assert download_request(restart_url,restart_proof)[0]==404
                        assert get(other,other_tls)==other_before
                    if DUAL and host=='b.test':
                        assert get(host,False)['pid']==get(host,True)['pid']!=before['pid']
                        if DUAL_ACME:
                            c=http.client.HTTPConnection(ADDRESS,HTTP,timeout=3)
                            try:
                                c.request('GET',prefix+token,headers={'Host':host});r=c.getresponse()
                                assert r.status==200 and r.read()==(token+'.'+'x'*43).encode()
                            finally:c.close()
                assert p.poll() is None
            finally:
                if p.poll() is None:p.send_signal(signal.SIGTERM)
                try:p.wait(timeout=25)
                except subprocess.TimeoutExpired:p.kill();p.wait()
            assert p.returncode==0,logfile.read_text()
            audit=[]
            for line in logfile.read_text().splitlines():
                if line.startswith('TENSEKAI_AUDIT '):
                    try:audit.append(json.loads(line.split('TENSEKAI_AUDIT ',1)[1]))
                    except json.JSONDecodeError as err:raise AssertionError(('invalid master audit framing',repr(line))) from err
            assert {'a.test','b.test'}<={e['site'] for e in audit if e['event']=='deploy_activated'},audit
            if POLICY:
                ingress=[e for e in audit if e['kind']=='http_policy']
                assert {('https_redirect',308),('acme_challenge',200),('acme_challenge',404)}<={(e['event'],e['status']) for e in ingress},ingress
                assert all(e['site']=='b.test' and e['peer_ip'] and e['duration_us']>=0 for e in ingress)
                assert all('token' not in e and 'path' not in e and 'query' not in e for e in ingress)
        proxy_backend.shutdown();proxy_backend.server_close()
        proxy_second.shutdown();proxy_second.server_close()
    print('TENSEKAI_DUAL_PUBLIC_INGRESS_OK simultaneous protocol-specific listeners and isolated site deployments',flush=True)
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
