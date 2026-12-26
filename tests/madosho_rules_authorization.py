#!/usr/bin/env python3
"""Authorization passthrough defaults, live opt-out and administrator veto."""
import base64,http.client,json,pathlib,signal,subprocess,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
WORKER=ROOT/'target/release/tensekai-runtime'
PORT=18157
with tempfile.TemporaryDirectory(prefix='tensekai-auth-') as td:
    base=pathlib.Path(td);app=base/'app';www=app/'public';www.mkdir(parents=True)
    (www/'index.php').write_text('<?php echo json_encode(["auth"=>$_SERVER["HTTP_AUTHORIZATION"]??null,"user"=>$_SERVER["PHP_AUTH_USER"]??null,"pw"=>$_SERVER["PHP_AUTH_PW"]??null,"digest"=>$_SERVER["PHP_AUTH_DIGEST"]??null,"pid"=>getmypid()]);')
    cfg=base/'worker.toml';rules=app/'Madosho.rules'
    def configure(allow,persistent=False):
        cfg.write_text(f'[server]\nlisten="127.0.0.1:{PORT}"\nphp_threads=1\nmax_inflight=16\nhosts=["a.test"]\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ROOT/"php.ini"))}\nforward_authorization={str(allow).lower()}\npersistent={str(persistent).lower()}\n')
    def publish(source):
        tmp=app/'rules.tmp';tmp.write_text(source);tmp.replace(rules)
    def request(value=None):
        conn=http.client.HTTPConnection('127.0.0.1',PORT,timeout=2)
        try:
            headers={'Host':'a.test'}
            if value is not None:headers['Authorization']=value
            conn.request('GET','/',headers=headers)
            r=conn.getresponse();assert r.status==200
            return json.loads(r.read())
        finally:conn.close()
    def wait_for(fn):
        end=time.monotonic()+10
        while time.monotonic()<end:
            try:
                if fn():return
            except (OSError,http.client.HTTPException):pass
            time.sleep(.05)
        raise AssertionError('condition timeout')
    basic='Basic '+base64.b64encode(b'test-user:test-pass').decode()
    bearer='Bearer fixture-token'
    def check_off(pid):
        for value in (basic,bearer,'Digest username="fixture"',None):
            d=request(value)
            assert d=={'auth':None,'user':None,'pw':None,'digest':None,'pid':pid},d
    def check_on(pid):
        d=request(basic)
        assert d['auth']==basic and d['user']=='test-user' and d['pw']=='test-pass' and d['pid']==pid,d
        d=request(bearer)
        assert d['auth']==bearer and d['user'] is None and d['pw'] is None,d
        assert request(None)['auth'] is None
    def run(allow):
        configure(allow)
        with (base/'worker.log').open('wb') as log:
            p=subprocess.Popen([str(WORKER),'--config',str(cfg)],cwd=ROOT,stdout=log,stderr=subprocess.STDOUT)
            try:
                wait_for(lambda:request() is not None)
                pid=request()['pid']
                if allow:
                    check_on(pid)
                    publish('Authorization Off')
                    wait_for(lambda:request(bearer)['auth'] is None)
                    check_off(pid)
                    publish('Authorization nonsense')
                    wait_for(lambda:(app/'Madosho.rules.errors.log').exists() and 'E_AUTHORIZATION_ARGUMENTS' in (app/'Madosho.rules.errors.log').read_text())
                    check_off(pid)
                    publish('Authorization On')
                    wait_for(lambda:request(bearer)['auth']==bearer)
                    check_on(pid)
                    publish('')
                    time.sleep(.5)
                    check_on(pid)
                else:
                    publish('Authorization On')
                    time.sleep(.5)
                    check_off(pid)
                assert request()['pid']==pid
            finally:
                if p.poll() is None:p.send_signal(signal.SIGTERM)
                try:p.wait(timeout=15)
                except subprocess.TimeoutExpired:p.kill();p.wait()
            assert p.returncode==0,(base/'worker.log').read_text()
    run(True)
    run(False)
    print('TENSEKAI_AUTHORIZATION_POLICY_OK default Basic Bearer forwarding live opt-out invalid last-good reenable admin veto same worker',flush=True)
