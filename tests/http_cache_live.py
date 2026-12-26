#!/usr/bin/env python3
"""Native cache over real PHP HTTP, invalidation and policy epochs."""
import http.client,json,pathlib,signal,subprocess,tempfile,time,threading
ROOT=pathlib.Path(__file__).resolve().parents[1]
BIN=ROOT/'target/release/tensekai-runtime'
with tempfile.TemporaryDirectory(prefix='tensekai-cache-') as td:
    base=pathlib.Path(td)
    policy='Cache On\nCache Prefix /public TTL=60\nCache Exact /short TTL=1\nNoCache Exact /public/excluded\n'
    workers=[];logs=[]
    def publish(app,source):
        tmp=app/'rules.tmp';tmp.write_text(source);tmp.replace(app/'Madosho.rules')
    def start(name,port):
        app=base/name;(app/'public').mkdir(parents=True)
        publish(app,policy)
        (app/'public/index.php').write_text('''<?php
$path=parse_url($_SERVER["REQUEST_URI"],PHP_URL_PATH);
if ($path==="/clear") { echo json_encode(tensekai_cache_clear()); return; }
if ($path==="/purge") { echo json_encode(tensekai_cache_purge($_GET["path"]??"")); return; }
if ($path==="/public/private") header("Cache-Control: private");
elseif ($path==="/public/no-store") header("Cache-Control: public, no-store");
elseif ($path==="/public/unmarked") {}
else header("Cache-Control: public, s-maxage=60");
if ($path==="/public/cookie") header("Set-Cookie: fixture=one");
if ($path==="/public/vary") header("Vary: Accept");
if ($path==="/public/jwt") header("X-JWT: fixture-token");
if ($path==="/public/auth-response") header("Authorization: Bearer fixture-token");
if ($path==="/public/slow") {file_put_contents(dirname(__DIR__)."/started","1");usleep(1000000);}
echo json_encode(["nonce"=>bin2hex(random_bytes(8)),"uri"=>$_SERVER["REQUEST_URI"],"auth"=>$_SERVER["HTTP_AUTHORIZATION"]??null]);
''')
        cfg=base/(name+'.toml');cfg.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=4\nmax_inflight=32\nhosts=["{name}.test"]\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ROOT/"php.ini"))}\n')
        log=(base/(name+'.log')).open('wb');logs.append(log)
        p=subprocess.Popen([str(BIN),'--config',str(cfg)],cwd=ROOT,stdout=log,stderr=subprocess.STDOUT);workers.append(p)
        return app
    def get(port,path,headers=None,method='GET'):
        c=http.client.HTTPConnection('127.0.0.1',port,timeout=5)
        try:
            h={'Host':('a' if port==18159 else 'b')+'.test'};h.update(headers or {})
            c.request(method,path,headers=h);r=c.getresponse();data=r.read()
            assert r.status==200,(r.status,data)
            return json.loads(data),r.getheader('Age')
        finally:c.close()
    def wait_for(fn):
        end=time.monotonic()+12
        while time.monotonic()<end:
            try:
                if fn():return
            except (OSError,http.client.HTTPException):pass
            time.sleep(.05)
        raise AssertionError('timeout')
    try:
        a=start('a',18159);b=start('b',18160)
        for port in (18159,18160):wait_for(lambda:get(port,'/ready')[0])
        def hit(port,path):
            first,age=get(port,path);second,age2=get(port,path)
            assert first==second and age2 is not None,(path,first,second,age2)
            return second
        def miss(path,headers=None,method='GET'):
            x,_=get(18159,path,headers,method);y,age=get(18159,path,headers,method)
            assert x!=y and age is None,(path,x,y,age)
        before=hit(18159,'/public/item?x=1');other=hit(18160,'/public/item?x=1')
        assert before!=other
        assert hit(18159,'/public/item?x=2')!=before
        for path in ['/public/excluded','/public/private','/public/no-store','/public/unmarked','/public/cookie','/public/vary']:miss(path)
        for h in [{'Authorization':'Bearer fixture'},{'Cookie':'a=b'},{'X-Api-Key':'fixture'},{'X-Custom':'fixture'},{'Cache-Control':'no-store'},{'Range':'bytes=0-2'}]:miss('/public/item?x=1',h)
        miss('/public/item?x=1',method='POST')
        assert get(18159,'/public/item?x=1')[0]==before
        refreshed,_=get(18159,'/public/item?x=1',{'Cache-Control':'no-cache'})
        assert refreshed!=before and get(18159,'/public/item?x=1')[0]==refreshed
        assert get(18159,'/purge?path=%2Fpublic%2Fitem',method='POST')[0] is True
        assert hit(18159,'/public/item?x=1')!=refreshed
        assert get(18160,'/public/item?x=1')[0]==other
        old=hit(18159,'/short');time.sleep(1.1);assert hit(18159,'/short')!=old
        assert get(18159,'/purge?path=..',method='POST')[0] is False
        result=[]
        t=threading.Thread(target=lambda:result.append(get(18159,'/public/slow')[0]));t.start()
        wait_for(lambda:(a/'started').exists())
        assert get(18159,'/clear',method='POST')[0] is True
        t.join(6);assert len(result)==1
        assert hit(18159,'/public/slow')!=result[0]
        # Syntax errors preserve routing but disable cache, including old hits.
        publish(a,policy+'Bogus\n')
        wait_for(lambda:(a/'Madosho.rules.errors.log').exists() and 'E_DIRECTIVE' in (a/'Madosho.rules.errors.log').read_text())
        miss('/public/item?x=1')
        publish(a,policy+'Authorization Off\n')
        wait_for(lambda:get(18159,'/public/item?x=1',{'Authorization':'Bearer fixture'})[0]['auth'] is None)
        miss('/public/item?x=1',{'Authorization':'Bearer fixture'})
        hit(18159,'/public/item?x=1')
        assert get(18160,'/public/item?x=1')[0]==other
        # Header veto rejects otherwise cacheable responses and requests,
        # without stripping the header or changing PHP authentication.
        cached=hit(18159,'/public/jwt')
        publish(a,policy+'NoCache Header X-JWT\nNoCache Header Accept-Language\n')
        wait_for(lambda:get(18159,'/public/jwt')[0]!=cached)
        miss('/public/jwt')
        miss('/unconfigured-public')
        miss('/public/auth-response')
        miss('/public/item',{'Accept-Language':'it'})
        hit(18159,'/public/item')
        miss('/public/item',{'X-JWT':'fixture'})
        conn=http.client.HTTPConnection('127.0.0.1',18159,timeout=3)
        try:
            conn.request('GET','/public/jwt',headers={'Host':'a.test'})
            response=conn.getresponse();response.read()
            assert response.status==200 and response.getheader('X-JWT')=='fixture-token' and response.getheader('Age') is None
        finally:conn.close()
        print('TENSEKAI_CACHE_HEADER_VETO_OK case-insensitive request response header presence preserves original header policy epoch built-in credential response veto',flush=True)
        publish(a,'Cache Off\nAuthorization Off\n')
        wait_for(lambda:get(18159,'/public/item?x=1',{'Authorization':'Bearer reload-probe'})[0]['auth'] is None)
        miss('/public/item?x=1')
    finally:
        for p in workers:
            if p.poll() is None:p.send_signal(signal.SIGTERM)
        for p in workers:
            try:p.wait(timeout=20)
            except subprocess.TimeoutExpired:p.kill();p.wait()
        for log in logs:log.close()
    print('TENSEKAI_HTTP_CACHE_LIVE_OK public PHP hit query variants credential veto private response veto refresh TTL purge clear in-flight fence invalid policy isolation',flush=True)
