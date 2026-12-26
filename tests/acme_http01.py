#!/usr/bin/env python3
"""Real root-owned Certbot-like webroots and an unprivileged challenge listener."""
import http.client,json,os,pathlib,shutil,signal,socket,subprocess,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
MASTER=ROOT/'target/master/release/tensekai-kami'
PORT=18179
assert os.geteuid()==0
TOKEN='abcDEF0123456789_abcdefghijklmnop'
THUMB='x'*43
PREFIX='/.well-known/acme-challenge/'
with tempfile.TemporaryDirectory(prefix='tensekai-acme-',dir='/var/lib') as td:
    base=pathlib.Path(td);base.chmod(0o755)
    binary=base/'master';shutil.copyfile(MASTER,binary);binary.chmod(0o755)
    roots={}
    for h in ('a.test','b.test'):
        r=base/h;d=r/'.well-known/acme-challenge';d.mkdir(parents=True,mode=0o755)
        roots[h]=d
    (roots['a.test']/TOKEN).write_text(TOKEN+'.'+THUMB)
    (roots['b.test']/TOKEN).write_text(TOKEN+'.'+'y'*43)
    cfg=base/'acme.toml';cfg.write_text(f'listen="127.0.0.1:{PORT}"\n[hosts]\n'+''.join(f'"{h}"={json.dumps(str(d.parent.parent))}\n' for h,d in roots.items()));cfg.chmod(0o644)
    args=[str(binary),'tls-challenge-serve',str(cfg)]
    assert subprocess.run(args,capture_output=True,timeout=5).returncode!=0
    def spawn():
        return subprocess.Popen(args,user=65534,group=65534,extra_groups=[],cwd='/',stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True)
    def get(host,path=PREFIX+TOKEN,method='GET',headers=None):
        c=http.client.HTTPConnection('127.0.0.1',PORT,timeout=4)
        try:
            c.request(method,path,headers={'Host':host,**(headers or {})});r=c.getresponse()
            return r.status,r.read()
        finally:c.close()
    p=spawn()
    try:
        for _ in range(100):
            if p.poll() is not None:raise AssertionError(p.stdout.read())
            try:
                if get('a.test')[0]==200:break
            except OSError:time.sleep(.05)
        else:raise AssertionError('ACME startup timeout')
        assert get('a.test')==(200,(TOKEN+'.'+THUMB).encode())
        assert get('b.test')==(200,(TOKEN+'.'+'y'*43).encode())
        assert get('unknown.test')[0]==404
        assert get('a.test','/')[0]==400
        assert get('a.test',PREFIX+'../secret')[0]==400
        assert get('a.test',PREFIX+TOKEN+'?q=1')[0]==400
        assert get('a.test',method='POST')[0]==400
        assert get('a.test',headers={'Content-Length':'1'})[0]==400
        # Dynamic challenge publication and cleanup need no listener restart.
        d=roots['a.test'];file=d/TOKEN;file.unlink()
        assert get('a.test')[0]==404 and get('b.test')[0]==200
        file.symlink_to(roots['b.test']/TOKEN)
        assert get('a.test')[0]==404
        file.unlink();file.write_text(TOKEN+'.'+THUMB);file.chmod(0o666)
        assert get('a.test')[0]==404
        file.chmod(0o644);file.write_text('wrong.'+THUMB)
        assert get('a.test')[0]==404
        file.write_text(TOKEN+'.'+THUMB)
        assert get('a.test')[0]==200
        file.unlink();os.mkfifo(file,0o644)
        assert get('a.test')[0]==404
        file.unlink()
        # Host header ambiguity is rejected, no proxy or application fallback.
        with socket.create_connection(('127.0.0.1',PORT),timeout=4) as s:
            s.sendall(f'GET {PREFIX}{TOKEN} HTTP/1.1\r\nHost: a.test\r\nHost: b.test\r\n\r\n'.encode())
            assert b'400 Bad Request' in s.recv(4096)
        assert p.poll() is None
    finally:
        if p.poll() is None:p.send_signal(signal.SIGTERM)
        try:p.wait(timeout=10)
        except subprocess.TimeoutExpired:p.kill();p.wait()
    assert p.returncode==0,p.stdout.read()
    # Configuration must reject public bind and tenant-writable webroots.
    cfg.write_text(cfg.read_text().replace('127.0.0.1','0.0.0.0'))
    p=spawn();assert p.wait(timeout=5)!=0,p.stdout.read()
    cfg.write_text(cfg.read_text().replace('0.0.0.0','127.0.0.1'))
    roots['a.test'].chmod(0o777)
    p=spawn();assert p.wait(timeout=5)!=0,p.stdout.read()
    roots['a.test'].chmod(0o755)
    # Public listener is explicitly enabled; use a high port in disposable CI.
    cfg.write_text(cfg.read_text().replace('127.0.0.1','0.0.0.0').replace('[hosts]','public_http=true\nredirect_https=true\n[hosts]'))
    (roots['a.test']/TOKEN).write_text(TOKEN+'.'+THUMB)
    p=spawn()
    try:
        for _ in range(100):
            if p.poll() is not None:raise AssertionError(p.stdout.read())
            try:
                if get('a.test')[0]==200:break
            except OSError:pass
            time.sleep(.05)
        else:raise AssertionError('public HTTP startup timeout')
        # Use a non-loopback source/destination when available.
        with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as probe:
            probe.connect(('192.0.2.1',80));ip=probe.getsockname()[0]
        assert not ip.startswith('127.'),ip
        def response(host,path,method='GET'):
            c=http.client.HTTPConnection(ip,PORT,timeout=4)
            try:
                c.request(method,path,headers={'Host':host});r=c.getresponse()
                return r.status,r.getheader('Location'),r.read()
            finally:c.close()
        assert response('A.test:9999','/shop?q=1')==(308,'https://a.test/shop?q=1',b'')
        assert response('b.test','/','HEAD')==(308,'https://b.test/',b'')
        assert response('a.test',PREFIX+TOKEN)==(200,None,(TOKEN+'.'+THUMB).encode())
        assert response('a.test',PREFIX+'z'*32)==(404,None,b'')
        assert response('unknown.test','/')[0:2]==(404,None)
        for path in ('//evil.test','https://evil.test/','/a#b','/\\evil.test'):
            # http.client may normalize //; exercise raw request bytes.
            with socket.create_connection((ip,PORT),timeout=4) as s:
                s.sendall(f'GET {path} HTTP/1.1\r\nHost: a.test\r\n\r\n'.encode())
                assert b'400 Bad Request' in s.recv(4096),path
        assert response('evil.test@a.test','/')[0:2]==(400,None)
        assert response('a.test','/',method='POST')[0:2]==(400,None)
    finally:
        if p.poll() is None:p.send_signal(signal.SIGTERM)
        try:p.wait(timeout=10)
        except subprocess.TimeoutExpired:p.kill();p.wait()
    assert p.returncode==0,p.stdout.read()
print('TENSEKAI_ACME_HTTP01_OK protected per-host tokens, dynamic publication, bounded non-root listener and rejection',flush=True)
