#!/usr/bin/env python3
"""Site access is before routing and static/cache/PHP; direct and proxy identity."""
import http.client,json,pathlib,signal,subprocess,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
RUNTIME=ROOT/'target/release/tensekai-runtime'
PORT=18195
with tempfile.TemporaryDirectory(prefix='tensekai-access-') as td:
    base=pathlib.Path(td);app=base/'app';pub=app/'public';pub.mkdir(parents=True)
    (pub/'index.html').write_text('public')
    (app/'Madosho.rules').write_text('When Path ^/return$ {\nReturn 410\n}\n')
    cfg=base/'worker.toml'
    original=f'[server]\nlisten="127.0.0.1:{PORT}"\n[application]\nroot={json.dumps(str(app))}\n'
    def get(path='/',headers=None,source='127.0.0.1'):
        c=http.client.HTTPConnection('127.0.0.1',PORT,timeout=3,source_address=(source,0))
        try:
            c.request('GET',path,headers=headers or {});r=c.getresponse()
            return r.status,dict((k.lower(),v) for k,v in r.getheaders()),r.read()
        finally:c.close()
    def run(label,settings,expected,test):
        cfg.write_text(original+settings)
        log=base/(label+'.log')
        with log.open('wb') as out:
            proc=subprocess.Popen([str(RUNTIME),'--config',str(cfg)],cwd=ROOT,stdout=out,stderr=subprocess.STDOUT)
            try:
                for _ in range(200):
                    if proc.poll() is not None:raise RuntimeError(log.read_text())
                    try:
                        # Use separate readiness address so rate tests start fresh.
                        if get(source='127.0.0.9')[0]==expected:break
                    except OSError:pass
                    time.sleep(.05)
                else:raise RuntimeError('readiness timeout '+log.read_text())
                test()
            except Exception:print(log.read_text(),flush=True);raise
            finally:
                if proc.poll() is None:proc.send_signal(signal.SIGTERM)
                try:proc.wait(timeout=15)
                except subprocess.TimeoutExpired:proc.kill();proc.wait()
            assert proc.returncode==0,log.read_text()
    def denied():
        for path in ('/','/return','/.env','/missing'):
            s,h,d=get(path,{'X-Forwarded-For':'192.0.2.1','CF-Connecting-IP':'192.0.2.1'})
            assert s==403 and h['cache-control']=='no-store',(path,s)
    run('deny','[access]\nallow=["127.0.0.0/8"]\ndeny=["127.0.0.1"]\n',200,denied)
    assert (app/'Madosho.rules').is_file()
    def proxy():
        def check(v):return get(headers={'X-Forwarded-For':v})[0]
        assert check('192.0.2.5')==200
        assert check('198.51.100.2, 192.0.2.6, 127.0.0.2')==200
        assert check('192.0.2.5, 198.51.100.2')==403
        for v in ('unknown','192.0.2.5:80','127.0.0.2','192.0.2.5,,127.0.0.2'):
            assert check(v)==400,v
        assert get()[0]==400
        assert get(headers={'X-Forwarded-For':'192.0.2.5'},source='127.0.0.8')[0]==403
        assert get(headers={'X-Forwarded-For':'192.0.2.5','Connection':'x-forwarded-for'})[0]==400
    run('proxy','[access]\nallow=["192.0.2.0/24"]\ntrusted_proxies=["127.0.0.1","127.0.0.2"]\nforwarded="x_forwarded_for"\n',403,proxy)
    def cloudflare():
        assert get(headers={'CF-Connecting-IP':'2001:db8::2'})[0]==200
        assert get(headers={'CF-Connecting-IP':'2001:db8::2, 192.0.2.1'})[0]==400
        assert get(headers={'CF-Connecting-IP':'2001:db8::2'},source='127.0.0.8')[0]==403
    run('cf','[access]\nallow=["2001:db8::/32"]\ntrusted_proxies=["127.0.0.1"]\nforwarded="cloudflare"\n',403,cloudflare)
    def rate():
        assert get()[0]==200
        assert get()[0]==200
        s,h,d=get();assert s==429 and h['retry-after']=='1' and h['cache-control']=='no-store'
        assert get(source='127.0.0.2')[0]==200
        time.sleep(1.1)
        assert get()[0]==200
    run('rate','[access.rate]\nrequests_per_second=1\nburst=2\nmax_clients=16384\n',200,rate)
    for setting in ['[access]\nallow=["10.0.0.1/8"]','[access]\nforwarded="cloudflare"','[access]\ntrusted_proxies=["0.0.0.0/0"]\nforwarded="cloudflare"','[access.rate]\nrequests_per_second=0\nburst=1','[access.rate]\nrequests_per_second=1\nburst=1\nmax_clients=65']:
        cfg.write_text(original+setting+'\n')
        result=subprocess.run([str(RUNTIME),'--check-config',str(cfg)],capture_output=True,timeout=10)
        assert result.returncode!=0,setting
print('TENSEKAI_ACCESS_POLICY_OK',flush=True)
