#!/usr/bin/env python3
import http.client,json,pathlib,signal,subprocess,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1];RUNTIME=ROOT/'target/release/tensekai-runtime';PORT=18198
with tempfile.TemporaryDirectory(prefix='tensekai-response-policy-') as td:
    base=pathlib.Path(td);app=base/'app';pub=app/'public';pub.mkdir(parents=True);(pub/'index.html').write_text('public')
    (pub/'docs').mkdir();(pub/'docs'/'x.txt').write_text('x')
    err=base/'404.html';err.write_text('<h1>Not here</h1>');err.chmod(0o600)
    cfg=base/'worker.toml';orig=f'[server]\nlisten="127.0.0.1:{PORT}"\n[application]\nroot={json.dumps(str(app))}\n'
    cfg.write_text(orig+f'[response.headers]\nX-Frame-Options="DENY"\nStrict-Transport-Security="max-age=3600"\n[response.errors]\n"404"={json.dumps(str(err))}\n[[response.routes]]\nprefix="/docs/"\n[response.routes.headers]\nX-Frame-Options="SAMEORIGIN"\nAccess-Control-Allow-Origin="https://example.test"\n')
    def get(path='/',method='GET',headers=None):
        c=http.client.HTTPConnection('127.0.0.1',PORT,timeout=3)
        try:
            c.request(method,path,headers=headers or {});r=c.getresponse();return r.status,{k.lower():v for k,v in r.getheaders()},r.read()
        finally:c.close()
    log=base/'run.log'
    with log.open('wb') as out:
        proc=subprocess.Popen([str(RUNTIME),'--config',str(cfg)],cwd=ROOT,stdout=out,stderr=subprocess.STDOUT)
        try:
            for _ in range(200):
                if proc.poll() is not None:raise RuntimeError(log.read_text())
                try:
                    if get()[0]==200:break
                except OSError:pass
                time.sleep(.05)
            else:raise RuntimeError('readiness timeout')
            s,h,d=get();assert s==200 and d==b'public' and h['x-frame-options']=='DENY' and 'strict-transport-security' not in h
            s,h,d=get('/docs/x.txt');assert s==200 and h['x-frame-options']=='SAMEORIGIN' and h['access-control-allow-origin']=='https://example.test'
            s,h,d=get('/missing');assert s==404 and d==b'<h1>Not here</h1>' and h['cache-control']=='no-store'
            s,h,d=get('/missing','HEAD');assert s==404 and not d and h['content-length']==str(len(b'<h1>Not here</h1>'))
            assert get('/.env')[0]==404
            s,h,d=get('/missing',headers={'Accept':'text/html'});assert d==b'<h1>Not here</h1>'
        except Exception:print(log.read_text(),flush=True);raise
        finally:
            if proc.poll() is None:proc.send_signal(signal.SIGTERM)
            try:proc.wait(timeout=15)
            except subprocess.TimeoutExpired:proc.kill();proc.wait()
        assert proc.returncode==0,log.read_text()
    for extra in ['[response.headers]\nContent-Length="1"','[response.headers]\nCache-Control="public"','[response.headers]\nX-Content-Type-Options="off"','[response.errors]\n"200"="404.html"']:
        cfg.write_text(orig+extra+'\n');assert subprocess.run([str(RUNTIME),'--check-config',str(cfg)],capture_output=True,timeout=10).returncode!=0,extra
print('TENSEKAI_RESPONSE_POLICY_OK',flush=True)
