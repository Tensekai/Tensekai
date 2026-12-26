#!/usr/bin/env python3
"""Basic auth over actual TLS, cache privacy, and concurrent request limit."""
import base64,http.client,json,pathlib,signal,socket,ssl,subprocess,tempfile,time,threading
ROOT=pathlib.Path(__file__).resolve().parents[1]
RUNTIME=ROOT/'target/release/tensekai-runtime'
PORT=18197
# Fixed public test fixture for password "secret" (never use in deployment).
hash_value='$argon2id$v=19$m=19456,t=2,p=1$v4saAOU1jLrWWVoYD8GzaA$TWD4Fbg12hSelfYTIyolfu2/WAK9NkTZTml26w9K/mg'
with tempfile.TemporaryDirectory(prefix='tensekai-http-access-') as td:
    base=pathlib.Path(td);app=base/'app';pub=app/'public';pub.mkdir(parents=True)
    (pub/'index.html').write_text('public')
    cfg=base/'worker.toml';cert=base/'cert.pem';key=base/'key.pem'
    subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1','-subj','/CN=localhost','-keyout',str(key),'-out',str(cert)],check=True,capture_output=True)
    settings=f'[server]\nlisten="127.0.0.1:{PORT}"\nhttp2_max_streams=5\nphp_threads=2\nmax_inflight=8\n[server.tls]\ncertificate={json.dumps(str(cert))}\nprivate_key={json.dumps(str(key))}\n[application]\nroot={json.dumps(str(app))}\n[access.basic_auth]\nrealm="Private"\n[access.basic_auth.users]\nuser={json.dumps(hash_value)}\n[access.requests]\nmax_total=4\nmax_per_ip=2\n'
    cfg.write_text(settings)
    context=ssl._create_unverified_context()
    def get(auth=None,method='GET',path='/',accept=None):
        c=http.client.HTTPSConnection('127.0.0.1',PORT,timeout=4,context=context)
        try:
            headers={'Authorization':auth} if auth else {}
            if accept:headers['Accept']=accept
            c.request(method,path,headers=headers);r=c.getresponse()
            return r.status,{k.lower():v for k,v in r.getheaders()},r.read()
        finally:c.close()
    token='Basic '+base64.b64encode(b'user:secret').decode()
    log=base/'run.log'
    with log.open('wb') as out:
        proc=subprocess.Popen([str(RUNTIME),'--config',str(cfg)],cwd=ROOT,stdout=out,stderr=subprocess.STDOUT)
        try:
            for _ in range(200):
                if proc.poll() is not None:raise RuntimeError(log.read_text())
                try:
                    if get()[0]==401:break
                except OSError:pass
                time.sleep(.05)
            else:raise RuntimeError('readiness timeout '+log.read_text())
            from h2_settings import advertised_limit
            assert advertised_limit('127.0.0.1',PORT,'localhost')==5
            s,h,d=get();assert s==401 and h['www-authenticate']=='Basic realm="Private", charset="UTF-8"' and h['cache-control']=='no-store'
            for auth in ('Basic !!!','Bearer secret','Basic '+base64.b64encode(b'user:bad').decode(),'Basic '+base64.b64encode(b'unknown:secret').decode()):
                assert get(auth)[0]==401,auth
            s,h,d=get(token);assert s==200 and d==b'public' and h['cache-control']=='private, no-store'
            s,h,d=get(token,'HEAD');assert s==200 and not d and h['cache-control']=='private, no-store'
            assert get(path='/missing')[0]==401
            assert get(token,path='/missing')[0]==404
            s,h,d=get(token,path='/missing',accept='text/html');assert s==404 and b'Tensekai PHP' in d and h['content-type'].startswith('text/html')
            s,h,d=get(path='/',accept='text/html');assert s==401 and 'www-authenticate' in h and b'Tensekai PHP' in d
            assert get()[0]==401
        except Exception:print(log.read_text(),flush=True);raise
        finally:
            if proc.poll() is None:proc.send_signal(signal.SIGTERM)
            try:proc.wait(timeout=15)
            except subprocess.TimeoutExpired:proc.kill();proc.wait()
        assert proc.returncode==0,log.read_text()
    # Now use the same authenticated listener with real PHP and a cache-eligible route.
    (pub/'index.html').unlink()
    (app/'Madosho.rules').write_text('Cache On\nCache Prefix /cached/ TTL=60\n')
    (pub/'index.php').write_text('''<?php
header("Content-Type: application/json");
$path=parse_url($_SERVER["REQUEST_URI"], PHP_URL_PATH);
if ($path==="/missing") http_response_code(404);
if (str_starts_with($path,"/cached/")) header("Cache-Control: public, s-maxage=60");
if ($path==="/slow") {
    $id=($_GET["id"]??"")==="a"?"a":"b";
    file_put_contents(dirname(__DIR__)."/started-".$id,"1");
    usleep(1500000);
}
echo json_encode(["nonce"=>bin2hex(random_bytes(8)),"auth"=>$_SERVER["HTTP_AUTHORIZATION"]??null,
"ip"=>$_SERVER["REMOTE_ADDR"],"https"=>$_SERVER["HTTPS"]??"off"]);
''')
    err=base/'404.html';err.write_text('<h1>Custom 404</h1>');err.chmod(0o600)
    cfg.write_text(settings+f'[php]\nini={json.dumps(str(ROOT/"php.ini"))}\n[response.errors]\n"404"={json.dumps(str(err))}\n')
    log=base/'php.log'
    with log.open('wb') as out:
        proc=subprocess.Popen([str(RUNTIME),'--config',str(cfg)],cwd=ROOT,stdout=out,stderr=subprocess.STDOUT)
        try:
            for _ in range(200):
                if proc.poll() is not None:raise RuntimeError(log.read_text())
                try:
                    if get()[0]==401:break
                except OSError:pass
                time.sleep(.05)
            else:raise RuntimeError('PHP readiness timeout')
            first=get(token,path='/cached/item');second=get(token,path='/cached/item')
            for result in (first,second):
                s,h,d=result;assert s==200 and h['cache-control']=='private, no-store' and 'age' not in h
                assert json.loads(d)['auth'] is None and json.loads(d)['https']=='on'
            assert json.loads(first[2])['nonce']!=json.loads(second[2])['nonce']
            assert get(path='/cached/item')[0]==401
            s,h,d=get(token,path='/missing',accept='text/html')
            assert s==404 and h['content-type'].startswith('application/json') and 'nonce' in json.loads(d)
            results=[]
            ts=[threading.Thread(target=lambda i=i:results.append(get(token,path='/slow?id='+i)[0])) for i in ('a','b')]
            for t in ts:t.start()
            end=time.monotonic()+3
            while not all((app/('started-'+i)).exists() for i in ('a','b')):
                assert time.monotonic()<end,log.read_text();time.sleep(.01)
            s,h,d=get(token);assert s==429 and h['retry-after']=='1'
            for t in ts:t.join(4)
            assert sorted(results)==[200,200],results
            assert get(token)[0]==200
        except Exception:print(log.read_text(),flush=True);raise
        finally:
            if proc.poll() is None:proc.send_signal(signal.SIGTERM)
            try:proc.wait(timeout=15)
            except subprocess.TimeoutExpired:proc.kill();proc.wait()
        assert proc.returncode==0,log.read_text()
    cfg.write_text(settings.replace(f'[server.tls]\ncertificate={json.dumps(str(cert))}\nprivate_key={json.dumps(str(key))}\n',''))
    assert subprocess.run([str(RUNTIME),'--check-config',str(cfg)],capture_output=True,timeout=10).returncode!=0
print('TENSEKAI_HTTP_ACCESS_EXTENDED_OK',flush=True)
