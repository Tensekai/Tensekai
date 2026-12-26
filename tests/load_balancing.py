#!/usr/bin/env python3
"""Real distribution, passive fail/recovery, independent routes and no replay."""
import collections,http.client,http.server,json,pathlib,signal,socket,subprocess,tempfile,threading,time
ROOT=pathlib.Path(__file__).resolve().parents[1];BIN=ROOT/'target/release/tensekai-runtime';PORT=18206
class Backend(http.server.BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    def do_GET(self):
        name=self.server.name
        if self.path.startswith('/health/') and self.server.unavailable:
            status=503;data=b'not ready'
        else:
            status=200;data=name.encode()
        self.send_response(status);self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
    def do_POST(self):
        data=self.rfile.read(int(self.headers.get('Content-Length','0')))
        with self.server.lock:self.server.posts.append(data)
        if self.server.name=='A' and self.path.startswith('/write/'):
            # Upstream committed the write, then dropped connection before headers.
            self.close_connection=True;return
        self.send_response(201);self.send_header('Content-Length','0');self.end_headers()
    def log_message(self,*args):pass
with tempfile.TemporaryDirectory(prefix='tensekai-lb-') as td:
    base=pathlib.Path(td);app=base/'app';(app/'public').mkdir(parents=True)
    servers=[]
    for name in ('A','B'):
        server=http.server.ThreadingHTTPServer(('127.0.0.1',0),Backend)
        server.name=name;server.unavailable=False;server.posts=[];server.lock=threading.Lock()
        threading.Thread(target=server.serve_forever,daemon=True).start();servers.append(server)
    a,b=servers
    # Hold a bound but unlistening port: refusal without a reuse race.
    dead=socket.socket();dead.bind(('127.0.0.1',0));dead_port=dead.getsockname()[1]
    cfg=base/'site.toml'
    original=f'[server]\nlisten="127.0.0.1:{PORT}"\n[application]\nroot={json.dumps(str(app))}\n[php]\nentrypoints=[]\n[proxy]\nmax_inflight=8\nconnect_timeout_ms=500\ntimeout_ms=3000\npool_idle_per_route=2\n'
    def group(prefix,ports,mode='round_robin',weights=(1,1),extra=''):
        text=f'[[proxy.routes]]\nprefix="{prefix}"\nbalance="{mode}"\nmax_fails=1\nfail_timeout_ms=1500\n'+extra
        for port,weight in zip(ports,weights):
            text+=f'[[proxy.routes.upstreams]]\naddress="127.0.0.1:{port}"\nhost="backend.test"\nweight={weight}\n'
        return text
    ports=(a.server_port,b.server_port)
    original+=group('/rr/',ports)+group('/weighted/',ports,'weighted_round_robin',(3,1))
    original+=group('/health/',ports,extra='failure_statuses=[503]\n')+group('/write/',ports)
    original+=group('/refused/',(dead_port,b.server_port))
    cfg.write_text(original)
    def check(text,valid):
        cfg.write_text(text)
        res=subprocess.run([str(BIN),'--check-config',str(cfg)],capture_output=True,timeout=10)
        assert (res.returncode==0)==valid,(res.stdout,res.stderr)
    check(original,True)
    check(original.replace('weight=3','weight=0'),False)
    check(original.replace('balance="weighted_round_robin"','balance="round_robin"'),False)
    check(original.replace(f'address="127.0.0.1:{b.server_port}"',f'address="127.0.0.1:{a.server_port}"',1),False)
    check(original.replace('prefix="/rr/"','prefix="/rr/"\naddress="127.0.0.1:9000"'),False)
    check(original.replace('failure_statuses=[503]','failure_statuses=[200]'),False)
    check(original.replace(f'address="127.0.0.1:{a.server_port}"','address="169.254.169.254:443"',1),False)
    check(original,True)
    def call(path,method='GET',body=None):
        c=http.client.HTTPConnection('127.0.0.1',PORT,timeout=5)
        try:
            c.request(method,path,body=body);r=c.getresponse();return r.status,r.read(),r.getheader('Retry-After')
        finally:c.close()
    log=base/'diagnostic'
    with log.open('wb') as out:
        p=subprocess.Popen([str(BIN),'--config',str(cfg)],cwd=ROOT,stdout=out,stderr=subprocess.STDOUT)
        try:
            for _ in range(200):
                if p.poll() is not None:raise RuntimeError(log.read_text())
                try:
                    if call('/')[0]==404:break
                except OSError:pass
                time.sleep(.05)
            else:raise AssertionError('readiness')
            assert [call('/rr/a')[1] for _ in range(6)]==[b'A',b'B']*3
            assert collections.Counter(call('/weighted/a')[1] for _ in range(40))=={b'A':30,b'B':10}
            a.unavailable=True
            assert call('/health/a')[:2]==(503,b'not ready')
            assert all(call('/health/a')[:2]==(200,b'B') for _ in range(4))
            assert call('/rr/a')[:2]==(200,b'A'),'health leaked into independent route'
            b.unavailable=True
            assert call('/health/a')[:2]==(503,b'not ready')
            assert call('/health/a')==(503,b'No healthy upstream','1')
            a.unavailable=False;b.unavailable=False
            time.sleep(1.65)
            assert {call('/health/a')[1] for _ in range(6)}=={b'A',b'B'}
            # Never replay an uncertain write on B, even after A has dropped.
            assert call('/write/a','POST',b'committed')[0]==502
            assert a.posts==[b'committed'] and b.posts==[],(a.posts,b.posts)
            assert call('/write/a','POST',b'next')[0]==201
            assert a.posts==[b'committed'] and b.posts==[b'next']
            # Failure before sending is also not retried on another member.
            assert call('/refused/a')[0]==502
            assert all(call('/refused/a')[:2]==(200,b'B') for _ in range(4))
        except Exception:print(log.read_text(),flush=True);raise
        finally:
            if p.poll() is None:p.send_signal(signal.SIGTERM)
            p.wait(timeout=15)
        assert p.returncode==0,log.read_text()
    dead.close()
    for server in servers:server.shutdown();server.server_close()
print('TENSEKAI_LOAD_BALANCING_OK',flush=True)
