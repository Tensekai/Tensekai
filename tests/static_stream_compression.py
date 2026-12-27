#!/usr/bin/env python3
"""Native static streaming, negotiation, bounded compression and sidecar safety."""
import gzip,http.client,json,os,pathlib,signal,socket,subprocess,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
RUNTIME=ROOT/'target/release/tensekai-runtime'
PORT=18193
with tempfile.TemporaryDirectory(prefix='tensekai-static-stream-') as td:
    base=pathlib.Path(td);app=base/'app';pub=app/'public';pub.mkdir(parents=True)
    text=(b'Hello Tensekai static compression and HTTP ranges.\n'*2000)
    for name in ('asset.txt','side.txt','stale.txt','unsafe.txt','forbidden.txt'):
        (pub/name).write_bytes(text)
    (pub/'media.png').write_bytes(text)
    # Precompressed variants, with different gzip mtime from the dynamic encoder.
    side_gz=gzip.compress(text,mtime=123)
    (pub/'side.txt.gz').write_bytes(side_gz)
    side_br=subprocess.check_output(['/usr/bin/brotli','-q','5','-c'],input=text)
    (pub/'side.txt.br').write_bytes(side_br)
    (pub/'stale.txt.gz').write_bytes(gzip.compress(b'old',mtime=123))
    old=time.time()-120;os.utime(pub/'stale.txt.gz',(old,old))
    (base/'secret.gz').write_bytes(gzip.compress(b'PRIVATE'))
    (pub/'unsafe.txt.gz').symlink_to(base/'secret.gz')
    (pub/'forbidden.txt.gz').write_bytes(gzip.compress(b'FORBIDDEN'))
    (app/'Madosho.rules').write_text('Deny ^/forbidden\\.txt$\n')
    large=pub/'large.txt';size=20*1024*1024+3
    pattern=bytes(range(256))*256
    with large.open('wb') as out:
        for _ in range(size//len(pattern)):out.write(pattern)
        out.write(pattern[:size%len(pattern)])
    (pub/'oversize.txt').touch();os.truncate(pub/'oversize.txt',65*1024*1024)
    cfg=base/'worker.toml'
    base_config=f'[server]\nlisten="127.0.0.1:{PORT}"\nphp_threads=1\nmax_inflight=1\n[application]\nroot={json.dumps(str(app))}\n[static]\nmax_file_mib=64\nstream_timeout_seconds=120\n'
    cfg.write_text(base_config+'gzip=true\nbrotli=true\n')
    def get(path='/asset.txt',method='GET',headers=None):
        c=http.client.HTTPConnection('127.0.0.1',PORT,timeout=10)
        try:
            c.request(method,path,headers=headers or {});r=c.getresponse()
            return r.status,dict((k.lower(),v) for k,v in r.getheaders()),r.read()
        finally:c.close()
    def decode_br(data):
        return subprocess.check_output(['/usr/bin/brotli','-d','-c'],input=data)
    def ready(proc,log):
        for _ in range(200):
            if proc.poll() is not None:raise RuntimeError(log.read_text())
            try:
                if get()[0]==200:return
            except OSError:pass
            time.sleep(.05)
        raise RuntimeError('readiness timeout '+log.read_text())
    def run(label,test):
        log=base/(label+'.log')
        with log.open('wb') as out:
            proc=subprocess.Popen([str(RUNTIME),'--config',str(cfg)],cwd=ROOT,stdout=out,stderr=subprocess.STDOUT)
            try:ready(proc,log);test()
            except Exception:print(log.read_text(),flush=True);raise
            finally:
                if proc.poll() is None:proc.send_signal(signal.SIGTERM)
                try:proc.wait(timeout=15)
                except subprocess.TimeoutExpired:proc.kill();proc.wait()
            assert proc.returncode==0,log.read_text()
    def enabled():
        s,h,data=get();assert s==200 and data==text and 'content-encoding' not in h and h['vary']=='Accept-Encoding'
        identity_tag=h['etag']
        for name,decode in [('gzip',gzip.decompress),('br',decode_br)]:
            s,h,d=get(headers={'Accept-Encoding':name});assert s==200 and h['content-encoding']==name and decode(d)==text,(s,h)
            assert h['etag']!=identity_tag and h['accept-ranges']=='none' and int(h['content-length'])==len(d)
            tag=h['etag'];head=get(method='HEAD',headers={'Accept-Encoding':name})
            assert head[0]==200 and head[1]['etag']==tag and head[1]['content-length']==str(len(d)) and not head[2],head
            r=get(headers={'Accept-Encoding':name,'If-None-Match':tag})
            assert r[0]==304 and r[1]['vary']=='Accept-Encoding' and not r[2],r
            assert get(headers={'Accept-Encoding':name,'If-None-Match':identity_tag})[0]==200
        assert get(headers={'Accept-Encoding':'gzip, br'})[1]['content-encoding']=='br'
        assert get(headers={'Accept-Encoding':'gzip;q=1, br;q=0.5'})[1]['content-encoding']=='gzip'
        assert 'content-encoding' not in get(headers={'Accept-Encoding':'gzip;q=0.5'})[1]
        assert get(headers={'Accept-Encoding':'gzip;q=0.5, identity;q=0'})[1]['content-encoding']=='gzip'
        assert get(headers={'Accept-Encoding':'*;q=0'})[0]==406
        assert get(headers={'Accept-Encoding':'unknown, identity;q=0'})[0]==406
        assert 'content-encoding' not in get('/media.png',headers={'Accept-Encoding':'gzip, br'})[1]
        assert get('/media.png',headers={'Accept-Encoding':'gzip, identity;q=0'})[0]==406
        for name,variant in [('gzip',side_gz),('br',side_br)]:
            s,h,d=get('/side.txt',headers={'Accept-Encoding':name})
            assert s==200 and h['content-encoding']==name and d==variant,(s,h)
        for path in ('/stale.txt','/unsafe.txt'):
            s,h,d=get(path,headers={'Accept-Encoding':'gzip'})
            assert s==200 and gzip.decompress(d)==text
        for path in ('/side.txt.gz','/side.txt.br','/forbidden.txt','/forbidden.txt.gz'):
            assert get(path,headers={'Accept-Encoding':'gzip'})[0] in (403,404),path
        s,h,d=get(headers={'Range':'bytes=10-100','Accept-Encoding':'gzip, br'})
        assert s==206 and d==text[10:101] and 'content-encoding' not in h
        s,h,d=get(headers={'Range':'bytes=10-100','Accept-Encoding':'gzip, identity;q=0'})
        assert s==200 and gzip.decompress(d)==text
        s,h,d=get('/large.txt',method='HEAD');assert s==200 and int(h['content-length'])==size and not d
        s,h,d=get('/large.txt',headers={'Range':'bytes=65530-196620'})
        assert s==206 and d==large.read_bytes()[65530:196621],(s,h,len(d))
        s,h,d=get('/large.txt',headers={'Accept-Encoding':'gzip, br'})
        assert s==200 and 'content-encoding' not in h and d==large.read_bytes()
        assert get('/oversize.txt')[0]==404
        # Hold a slow reader with a tiny receive window, check admission is
        # retained, then disconnect and verify that a new request succeeds.
        slow=socket.socket();slow.setsockopt(socket.SOL_SOCKET,socket.SO_RCVBUF,4096);slow.settimeout(5)
        slow.connect(('127.0.0.1',PORT))
        try:
            slow.sendall(b'GET /large.txt HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n')
            assert b'200 OK' in slow.recv(4096)
            assert get()[0]==503,'stream lost request admission'
        finally:slow.close()
        for _ in range(200):
            if get()[0]==200:break
            time.sleep(.025)
        else:raise AssertionError('admission did not recover after disconnect')
    run('enabled',enabled)
    cfg.write_text(base_config+'gzip=false\nbrotli=false\n')
    def disabled():
        s,h,d=get(headers={'Accept-Encoding':'gzip, br'})
        assert s==200 and d==text and 'content-encoding' not in h
        assert get(headers={'Accept-Encoding':'gzip, identity;q=0'})[0]==406
    run('disabled',disabled)
    for key,value in [('max_file_mib','0'),('stream_timeout_seconds','29')]:
        import re
        cfg.write_text(re.sub(rf'{key}=\d+',f'{key}={value}',base_config))
        r=subprocess.run([str(RUNTIME),'--check-config',str(cfg)],capture_output=True,timeout=10)
        assert r.returncode!=0,key
print('TENSEKAI_STATIC_STREAM_COMPRESSION_OK streaming, range, encoding negotiation, sidecar confinement, admission',flush=True)
