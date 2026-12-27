#!/usr/bin/env python3
"""Static routing and independent internal path policy checks."""
import http.client,json,pathlib,signal,subprocess,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
RUNTIME=ROOT/'target/release/tensekai-runtime'
PORT=18194
with tempfile.TemporaryDirectory(prefix='tensekai-static-routes-') as td:
    base=pathlib.Path(td);app=base/'app';pub=app/'public';pub.mkdir(parents=True)
    for name in ('docs','blocked','app','empty','downloads','unlisted'):
        (pub/name).mkdir()
    (pub/'docs'/'home.htm').write_text('custom home')
    (pub/'docs'/'index.html').write_text('default')
    (pub/'blocked'/'home.htm').write_text('forbidden')
    (pub/'shell.html').write_text('SPA shell')
    downloads=pub/'downloads'
    for name in ('allowed.txt','space & name.txt','<script>.txt','denied.txt','.env','secret.php','archive.gz','unknown.bin'):
        (downloads/name).write_text(name)
    (downloads/'symlink.txt').symlink_to(pub/'shell.html')
    (downloads/'child').mkdir()
    (pub/'unlisted'/'file.txt').write_text('not listed')
    (downloads/'large').mkdir()
    for i in range(1025):
        (downloads/'large'/f'{i}.txt').touch()
    (pub/'asset.xyz').write_text('custom')
    (pub/'app'/'unknown').write_text('not a route')
    (app/'secret.txt').write_text('SECRET')
    (pub/'app'/'escape').symlink_to(app/'secret.txt')
    (pub/'link').symlink_to(pub/'docs',target_is_directory=True)
    (app/'Madosho.rules').write_text('Deny ^/blocked/home\\.htm$\nDeny ^/app/denied$\nDeny ^/downloads/denied\\.txt$\n')
    cfg=base/'worker.toml'
    original=f'[server]\nlisten="127.0.0.1:{PORT}"\n[application]\nroot={json.dumps(str(app))}\n[php]\nentrypoints=[]\n[static]\n'
    cfg.write_text(original+'index_files=["home.htm","index.html"]\ndirectory_redirect=true\ndirectory_listing_prefixes=["/downloads/"]\nspa_prefixes=["/app/"]\nspa_index="/shell.html"\n[static.mime_types]\nxyz="application/x-example"\n')
    def get(path,method='GET',headers=None):
        c=http.client.HTTPConnection('127.0.0.1',PORT,timeout=5)
        try:
            c.request(method,path,headers=headers or {});r=c.getresponse()
            return r.status,dict((k.lower(),v) for k,v in r.getheaders()),r.read()
        finally:c.close()
    log=base/'log'
    html={'Accept':'text/html,application/xhtml+xml'}
    with log.open('wb') as out:
        proc=subprocess.Popen([str(RUNTIME),'--config',str(cfg)],cwd=ROOT,stdout=out,stderr=subprocess.STDOUT)
        try:
            for _ in range(200):
                if proc.poll() is not None:raise RuntimeError(log.read_text())
                try:
                    if get('/asset.xyz')[0]==200:break
                except OSError:pass
                time.sleep(.05)
            else:raise RuntimeError('readiness timeout '+log.read_text())
            s,h,d=get('/asset.xyz');assert (s,h['content-type'],d)==(200,'application/x-example',b'custom')
            assert h['x-content-type-options']=='nosniff'
            assert get('/docs/')[2]==b'custom home'
            assert get('/docs/',method='HEAD')[1]['content-length']=='11'
            s,h,d=get('/docs?x=1');assert (s,h['location'],d)==(308,'/docs/?x=1',b'')
            assert get('/blocked/')[0]==404
            assert get('/link')[0]==404
            assert get('/empty/')[0]==404
            assert get('/unlisted/')[0]==404
            s,h,d=get('/downloads/');assert s==200 and h['cache-control']=='no-store'
            for allowed in (b'allowed.txt',b'space%20%26%20name.txt',b'&lt;script&gt;.txt',b'child/'):
                assert allowed in d,(allowed,d)
            for denied in (b'denied.txt',b'.env',b'secret.php',b'archive.gz',b'unknown.bin',b'symlink.txt',b'<script>'):
                assert denied not in d,(denied,d)
            s,h2,d2=get('/downloads/',method='HEAD');assert s==200 and not d2 and h2['content-length']==h['content-length']
            assert get('/downloads/',method='POST')[0]==405
            assert get('/downloads/',headers={'Accept-Encoding':'identity;q=0'})[0]==406
            assert get('/downloads/large/')[0]==404
            assert get('/downloads/space%20%26%20name.txt')[0]==200
            s,h,d=get('/app/account',headers=html);assert (s,d)==(200,b'SPA shell')
            assert 'accept' in h['vary'].lower() and h['cache-control']=='no-cache'
            assert get('/app/account',method='HEAD',headers=html)[0]==200
            for path,headers in [('/app/account',{}),('/app/account',{'Accept':'*/*'}),('/app/account',{'Accept':'text/html;q=0'}),('/app/no.js',html),('/app/unknown',html),('/app/escape',html),('/api/account',html),('/app/.env',html),('/app/../secret.txt',html)]:
                assert get(path,headers=headers)[0]==404,path
            assert get('/app/denied',headers=html)[0]==403
            assert get('/app/account',method='POST',headers=html)[0]==404
        except Exception:
            print(log.read_text(),flush=True);raise
        finally:
            if proc.poll() is None:proc.send_signal(signal.SIGTERM)
            try:proc.wait(timeout=15)
            except subprocess.TimeoutExpired:proc.kill();proc.wait()
        assert proc.returncode==0,log.read_text()
    for invalid in ['index_files=["../index.html"]','index_files=["index.php"]','spa_prefixes=["/api"]','directory_listing_prefixes=["/downloads"]','spa_index="/.env"','[static.mime_types]\nphp="text/plain"','[static.mime_types]\ngz="application/gzip"','[static.mime_types]\nxyz="text/plain; charset=utf-8"','[static.mime_types]\nhtml="text/plain"']:
        cfg.write_text(original+invalid+'\n')
        result=subprocess.run([str(RUNTIME),'--check-config',str(cfg)],capture_output=True,timeout=10)
        assert result.returncode!=0,invalid
print('TENSEKAI_STATIC_ROUTES_OK',flush=True)
