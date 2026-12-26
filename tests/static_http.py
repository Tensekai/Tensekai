#!/usr/bin/env python3
"""Bounded static conditional/range/cache semantics, no PHP initialization."""
import http.client,json,os,pathlib,signal,socket,subprocess,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
RUNTIME=ROOT/'target/release/tensekai-runtime'
PORT=18192
with tempfile.TemporaryDirectory(prefix='tensekai-static-http-') as td:
    base=pathlib.Path(td);app=base/'app';public=app/'public';public.mkdir(parents=True)
    asset=public/'asset.txt';body=b'0123456789';asset.write_bytes(body)
    old=int(time.time())-120;os.utime(asset,(old,old))
    (public/'index.html').write_text('hello')
    (public/'empty.txt').write_bytes(b'')
    (public/'font.otf').write_bytes(b'font')
    (public/'manifest.webmanifest').write_text('{}')
    (app/'secret.txt').write_text('secret')
    (public/'escape.txt').symlink_to(app/'secret.txt')
    (public/'code.php.txt').write_text('secret')
    (public/'huge.txt').write_bytes(b'');os.truncate(public/'huge.txt',16*1024*1024+1)
    cfg=base/'worker.toml'
    cfg.write_text(f'[server]\nlisten="127.0.0.1:{PORT}"\n[application]\nroot={json.dumps(str(app))}\n[static]\ncache_max_age=120\nmax_file_mib=16\n')
    def get(path='/asset.txt',method='GET',headers=None):
        c=http.client.HTTPConnection('127.0.0.1',PORT,timeout=3)
        try:
            c.request(method,path,headers=headers or {});r=c.getresponse()
            return r.status,dict((k.lower(),v) for k,v in r.getheaders()),r.read()
        finally:c.close()
    log=base/'log'
    with log.open('wb') as out:
        proc=subprocess.Popen([str(RUNTIME),'--config',str(cfg)],cwd=ROOT,stdout=out,stderr=subprocess.STDOUT)
        try:
            for _ in range(100):
                if proc.poll() is not None:raise RuntimeError(log.read_text())
                try:
                    if get()[0]==200:break
                except OSError:pass
                time.sleep(.05)
            else:raise RuntimeError('readiness timeout '+log.read_text())
            status,h,data=get();assert status==200 and data==body
            tag=h['etag'];last=h['last-modified'];assert tag.startswith('W/"') and h['cache-control']=='max-age=120'
            assert h['accept-ranges']=='bytes' and 'expires' in h and h['content-length']=='10'
            assert get('/',method='HEAD')[1]['cache-control']=='no-cache'
            assert get(method='HEAD',headers={'Range':'bytes=1-3'})[0:1]==(200,)
            assert get(method='HEAD')[1]['content-length']=='10'
            for headers in [{'If-None-Match':tag},{'If-None-Match':'"no", '+tag},{'If-None-Match':'*'},{'If-Modified-Since':last}]:
                r=get(headers=headers);assert r[0]==304 and r[2]==b'' and r[1]['etag']==tag,r
            assert get(headers={'If-None-Match':'"different"','If-Modified-Since':last})[0]==200
            for value,expected,cr in [('bytes=2-5',b'2345','bytes 2-5/10'),('bytes=-3',b'789','bytes 7-9/10'),('bytes=8-',b'89','bytes 8-9/10')]:
                s,h,d=get(headers={'Range':value});assert (s,d,h['content-range'])==(206,expected,cr)
            assert get(headers={'Range':'bytes=10-'})[0]==416
            assert get(headers={'Range':'bytes=10-'})[1]['content-range']=='bytes */10'
            assert get('/empty.txt',headers={'Range':'bytes=0-'})[0]==416
            for value in ['bytes=2-1','bytes=0-1,3-4','items=1-2']:
                assert get(headers={'Range':value})[0]==200
            assert get(headers={'Range':'bytes=0-1','If-Range':tag})[0]==200
            assert get(headers={'Range':'bytes=0-1','If-Range':last})[0]==206
            assert get(headers={'Range':'bytes=0-1','If-None-Match':tag})[0]==304
            assert get(method='POST')[0]==405
            assert get('/font.otf')[1]['content-type']=='font/otf'
            assert get('/manifest.webmanifest')[1]['content-type']=='application/manifest+json'
            for path in ['/escape.txt','/code.php.txt','/../secret.txt','/huge.txt','/.env']:
                assert get(path)[0]==404,path
            asset.write_bytes(b'abcdefghij');os.utime(asset,(old,old))
            s,h,d=get(headers={'If-None-Match':tag});assert s==200 and h['etag']!=tag and d==b'abcdefghij'
        except Exception:
            print(log.read_text(),flush=True);raise
        finally:
            if proc.poll() is None:proc.send_signal(signal.SIGTERM)
            try:proc.wait(timeout=15)
            except subprocess.TimeoutExpired:proc.kill();proc.wait()
        assert proc.returncode==0,log.read_text()
    cfg.write_text(cfg.read_text().replace('cache_max_age=120','cache_max_age=31536001'))
    invalid=subprocess.run([str(RUNTIME),'--check-config',str(cfg)],capture_output=True,timeout=10)
    assert invalid.returncode!=0
print('TENSEKAI_STATIC_HTTP_OK weak validators, cache headers, conditional and range semantics, confinement and MIME',flush=True)
