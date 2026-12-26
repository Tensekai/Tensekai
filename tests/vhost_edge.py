#!/usr/bin/env python3
"""Actual isolated Tensekai site instances behind one native host router."""
import pathlib,tempfile,subprocess,time,http.client,json,os,signal,concurrent.futures
ROOT=pathlib.Path(__file__).resolve().parents[1];BIN=ROOT/'target/release/tensekai-runtime'
with tempfile.TemporaryDirectory() as td:
    base=pathlib.Path(td);procs=[]
    def spawn(args,name):
        log=(base/(name+'.log')).open('wb')
        p=subprocess.Popen([str(BIN),*args],cwd=ROOT,stdout=log,stderr=subprocess.STDOUT)
        log.close();procs.append(p);return p
    def request(port,host,path='/',headers=None,body=None):
        c=http.client.HTTPConnection('127.0.0.1',port,timeout=5)
        try:
            c.request('POST' if body is not None else 'GET',path,headers={'Host':host,**(headers or {})},body=body)
            r=c.getresponse();return r.status,r.read()
        finally:c.close()
    def ready(port,host,expected):
        for _ in range(100):
            try:
                if request(port,host)[0]==expected:return
            except OSError:pass
            time.sleep(.1)
        raise AssertionError('not ready')
    try:
        for name,port in [('a',18121),('b',18122)]:
            root=base/name;(root/'public').mkdir(parents=True)
            (root/'public/index.php').write_text('<?php header("Content-Type: application/json");echo json_encode(["site"=>"'+name+'","host"=>$_SERVER["HTTP_HOST"],"auth"=>$_SERVER["HTTP_AUTHORIZATION"]??"", "xff"=>$_SERVER["HTTP_X_FORWARDED_FOR"]??"", "body"=>file_get_contents("php://input")]);')
            cfg=base/(name+'.toml')
            cfg.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=2\nhosts=["{name}.test","alias.test"]\n[application]\nroot="{name}"\n[php]\nini={json.dumps(str(ROOT/"php.ini"))}\n')
            spawn(['--config',str(cfg)],name);ready(port,name+'.test',200)
        edge=base/'edge.toml'
        def config(alias=18121):
            return f'listen="127.0.0.1:18120"\nmax_inflight=64\n[[sites]]\nhosts=["a.test"]\nupstream="127.0.0.1:18121"\n[[sites]]\nhosts=["b.test"]\nupstream="127.0.0.1:18122"\n[[sites]]\nhosts=["alias.test"]\nupstream="127.0.0.1:{alias}"\n'
        def replace(text):
            t=base/'next.toml';t.write_text(text);t.replace(edge)
        replace(config())
        assert subprocess.run([str(BIN),'check-sites','--config',str(edge)],capture_output=True).returncode==0
        p=spawn(['serve','--config',str(edge)],'edge');ready(18120,'a.test',200)
        assert request(18120,'unknown.test')[0]==421
        def probe(i):
            name='a' if i%2 else 'b'
            status,body=request(18120,name+'.test',headers={'Authorization':'Bearer token-'+str(i),'X-Forwarded-For':'198.51.100.99'},body='body-'+str(i))
            assert status==200,(status,body)
            assert json.loads(body)=={'site':name,'host':name+'.test','auth':'Bearer token-'+str(i),'xff':'127.0.0.1','body':'body-'+str(i)}
        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:list(pool.map(probe,range(120)))
        assert request(18120,'a.test',headers={'Connection':'authorization','Authorization':'Bearer forbidden'})[0]==400
        assert json.loads(request(18120,'alias.test')[1])['site']=='a'
        replace(config().replace('hosts=["b.test"]','hosts=["a.test"]'))
        p.send_signal(signal.SIGHUP);time.sleep(.25)
        assert json.loads(request(18120,'alias.test')[1])['site']=='a'
        assert subprocess.run([str(BIN),'check-sites','--config',str(edge)],capture_output=True).returncode!=0
        replace(config(18122));p.send_signal(signal.SIGHUP)
        for _ in range(50):
            if json.loads(request(18120,'alias.test')[1])['site']=='b':break
            time.sleep(.1)
        else:raise AssertionError('reload failed')
        procs[1].send_signal(signal.SIGTERM);assert procs[1].wait(timeout=20)==0
        assert request(18120,'b.test')[0]==502
        assert json.loads(request(18120,'a.test')[1])['site']=='a'
        print('TENSEKAI_VHOST_EDGE_OK separate workers auth body forwarding unknown host invalid valid reload upstream failure')
    finally:
        for p in reversed(procs):
            if p.poll() is None:p.send_signal(signal.SIGTERM)
            try:p.wait(timeout=35)
            except subprocess.TimeoutExpired:p.kill();p.wait()
        for path in base.glob('*.log'):
            print(path.name,path.read_text()[-2000:])
        assert all(p.returncode==0 for p in procs),[p.returncode for p in procs]


