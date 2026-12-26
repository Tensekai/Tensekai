#!/usr/bin/env python3
"""Streaming upload before completion, per-route connection reuse and live SSE."""
import http.client,http.server,json,pathlib,signal,socket,subprocess,tempfile,threading,time
ROOT=pathlib.Path(__file__).resolve().parents[1];BIN=ROOT/'target/release/tensekai-runtime';PORT=18204
first_chunk=threading.Event()
class Backend(http.server.BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    def do_GET(self):
        if self.path.startswith('/events/'):
            self.send_response(200);self.send_header('Content-Type','text/event-stream; charset=utf-8')
            self.send_header('Transfer-Encoding','chunked');self.end_headers()
            def chunk(data):
                self.wfile.write(('%x\r\n'%len(data)).encode()+data+b'\r\n');self.wfile.flush()
            try:
                chunk(b'data: first\n\n')
                time.sleep(1.5 if self.path.endswith('/idle') else .2)
                chunk(b'data: second\n\n');self.wfile.write(b'0\r\n\r\n');self.wfile.flush()
            except (OSError,ValueError):pass
            return
        data=str(self.client_address[1]).encode()
        self.send_response(200);self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
    def do_POST(self):
        data=bytearray()
        try:
            if self.headers.get('Transfer-Encoding','').lower()=='chunked':
                while True:
                    line=self.rfile.readline(128)
                    if not line:return
                    size=int(line.strip(),16)
                    if not size:
                        self.rfile.readline(128);break
                    part=self.rfile.read(size)
                    if len(part)!=size:return
                    data+=part
                    if self.rfile.read(2)!=b'\r\n':return
                    if len(data)>=5:first_chunk.set()
            else:
                length=int(self.headers.get('Content-Length','0'))
                first=self.rfile.read(min(5,length));data+=first;first_chunk.set()
                data+=self.rfile.read(length-len(first))
            self.send_response(201);self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
        except (OSError,ValueError):pass
    def log_message(self,*args):pass
with tempfile.TemporaryDirectory(prefix='tensekai-proxy-stream-') as td:
    base=pathlib.Path(td);app=base/'app';(app/'public').mkdir(parents=True)
    backend=http.server.ThreadingHTTPServer(('127.0.0.1',0),Backend)
    threading.Thread(target=backend.serve_forever,daemon=True).start()
    cfg=base/'site.toml'
    cfg.write_text(f'[server]\nlisten="127.0.0.1:{PORT}"\n[application]\nroot={json.dumps(str(app))}\n[php]\nentrypoints=[]\n[proxy]\nmax_inflight=4\nmax_request_mib=1\nconnect_timeout_ms=300\ntimeout_ms=5000\npool_idle_per_route=2\npool_idle_timeout_ms=1000\n')
    with cfg.open('a') as out:
        for prefix in ('/pool/','/other/','/upload/','/events/'):
            out.write(f'[[proxy.routes]]\nprefix="{prefix}"\naddress="127.0.0.1:{backend.server_port}"\nhost="backend.test"\n')
            if prefix=='/upload/':out.write('stream_upload=true\n')
            if prefix=='/events/':out.write('sse_max_duration_ms=4000\nsse_idle_timeout_ms=800\n')
    def get(path):
        c=http.client.HTTPConnection('127.0.0.1',PORT,timeout=5)
        try:
            c.request('GET',path);res=c.getresponse();return res.status,res.read()
        finally:c.close()
    log=base/'diagnostic'
    with log.open('wb') as out:
        p=subprocess.Popen([str(BIN),'--config',str(cfg)],cwd=ROOT,stdout=out,stderr=subprocess.STDOUT)
        try:
            for _ in range(200):
                if p.poll() is not None:raise RuntimeError(log.read_text())
                try:
                    status,port=get('/pool/ready')
                    if status==200:break
                except OSError:pass
                time.sleep(.05)
            else:raise AssertionError('proxy readiness')
            assert get('/pool/next')==(200,port),'upstream connection was not reused'
            assert get('/other/a')[1]!=port,'pool shared across routes'
            time.sleep(2.2)
            assert get('/pool/expired')[1]!=port,'expired connection reused'
            # Client intentionally withholds the second chunk until upstream
            # observes the first: buffered uploads cannot pass this handshake.
            first_chunk.clear()
            with socket.create_connection(('127.0.0.1',PORT),timeout=5) as sock:
                sock.sendall(b'POST /upload/chunked HTTP/1.1\r\nHost: localhost\r\nTransfer-Encoding: chunked\r\nConnection: close\r\n\r\n5\r\nhello\r\n')
                assert first_chunk.wait(3),'upstream did not observe partial upload'
                sock.sendall(b'6\r\n world\r\n0\r\n\r\n')
                res=http.client.HTTPResponse(sock);res.begin();assert res.status==201 and res.read()==b'hello world'
            first_chunk.clear()
            with socket.create_connection(('127.0.0.1',PORT),timeout=5) as sock:
                sock.sendall(b'POST /upload/fixed HTTP/1.1\r\nHost: localhost\r\nContent-Length: 11\r\nConnection: close\r\n\r\nhello')
                assert first_chunk.wait(3),'upstream did not observe partial fixed upload'
                sock.sendall(b' world')
                res=http.client.HTTPResponse(sock);res.begin();assert res.status==201 and res.read()==b'hello world'
            # Exercise the same early rejection with streaming enabled.
            first_chunk.clear()
            c=http.client.HTTPConnection('127.0.0.1',PORT,timeout=5)
            try:
                c.putrequest('POST','/upload/fixed')
                c.putheader('Content-Length',str(1024*1024+1))
                c.endheaders()
                res=c.getresponse();assert res.status==413;res.read()
            finally:c.close()
            assert not first_chunk.is_set(),'oversize upload reached upstream'
            c=http.client.HTTPConnection('127.0.0.1',PORT,timeout=5)
            try:
                c.request('GET','/events/normal');res=c.getresponse()
                assert res.status==200 and res.getheader('Cache-Control')=='no-store'
                assert res.read(13)==b'data: first\n\n'
                assert res.read()==b'data: second\n\n'
            finally:c.close()
            c=http.client.HTTPConnection('127.0.0.1',PORT,timeout=5)
            try:
                c.request('GET','/events/idle');res=c.getresponse()
                assert res.status==200 and res.read(13)==b'data: first\n\n'
                try:
                    res.read();raise AssertionError('idle SSE was not aborted')
                except (http.client.IncompleteRead,ConnectionResetError):pass
            finally:c.close()
            assert get('/pool/recovery')[0]==200
        except Exception:print(log.read_text(),flush=True);raise
        finally:
            if p.poll() is None:p.send_signal(signal.SIGTERM)
            p.wait(timeout=15)
        assert p.returncode==0,log.read_text()
    backend.shutdown();backend.server_close()
print('TENSEKAI_REVERSE_PROXY_STREAM_OK',flush=True)
