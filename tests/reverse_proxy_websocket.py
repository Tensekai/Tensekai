#!/usr/bin/env python3
"""Real HTTP/1.1 upgrade, bidirectional frames, admission and idle expiry."""
import base64,hashlib,http.client,http.server,json,pathlib,signal,socket,ssl,subprocess,tempfile,threading,time
ROOT=pathlib.Path(__file__).resolve().parents[1];BIN=ROOT/'target/release/tensekai-runtime';PORT=18205
GUID='258EAFA5-E914-47DA-95CA-C5AB0DC85B11'
KEY='dGhlIHNhbXBsZSBub25jZQ=='
ACCEPT=base64.b64encode(hashlib.sha1((KEY+GUID).encode()).digest()).decode()
def read_exact(reader,n):
    data=reader.read(n)
    if data is None or len(data)!=n:raise EOFError('short websocket frame')
    return data
def read_frame(reader,masked):
    first,second=read_exact(reader,2)
    assert first&128 and bool(second&128)==masked,(first,second)
    n=second&127;assert n<126
    mask=read_exact(reader,4) if masked else b''
    body=read_exact(reader,n)
    if masked:body=bytes(b^mask[i%4] for i,b in enumerate(body))
    return first&15,body
def frame(op,body,masked=False):
    assert len(body)<126
    if masked:
        mask=b'\x11\x22\x33\x44'
        return bytes([128|op,128|len(body)])+mask+bytes(b^mask[i%4] for i,b in enumerate(body))
    return bytes([128|op,len(body)])+body
