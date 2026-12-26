#!/usr/bin/env python3
"""Real PHP-created ghost URLs over HTTPS; no browser or distributed-state claim."""
import http.client,json,pathlib,signal,socket,ssl,subprocess,tempfile,time,urllib.parse
ROOT=pathlib.Path(__file__).resolve().parents[1]
BIN=ROOT/'target/release/tensekai-runtime'
DATA=bytes(range(256))*512
AUTH={'Authorization':'Bearer authorized-fixture'}
with tempfile.TemporaryDirectory(prefix='server-ghost-') as td:
    base=pathlib.Path(td);app=base/'app';private=app/'private/downloads'
    (app/'public').mkdir(parents=True);private.mkdir(parents=True)
    (private/'report.pdf').write_bytes(DATA)
    (private/'changed.pdf').write_bytes(DATA)
    (private/'symlink.pdf').symlink_to(private/'report.pdf')
    (app/'public/index.php').write_text("""<?php
header('Content-Type: application/json');
if (($_SERVER['HTTP_AUTHORIZATION']??'') !== 'Bearer authorized-fixture') {
    http_response_code(403); echo '{}'; return;
}
if (parse_url($_SERVER['REQUEST_URI'], PHP_URL_PATH) === '/revoke') {
    echo json_encode(['revoked'=>server_revoke_download($_GET['url']??'')]); return;
}
$options = ['ttl'=>(int)($_GET['ttl']??300), 'max_downloads'=>(int)($_GET['count']??1),
    'resume'=>($_GET['resume']??'1')==='1', 'bind_session'=>($_GET['bind']??'1')==='1',
    'bind_ip'=>($_GET['ip']??'0')==='1'];
$url = isset($_GET['dynamic']) ? server_create_download_from_data(str_repeat("a".chr(0)."b",(int)$_GET['dynamic']), $_GET['filename']??'generated.pdf',$options)
    : server_create_download($_GET['target']??'files/report.pdf',$options);
echo json_encode(['url'=>$url,
    'enabled'=>$_SERVER['SERVER_GHOST_DOWNLOADS']??null]);
""")
    cert=base/'cert.pem';key=base/'key.pem'
    subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','2','-subj','/CN=localhost',
                    '-addext','subjectAltName=IP:127.0.0.1','-keyout',str(key),'-out',str(cert)],check=True,capture_output=True)
    ctx=ssl.create_default_context(cafile=str(cert))
    with socket.socket() as s:
        s.bind(('127.0.0.1',0));port=s.getsockname()[1]
    cfg=base/'site.toml'
    cfg.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=2\nmax_inflight=16\n[server.tls]\ncertificate={json.dumps(str(cert))}\nprivate_key={json.dumps(str(key))}\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ROOT/"php.ini"))}\n[response.headers]\nreferrer-policy="unsafe-url"\n[private_delivery]\nallow_php=true\nghost_links=true\ndynamic_spool_mapping="files"\n[private_delivery.mappings]\nfiles="private/downloads"\n')
    def call(path,headers=None,method='GET'):
        c=http.client.HTTPSConnection('127.0.0.1',port,context=ctx,timeout=5)
        try:
            c.request(method,path,headers=headers or {});r=c.getresponse()
            h={k.lower():v for k,v in r.getheaders()};body=r.read()
            assert 'x-server-internal' not in h
            return r.status,h,body
        finally:c.close()
    def issue(query=''):
        s,h,b=call('/issue'+query,AUTH);assert s==200,(s,b)
        obj=json.loads(b);url=obj['url'];assert obj['enabled']=='1',obj
        assert isinstance(url,str) and url.startswith('/_server/download/') and len(url.rsplit('/',1)[-1])==43,obj
        assert 'no-store' in h['cache-control']
        cookie=h.get('set-cookie')
        if cookie:
            assert 'Secure' in cookie and 'HttpOnly' in cookie and 'SameSite=Lax' in cookie and f'Path={url};' in cookie,cookie
        return url,({'Cookie':cookie.split(';',1)[0]} if cookie else {})
    log=base/'diagnostic'
    with log.open('wb') as out:
        p=subprocess.Popen([str(BIN),'--config',str(cfg)],cwd=ROOT,stdout=out,stderr=subprocess.STDOUT)
        try:
            for _ in range(200):
                if p.poll() is not None:raise RuntimeError(log.read_text())
                try:
                    if call('/issue')[0]==403:break
                except OSError:pass
                time.sleep(.05)
            else:raise AssertionError('readiness')
            url,proof=issue()
            assert call(url)[0]==404
            assert call(url,AUTH)[0]==404
            assert call(url,{'Cookie':'__Secure-server-download='+'A'*43})[0]==404
            assert call(url+'?leak=1',proof)[0]==404
            assert call(url,proof,'POST')[0]==405
            s,h,b=call(url,proof,'HEAD');assert s==200 and not b and int(h['content-length'])==len(DATA)
            s,h,b=call(url,{**proof,'Range':'bytes=65536-'})
            assert s==206 and b==DATA[65536:] and 'no-store' in h['cache-control']
            assert h['content-disposition']=='attachment; filename="report.pdf"'
            assert 'etag' not in h and 'last-modified' not in h and h['referrer-policy']=='no-referrer'
            s,h,b=call(url,{**proof,'Range':'bytes=0-65535'})
            assert s==206 and b==DATA[:65536]
            assert call(url,proof)[0]==404
            url,proof=issue('?count=2&resume=0')
            assert call(url,proof)[::2]==(200,DATA)
            assert call(url,proof)[::2]==(200,DATA)
            assert call(url,proof)[0]==404
            url,proof=issue('?ttl=1')
            time.sleep(1.2);assert call(url,proof)[0]==404
            url,proof=issue('?ip=1')
            s,h,b=call('/revoke?'+urllib.parse.urlencode({'url':url}),AUTH)
            assert s==200 and json.loads(b)['revoked'] is True
            assert call(url,proof)[0]==404
            url,proof=issue('?target=files/changed.pdf')
            (private/'changed.pdf').write_bytes(b'new contents')
            assert call(url,proof)[0]==404
            for target in ('files/../report.pdf','files/symlink.pdf','files/missing.pdf'):
                s,h,b=call('/issue?'+urllib.parse.urlencode({'target':target}),AUTH)
                assert s==200 and json.loads(b)['url'] is False and 'set-cookie' not in h,(target,b)
            for n in (0,1024,400000):
                url,proof=issue('?dynamic='+str(n))
                s,h,b=call(url,proof)
                assert s==200 and b==b'a\x00b'*n and h['content-disposition']=='attachment; filename="generated.pdf"',(n,s)
                assert call(url,proof)[0]==404
            s,h,b=call('/issue?dynamic=2&filename=..%2Fbad',AUTH)
            assert s==200 and json.loads(b)['url'] is False
            assert sorted(p.name for p in private.iterdir())==['changed.pdf','report.pdf','symlink.pdf']
            url,proof=issue('?bind=0');assert not proof
            assert call(url)[::2]==(200,DATA)
            assert call(url)[0]==404
        except Exception:print(log.read_text(),flush=True);raise
        finally:
            if p.poll() is None:p.send_signal(signal.SIGTERM)
            p.wait(timeout=15)
        assert p.returncode==0,log.read_text()
print('SERVER_GHOST_DELIVERY_OK',flush=True)
