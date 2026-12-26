#!/usr/bin/env python3
"""Private attachment and portable PHP capability contract; no token support yet."""
import http.client,json,os,pathlib,signal,socket,subprocess,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
BIN=ROOT/'target/release/tensekai-runtime'
DATA=b'0123456789-private-fixture'
CONTROL={'x-server-internal','x-tensekai-internal','x-accel-redirect','x-sendfile'}
with tempfile.TemporaryDirectory(prefix='server-private-') as td:
    base=pathlib.Path(td);app=base/'app'
    (app/'public').mkdir(parents=True);(app/'private/downloads').mkdir(parents=True)
    private=app/'private/downloads'
    (private/'report.pdf').write_bytes(DATA)
    (private/'secret.php').write_text('<?php echo "SECRET";')
    (private/'link.pdf').symlink_to(private/'report.pdf')
    (app/'public/index.php').write_text("""<?php
$path = parse_url($_SERVER['REQUEST_URI'], PHP_URL_PATH);
if ($path === '/meta') {
    header('Content-Type: application/json');
    echo json_encode(['software'=>$_SERVER['SERVER_SOFTWARE']??null,
        'enabled'=>$_SERVER['SERVER_PRIVATE_DELIVERY']??null,
        'control'=>isset($_SERVER['HTTP_X_SERVER_INTERNAL'])]);
    return;
}
if ($path === '/legacy') { header('X-Tensekai-Internal: files/report.pdf'); return; }
if ($path === '/foreign') { header('X-Accel-Redirect: /secret'); header('X-Sendfile: /secret'); echo 'normal'; return; }
if (($_SERVER['HTTP_AUTHORIZATION']??'') !== 'Bearer fixture') { http_response_code(403); return; }
switch ($path) {
case '/download': header('X-Server-Internal: files/report.pdf'); break;
case '/bad': header('X-Server-Internal: files/../report.pdf'); break;
case '/link': header('X-Server-Internal: files/link.pdf'); break;
case '/php': header('X-Server-Internal: files/secret.php'); break;
case '/missing': header('X-Server-Internal: files/missing.pdf'); break;
case '/duplicate': header('X-Server-Internal: files/report.pdf'); header('X-Server-Internal: files/report.pdf', false); break;
case '/bad-status': header('X-Server-Internal: files/report.pdf'); http_response_code(403); break;
default: http_response_code(404);
}
""")
    cfg=base/'site.toml'
    def run(enabled):
        with socket.socket() as s:
            s.bind(('127.0.0.1',0));port=s.getsockname()[1]
        cfg.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=2\nmax_inflight=16\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ROOT/"php.ini"))}\n[private_delivery]\nallow_php={str(enabled).lower()}\n[private_delivery.mappings]\nfiles="private/downloads"\n')
        log=base/'log'
        def call(path,method='GET',headers=None):
            c=http.client.HTTPConnection('127.0.0.1',port,timeout=5)
            try:
                c.request(method,path,headers=headers or {})
                r=c.getresponse();h={k.lower():v for k,v in r.getheaders()};body=r.read()
                assert not CONTROL.intersection(h),h
                return r.status,h,body
            finally:c.close()
        with log.open('wb') as out:
            p=subprocess.Popen([str(BIN),'--config',str(cfg)],cwd=ROOT,stdout=out,stderr=subprocess.STDOUT)
            try:
                for _ in range(200):
                    if p.poll() is not None:raise RuntimeError(log.read_text())
                    try:
                        if call('/meta')[0]==200:break
                    except OSError:pass
                    time.sleep(.05)
                else:raise AssertionError('readiness')
                meta=json.loads(call('/meta',headers={'Server-Private-Delivery':'1','X-Server-Internal':'files/report.pdf'})[2])
                assert meta['software'].startswith('Tensekai/'),meta
                assert meta['enabled']==('1' if enabled else '0') and not meta['control'],meta
                auth={'Authorization':'Bearer fixture'}
                assert call('/download')[0]==403
                assert call('/private/downloads/report.pdf',headers=auth)[0]==404
                assert call('/foreign')[2]==b'normal'
                assert call('/legacy')[0]==502
                if not enabled:
                    assert call('/download',headers=auth)[0]==502
                    return
                status,h,body=call('/download',headers=auth)
                assert status==200 and body==DATA
                assert 'no-store' in h['cache-control'] and h['content-disposition']=='attachment; filename="report.pdf"'
                status,h,body=call('/download','HEAD',auth)
                assert status==200 and body==b'' and int(h['content-length'])==len(DATA)
                status,h,body=call('/download',headers={**auth,'Range':'bytes=2-5'})
                assert status==206 and body==DATA[2:6]
                for path in ('/bad','/link','/php','/missing'):
                    assert call(path,headers=auth)[0]==404,path
                for path in ('/duplicate','/bad-status'):
                    assert call(path,headers=auth)[0]==502,path
                assert call('/download','POST',auth)[0]==405
            except Exception:print(log.read_text(),flush=True);raise
            finally:
                if p.poll() is None:p.send_signal(signal.SIGTERM)
                p.wait(timeout=15)
    run(True)
    run(False)
print('SERVER_PRIVATE_DELIVERY_OK',flush=True)
