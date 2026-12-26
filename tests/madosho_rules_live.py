#!/usr/bin/env python3
"""Real HTTP dispatch: private Madosho.rules, hot reload, errors and safe fallback."""
import http.client,json,os,pathlib,signal,subprocess,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
WORKER=ROOT/'target/release/tensekai-runtime'
PORT=18155
with tempfile.TemporaryDirectory(prefix='madosho_rules-live-') as td:
    base=pathlib.Path(td);app=base/'app';www=app/'www';www.mkdir(parents=True)
    (www/'index.php').write_text('<?php echo json_encode(["uri"=>$_SERVER["REQUEST_URI"],"query"=>$_SERVER["QUERY_STRING"],"get"=>$_GET,"script"=>$_SERVER["SCRIPT_NAME"],"pid"=>getmypid()]);')
    (www/'secret.txt').write_text('private-route')
    (www/'ok.txt').write_text('public-static')
    (www/'hidden.php').write_text('<?php echo "UNAPPROVED";')
    (www/'Madosho.rules').write_text('PUBLIC_MUST_NEVER_SERVE')
    (www/'Madosho.rules.errors.log').write_text('PUBLIC_MUST_NEVER_SERVE')
    cfg=base/'worker.toml'
    cfg.write_text(f'[server]\nlisten="127.0.0.1:{PORT}"\nphp_threads=2\nmax_inflight=16\nhosts=["a.test"]\n[application]\nroot={json.dumps(str(app))}\npublic="www"\n[php]\nini={json.dumps(str(ROOT/"php.ini"))}\nentrypoints=["/index.php"]\n')
    rules=app/'Madosho.rules';diag=app/'Madosho.rules.errors.log'
    def publish(source):
        tmp=app/'rules.tmp';tmp.write_text(source);tmp.replace(rules)
    def get(path,method='GET'):
        conn=http.client.HTTPConnection('127.0.0.1',PORT,timeout=2)
        try:
            conn.request(method,path,headers={'Host':'a.test'});r=conn.getresponse()
            return r.status,r.read(),r.getheader('Location')
        finally:conn.close()
    def wait_for(fn):
        deadline=time.monotonic()+10
        while time.monotonic()<deadline:
            try:
                if fn():return
            except (OSError,http.client.HTTPException):pass
            time.sleep(.05)
        raise AssertionError('condition not reached')
    publish('Bogus invalid')
    with (base/'worker.log').open('wb') as log:
        p=subprocess.Popen([str(WORKER),'--config',str(cfg)],cwd=ROOT,stdout=log,stderr=subprocess.STDOUT)
        try:
            wait_for(lambda:get('/')[0]==200)
            pid=json.loads(get('/')[1])['pid']
            assert get('/secret.txt')[:2]==(200,b'private-route')
            first=diag.read_text();assert 'E_DIRECTIVE' in first and 'default-front-controller' in first
            publish('Deny ^/secret\\.txt$\nRewrite ^/product/([0-9]+)$ /index.php?id=$1 [L,QSA]\nRewrite ^/asset$ /ok.txt\nRewrite ^/bad$ /hidden.php\nRedirect ^/old$ /new [R=301,L]')
            wait_for(lambda:get('/secret.txt')[0]==403)
            status,body,_=get('/product/42?lang=it')
            d=json.loads(body);assert status==200 and d=={'uri':'/product/42?lang=it','query':'id=42&lang=it','get':{'id':'42','lang':'it'},'script':'/index.php','pid':pid},d
            assert get('/asset')[:2]==(200,b'public-static')
            assert get('/old?x=1')[::2]==(301,'/new?x=1')
            # This fixture explicitly approves only the root controller.
            # Automatic public PHP discovery is a separate policy.
            assert get('/hidden.php')[0]==404
            assert get('/bad')[0]==404
            for path in ['/Madosho.rules','/Madosho.rules.errors.log','/.env','/%2e%2e/index.php']:assert get(path)[0]==404,path
            publish('Deny [')
            wait_for(lambda:'E_PATTERN' in diag.read_text())
            assert get('/secret.txt')[0]==403 and get('/old')[0]==301
            assert diag.read_text().startswith(first) and 'last-good' in diag.read_text()
            before=diag.read_text();time.sleep(.8);assert diag.read_text()==before
            rules.unlink()
            wait_for(lambda:'E_REMOVED' in diag.read_text())
            assert get('/secret.txt')[0]==403
            publish('')
            wait_for(lambda:get('/secret.txt')[0]==200)
            assert json.loads(get('/')[1])['pid']==pid
            # An unsafe diagnostic target must not be followed.
            diag.unlink();victim=base/'victim';victim.write_text('untouched')
            diag.symlink_to(victim)
            publish('Deny [')
            wait_for(lambda:'TENSEKAI_MADOSHO_RULES_DIAGNOSTIC_UNAVAILABLE' in (base/'worker.log').read_text())
            assert victim.read_text()=='untouched' and get('/secret.txt')[0]==200
            publish('Deny ^/secret\\.txt$')
            wait_for(lambda:get('/secret.txt')[0]==403)
            assert json.loads(get('/')[1])['pid']==pid
            # Conditions use the same public root as static dispatch.
            (www/'folder').mkdir()
            (www/'folder'/'index.html').write_text('folder-index')
            (www/'escape').symlink_to(base/'victim')
            (www/'pipe').unlink(missing_ok=True)
            os.mkfifo(www/'pipe')
            publish('When Method POST Or Method GET And Path ^/api/ {\nWhen Not Path ^/api/private {\nReturn 410\n}\n}\nWhen Not File And Not Directory {\nRewrite ^/.*$ /index.php?fallback=1 [L,QSA]\n}\nDeny ^/secret\\.txt$')
            wait_for(lambda:get('/api/item')[0]==410)
            assert get('/else','POST')[0]==410
            assert get('/ok.txt')[:2]==(200,b'public-static')
            assert get('/folder/')[:2]==(200,b'folder-index')
            status,body,_=get('/missing?lang=it')
            d=json.loads(body)
            assert status==200 and d['query']=='fallback=1&lang=it' and d['pid']==pid,d
            assert get('/api/private')[0]==200
            assert get('/escape')[0]==403
            assert get('/pipe')[0]==403
            assert get('/secret.txt')[0]==403
            # Filesystem conditions on a rewritten destination are checked
            # by conditional Deny rules, regardless of declaration order.
            publish('Rewrite ^/alias$ /ok.txt\nWhen File {\nDeny ^/ok\\.txt$\n}')
            wait_for(lambda:get('/alias')[0]==403)
            assert get('/ok.txt')[0]==403
            assert json.loads(get('/')[1])['pid']==pid
        finally:
            if p.poll() is None:p.send_signal(signal.SIGTERM)
            try:p.wait(timeout=15)
            except subprocess.TimeoutExpired:p.kill();p.wait()
        assert p.returncode==0,(base/'worker.log').read_text()
    print('TENSEKAI_MADOSHO_RULES_LIVE_OK default fallback live rewrite PHP query static redirect deny protected names invalid last-good deletion empty reset log append symlink veto same worker',flush=True)
    print('TENSEKAI_MADOSHO_RULES_CONDITIONS_OK nested method path precedence file directory symlink FIFO post-rewrite deny return same worker',flush=True)
