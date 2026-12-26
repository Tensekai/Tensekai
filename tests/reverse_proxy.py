#!/usr/bin/env python3
"""Administrator-pinned upstream; preserve URL and body, sanitize forwarding."""
import http.client,http.server,json,pathlib,signal,socket,ssl,subprocess,tempfile,threading,time
ROOT=pathlib.Path(__file__).resolve().parents[1];BIN=ROOT/'target/release/tensekai-runtime';PORT=18203
post_received=threading.Event()
class Backend(http.server.BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    def do_GET(self):
        body=json.dumps({'path':self.path,'host':self.headers.get('Host'),'ip':self.headers.get('X-Forwarded-For'),'scheme':self.headers.get('X-Forwarded-Proto'),'auth':self.headers.get('Authorization'),'private':self.headers.get('X-Private')}).encode()
        self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(body)));self.send_header('Connection','close, X-Origin-Private');self.send_header('X-Origin-Private','secret');self.end_headers();self.wfile.write(body)
    def do_POST(self):
        post_received.set()
        data=self.rfile.read(int(self.headers['Content-Length']))
        self.send_response(201);self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
    def log_message(self,*args):pass
with tempfile.TemporaryDirectory(prefix='tensekai-proxy-') as td:
    base=pathlib.Path(td);app=base/'app';pub=app/'public';pub.mkdir(parents=True);(pub/'index.html').write_text('static')
    upstream=http.server.ThreadingHTTPServer(('127.0.0.1',0),Backend)
    tlsup=http.server.ThreadingHTTPServer(('0.0.0.0',0),Backend)
    with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as probe:
        probe.connect(('192.0.2.1',80));remote=probe.getsockname()[0]
    assert not remote.startswith('127.')
    ca=base/'ca.pem';cakey=base/'ca.key';cert=base/'leaf.pem';key=base/'leaf.key';csr=base/'leaf.csr';ext=base/'leaf.ext'
    ext.write_text('subjectAltName=DNS:backend.test\nbasicConstraints=CA:FALSE\nextendedKeyUsage=serverAuth\n')
    def openssl(*args):subprocess.run(['openssl',*map(str,args)],check=True,capture_output=True)
    openssl('req','-x509','-newkey','rsa:2048','-nodes','-days','1','-subj','/CN=Proxy test CA','-keyout',cakey,'-out',ca)
    openssl('req','-newkey','rsa:2048','-nodes','-subj','/CN=backend.test','-keyout',key,'-out',csr)
    openssl('x509','-req','-in',csr,'-CA',ca,'-CAkey',cakey,'-CAcreateserial','-days','1','-extfile',ext,'-out',cert)
    context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);context.load_cert_chain(cert,key);tlsup.socket=context.wrap_socket(tlsup.socket,server_side=True)
    for server in (upstream,tlsup):threading.Thread(target=server.serve_forever,daemon=True).start()
    cfg=base/'site.toml';orig=f'[server]\nlisten="127.0.0.1:{PORT}"\n[application]\nroot={json.dumps(str(app))}\n[php]\nentrypoints=[]\n'
    proxy=f'[proxy]\nmax_inflight=4\nmax_request_mib=1\n[[proxy.routes]]\nprefix="/api/"\naddress="127.0.0.1:{upstream.server_port}"\nhost="backend.test"\n[[proxy.routes]]\nprefix="/secure/"\naddress="127.0.0.1:{tlsup.server_port}"\nhost="backend.test"\ntls=true\nca_file={json.dumps(str(ca))}\n[[proxy.routes]]\nprefix="/badcert/"\naddress="127.0.0.1:{tlsup.server_port}"\nhost="wrong.test"\ntls=true\nca_file={json.dumps(str(ca))}\n'
    remote_addr=f'{remote}:{tlsup.server_port}'
    proxy=proxy.replace('[proxy]\n',f'[proxy]\nallowed_remote=[{json.dumps(remote_addr)}]\n')+f'[[proxy.routes]]\nprefix="/remote/"\naddress={json.dumps(remote_addr)}\nhost="backend.test"\ntls=true\nca_file={json.dumps(str(ca))}\n'
    cfg.write_text(orig+proxy)
    valid=subprocess.run([str(BIN),'--check-config',str(cfg)],capture_output=True,timeout=10)
    assert valid.returncode==0,(valid.stdout,valid.stderr)
    def get(path,headers=None,method='GET',body=None):
        c=http.client.HTTPConnection('127.0.0.1',PORT,timeout=5)
        try:
            c.request(method,path,body=body,headers=headers or {});res=c.getresponse();return res.status,{k.lower():v for k,v in res.getheaders()},res.read()
        finally:c.close()
    log=base/'server.log'
    with log.open('wb') as out:
        p=subprocess.Popen([str(BIN),'--config',str(cfg)],cwd=ROOT,stdout=out,stderr=subprocess.STDOUT)
        try:
            for _ in range(200):
                if p.poll() is not None:raise RuntimeError(log.read_text())
                try:
                    if get('/')[0]==200:break
                except OSError:pass
                time.sleep(.05)
            else:raise RuntimeError('readiness')
            assert get('/')[2]==b'static'
            s,h,b=get('/api/item%20one?q=a%2Fb',{'X-Forwarded-For':'fake','X-Forwarded-Proto':'https','Authorization':'Bearer secret','Connection':'X-Private','X-Private':'secret'})
            d=json.loads(b);assert s==200 and d=={'path':'/api/item%20one?q=a%2Fb','host':f'backend.test:{upstream.server_port}','ip':'127.0.0.1','scheme':'http','auth':None,'private':None},d
            assert 'x-origin-private' not in h
            assert get('/secure/a')[0]==200 and get('/badcert/a')[0]==502
            assert get('/remote/a')[0]==200
            assert get('/api/a',method='POST',body=b'hello')[::2]==(201,b'hello')
            # Known oversize is rejected from headers before reading the body.
            # Sending the entire payload races the server's intentional close
            # and can produce BrokenPipeError before http.client reads 413.
            post_received.clear()
            c=http.client.HTTPConnection('127.0.0.1',PORT,timeout=5)
            try:
                c.putrequest('POST','/api/a')
                c.putheader('Content-Length',str(1024*1024+1))
                c.endheaders()
                res=c.getresponse()
                assert res.status==413,(res.status,res.read())
                assert res.read()==b'Proxy request body limit'
            finally:c.close()
            assert not post_received.is_set(),'oversize request reached upstream'
            assert get('/api/a',method='POST',body=b'recovery')[::2]==(201,b'recovery')
            assert get('/api/a',{'Connection':'Host'})[0]==400
            assert get('/api/a',{'Upgrade':'websocket'})[0]==400
            assert get('/api/%2e%2e/private')[0]==404
        except Exception:print(log.read_text(),flush=True);raise
        finally:
            if p.poll() is None:p.send_signal(signal.SIGTERM)
            p.wait(timeout=15)
        assert p.returncode==0,log.read_text()
    bad_configs=[
        proxy.replace('127.0.0.1:'+str(upstream.server_port),'169.254.169.254:8080'),
        proxy.replace(f'allowed_remote=[{json.dumps(remote_addr)}]','allowed_remote=[]'),
        proxy.replace(f'allowed_remote=[{json.dumps(remote_addr)}]','allowed_remote=["169.254.169.254:443"]'),
        proxy.replace(f'address={json.dumps(remote_addr)}\nhost="backend.test"\ntls=true\nca_file={json.dumps(str(ca))}',f'address={json.dumps(remote_addr)}\nhost="backend.test"'),
    ]
    for bad in bad_configs:
        assert bad!=proxy
        cfg.write_text(orig+bad)
        denied=subprocess.run([str(BIN),'--check-config',str(cfg)],capture_output=True,timeout=10)
        assert denied.returncode!=0,(denied.stdout,denied.stderr)
    for server in (upstream,tlsup):server.shutdown();server.server_close()
print('TENSEKAI_REVERSE_PROXY_OK',flush=True)