# Slow reader regression with a dedicated deterministic upstream. A large
# response cannot fit in the downstream socket buffers; do not drain it.
import socket, threading, http.server
PAYLOAD=b'x'*(12*1024*1024)
class LargeUpstream(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        data=PAYLOAD if self.path=='/large' else b'ok'
        self.send_response(200)
        self.send_header('Content-Length',str(len(data)))
        self.end_headers()
        try:self.wfile.write(data)
        except (BrokenPipeError,ConnectionResetError):pass
    def log_message(self,*args):pass

def test_slow_reader(inflight,budget):
    with tempfile.TemporaryDirectory() as td:
        cfg=pathlib.Path(td)/'edge.toml'
        cfg.write_text(f'listen="127.0.0.1:18123"\nmax_inflight={inflight}\nmax_buffered_mib={budget}\n[[sites]]\nhosts=["slow.test"]\nupstream="127.0.0.1:18124"\n')
        log=pathlib.Path(td)/'edge.log'
        with log.open('wb') as f:
            proc=subprocess.Popen([str(BIN),'serve','--config',str(cfg)],cwd=ROOT,stdout=f,stderr=subprocess.STDOUT)
        slow=None
        def status():
            c=http.client.HTTPConnection('127.0.0.1',18123,timeout=5)
            try:
                c.request('GET','/',headers={'Host':'slow.test'})
                r=c.getresponse();return r.status,r.read()
            finally:c.close()
        try:
            for _ in range(100):
                try:
                    if status()==(200,b'ok'):break
                except OSError:pass
                time.sleep(.1)
            else:raise AssertionError('slow-reader edge not ready')
            slow=socket.socket()
            slow.setsockopt(socket.SOL_SOCKET,socket.SO_RCVBUF,4096)
            slow.settimeout(10)
            slow.connect(('127.0.0.1',18123))
            slow.sendall(b'GET /large HTTP/1.1\r\nHost: slow.test\r\nConnection: close\r\n\r\n')
            header=b''
            while b'\r\n\r\n' not in header:
                data=slow.recv(1024)
                assert data,'premature response EOF'
                header+=data
                assert len(header)<65536
            # The upstream fixture defaults to HTTP/1.0; either version is valid here.
            assert header.split(b'\r\n',1)[0].split()[:2] in ([b'HTTP/1.0',b'200'],[b'HTTP/1.1',b'200']),header[:100]
            assert b'content-length: 12582912' in header.lower(),header[:200]
            # The handler has returned, but the response is still in flight.
            for _ in range(3):
                assert status()[0]==503,'admission escaped while payload is retained'
                time.sleep(.05)
            slow.close();slow=None
            for _ in range(100):
                if status()==(200,b'ok'):break
                time.sleep(.05)
            else:raise AssertionError('admission leaked after downstream disconnect')
            c=http.client.HTTPConnection('127.0.0.1',18123,timeout=10)
            try:
                c.request('GET','/large',headers={'Host':'slow.test'})
                r=c.getresponse()
                assert r.status==200 and r.read()==PAYLOAD
            finally:c.close()
            assert status()==(200,b'ok')
        finally:
            if slow is not None:slow.close()
            if proc.poll() is None:proc.send_signal(signal.SIGTERM)
            try:proc.wait(timeout=35)
            except subprocess.TimeoutExpired:proc.kill();proc.wait()
            print(log.read_text()[-2000:])
            assert proc.returncode==0,proc.returncode

with http.server.ThreadingHTTPServer(('127.0.0.1',18124),LargeUpstream) as upstream:
    thread=threading.Thread(target=upstream.serve_forever,daemon=True);thread.start()
    try:
        test_slow_reader(1,512)  # inflight limit
        test_slow_reader(64,24)  # aggregate payload reservation
    finally:upstream.shutdown();thread.join(timeout=5)
print('TENSEKAI_EDGE_BUFFER_BUDGET_OK slow reader admission, disconnect recovery, full response, aggregate budget')