class Backend(http.server.BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    def do_GET(self):
        if not self.path.startswith(('/ws/','/wss/')):
            self.send_response(200);self.send_header('Content-Length','2');self.end_headers();self.wfile.write(b'ok');return
        self.close_connection=True
        assert self.headers.get('Upgrade','').lower()=='websocket'
        assert self.headers.get('Sec-WebSocket-Extensions') is None
        key=self.headers['Sec-WebSocket-Key']
        accept=base64.b64encode(hashlib.sha1((key+GUID).encode()).digest()).decode()
        self.send_response_only(101);self.send_header('Connection','Upgrade');self.send_header('Upgrade','websocket')
        self.send_header('Sec-WebSocket-Accept','wrong' if self.path.endswith('/bad-accept') else accept)
        self.send_header('Sec-WebSocket-Protocol','unoffered' if self.path.endswith('/bad-protocol') else 'chat')
        if self.path.endswith('/bad-extension'):self.send_header('Sec-WebSocket-Extensions','permessage-deflate')
        self.end_headers()
        if '/bad-' in self.path:return
        self.connection.settimeout(6)
        try:
            self.wfile.write(frame(1,b'welcome'));self.wfile.flush()
            while True:
                op,body=read_frame(self.rfile,True)
                self.wfile.write(frame(10 if op==9 else op,body));self.wfile.flush()
                if op==8:return
        except (EOFError,OSError):pass
    def log_message(self,*args):pass
with tempfile.TemporaryDirectory(prefix='tensekai-ws-') as td:
    base=pathlib.Path(td);app=base/'app';pub=app/'public';pub.mkdir(parents=True);(pub/'index.html').write_text('static')
    backend=http.server.ThreadingHTTPServer(('127.0.0.1',0),Backend)
    tlsbackend=http.server.ThreadingHTTPServer(('127.0.0.1',0),Backend)
    # A self-signed openssl req -x509 certificate can carry CA:TRUE
    # through the default v3_ca profile. Rustls correctly refuses a CA
    # certificate as a TLS server end entity. Issue a distinct leaf.
    ca=base/'ca.pem';cakey=base/'ca.key';cert=base/'cert.pem';key=base/'key.pem';csr=base/'leaf.csr';ext=base/'leaf.ext'
    ext.write_text('subjectAltName=DNS:backend.test\nbasicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\n')
    def openssl(*args):
        return subprocess.run(['openssl',*map(str,args)],check=True,capture_output=True)
    openssl('req','-x509','-newkey','rsa:2048','-nodes','-days','1','-subj','/CN=WebSocket test CA','-addext','basicConstraints=critical,CA:TRUE','-addext','keyUsage=critical,keyCertSign,cRLSign','-keyout',cakey,'-out',ca)
    openssl('req','-newkey','rsa:2048','-nodes','-subj','/CN=backend.test','-keyout',key,'-out',csr)
    openssl('x509','-req','-in',csr,'-CA',ca,'-CAkey',cakey,'-CAcreateserial','-days','1','-extfile',ext,'-out',cert)
    openssl('verify','-purpose','sslserver','-verify_hostname','backend.test','-CAfile',ca,cert)
    context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER);context.load_cert_chain(cert,key);tlsbackend.socket=context.wrap_socket(tlsbackend.socket,server_side=True)
    for server in (backend,tlsbackend):threading.Thread(target=server.serve_forever,daemon=True).start()
    cfg=base/'site.toml'
    original=f'[server]\nlisten="127.0.0.1:{PORT}"\nhttp2_max_streams=8\n[application]\nroot={json.dumps(str(app))}\n[php]\nentrypoints=[]\n[access.requests]\nmax_total=1\n[proxy]\nmax_inflight=2\npool_idle_per_route=2\n'
    for prefix,server in [('/ws/',backend),('/wss/',tlsbackend),('/wssbad/',tlsbackend),('/disabled/',backend)]:
        host='wrong.test' if prefix=='/wssbad/' else 'backend.test'
        original+=f'[[proxy.routes]]\nprefix="{prefix}"\naddress="127.0.0.1:{server.server_port}"\nhost="{host}"\n'
        if server is tlsbackend:original+=f'tls=true\nca_file={json.dumps(str(ca))}\n'
        if prefix!='/disabled/':original+='websocket_max_duration_ms=4000\nwebsocket_idle_timeout_ms=1500\nwebsocket_origins=["https://site.test"]\n'
    cfg.write_text(original)
    valid=subprocess.run([str(BIN),'--check-config',str(cfg)],capture_output=True,timeout=10)
    assert valid.returncode==0,(valid.stdout,valid.stderr)
    def request(path):
        c=http.client.HTTPConnection('127.0.0.1',PORT,timeout=5)
        try:
            c.request('GET',path);res=c.getresponse();return res.status,res.read()
        finally:c.close()
    def upgrade(path,origin='https://site.test',key=KEY):
        sock=socket.create_connection(('127.0.0.1',PORT),timeout=5)
        reader=sock.makefile('rb')
        try:
            head=f'GET {path} HTTP/1.1\r\nHost: localhost\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Protocol: chat, other\r\nSec-WebSocket-Extensions: permessage-deflate\r\n'
            if origin is not None:head+=f'Origin: {origin}\r\n'
            sock.sendall((head+'\r\n').encode())
            status=reader.readline().decode().split()
            assert len(status)>=2,status
            headers={}
            while True:
                line=reader.readline()
                if line==b'\r\n':break
                if not line:raise EOFError('handshake headers')
                name,value=line.decode().split(':',1);headers[name.lower()]=value.strip()
            return int(status[1]),headers,sock,reader
        except BaseException:reader.close();sock.close();raise
    def reject(path,status,**kwargs):
        s,h,sock,reader=upgrade(path,**kwargs)
        try:assert s==status,(s,h,path)
        finally:reader.close();sock.close()
    def wait_released():
        end=time.monotonic()+4
        while time.monotonic()<end:
            if request('/')[0]==200:return
            time.sleep(.05)
        raise AssertionError('tunnel admission did not release')
    log=base/'diagnostic'
    with log.open('wb') as out:
        p=subprocess.Popen([str(BIN),'--config',str(cfg)],cwd=ROOT,stdout=out,stderr=subprocess.STDOUT)
        try:
            for _ in range(200):
                if p.poll() is not None:raise RuntimeError(log.read_text())
                try:
                    if request('/')[0]==200:break
                except OSError:pass
                time.sleep(.05)
            else:raise AssertionError('readiness')
            reject('/disabled/a',400)
            reject('/ws/a',403,origin='https://evil.test')
            reject('/ws/a',400,key='invalid')
            reject('/ws/bad-accept',502)
            reject('/ws/bad-protocol',502)
            reject('/ws/bad-extension',502)
            reject('/wssbad/echo',502)
            for path in ('/ws/echo','/wss/echo'):
                status,h,sock,reader=upgrade(path)
                try:
                    if status!=101:
                        length=int(h.get('content-length','0'))
                        raise AssertionError((path,status,h,reader.read(length)))
                    print(f'WebSocket upgrade passed: {path}',flush=True)
                    assert h['sec-websocket-accept']==ACCEPT and h['sec-websocket-protocol']=='chat' and 'sec-websocket-extensions' not in h
                    assert read_frame(reader,False)==(1,b'welcome')
                    # Admission is held by tunnel rather than only 101 headers.
                    assert request('/')[0]==429
                    sock.sendall(frame(1,b'hello',True));assert read_frame(reader,False)==(1,b'hello')
                    sock.sendall(frame(9,b'ping',True));assert read_frame(reader,False)==(10,b'ping')
                    sock.sendall(frame(8,b'\x03\xe8',True));assert read_frame(reader,False)==(8,b'\x03\xe8')
                finally:reader.close();sock.close()
                wait_released()
            status,h,sock,reader=upgrade('/ws/idle',origin=None)
            try:
                assert status==101 and read_frame(reader,False)==(1,b'welcome')
                sock.settimeout(4)
                try:assert reader.read(1)==b'','idle tunnel remained open'
                except ConnectionResetError:pass
            finally:reader.close();sock.close()
            wait_released()
            # Even regular traffic cannot extend the configured absolute lifetime.
            status,h,sock,reader=upgrade('/ws/lifetime')
            try:
                assert status==101 and read_frame(reader,False)==(1,b'welcome')
                started=time.monotonic()
                while True:
                    time.sleep(.4)
                    try:
                        sock.sendall(frame(9,b'heartbeat',True))
                        assert read_frame(reader,False)==(10,b'heartbeat')
                    except (EOFError,ConnectionResetError,BrokenPipeError):break
                    assert time.monotonic()-started<5,'absolute lifetime was not enforced'
                assert 2.5<=time.monotonic()-started<6
            finally:reader.close();sock.close()
            wait_released()
        except Exception:print(log.read_text(),flush=True);raise
        finally:
            if p.poll() is None:p.send_signal(signal.SIGTERM)
            p.wait(timeout=15)
        assert p.returncode==0,log.read_text()
    cfg.write_text(original+'\n[access.bandwidth]\nbytes_per_second=1024\n')
    denied=subprocess.run([str(BIN),'--check-config',str(cfg)],capture_output=True,timeout=10)
    assert denied.returncode!=0
    for server in (backend,tlsbackend):server.shutdown();server.server_close()
print('TENSEKAI_REVERSE_PROXY_WEBSOCKET_OK',flush=True)
