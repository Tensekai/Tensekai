#!/usr/bin/env python3
"""HTTP integration: actual nonpersistent PDO, same DSN, no local proxy listener."""
import concurrent.futures,json,os,pathlib,re,signal,subprocess,time,urllib.request,urllib.error
ROOT=pathlib.Path(__file__).resolve().parents[1]
OUT=ROOT/'benchmark-results'/'mysql'/'native'
OUT.mkdir(parents=True,exist_ok=True)
def run(threads,fn,stop_signal):
    env=dict(os.environ,TENSEKAI_PROXY_MAX=str(threads),TENSEKAI_NATIVE_MYSQL='1')
    path=OUT/f'compat-{threads}.log'
    with path.open('wb') as log:
        proc=subprocess.Popen([str(ROOT/'target/release/tensekai-runtime'),str(ROOT/'applications/native-mysql-test'),'18084',str(threads),'128'],cwd=ROOT,env=env,stdout=log,stderr=subprocess.STDOUT)
        try:
            for _ in range(100):
                if proc.poll() is not None:raise RuntimeError('native startup failed')
                if 'Tensekai listening' in path.read_text(errors='replace'):break
                time.sleep(.1)
            else:raise RuntimeError('native server not ready')
            def get(path):
                label=path.split('?',1)[0]
                if label!='/stress': print(f'MYSQL_NATIVE_TEST_BEGIN workers={threads} path={label}',flush=True)
                try:
                    with urllib.request.urlopen('http://127.0.0.1:18084'+path,timeout=20) as response:
                        if response.status!=200: raise RuntimeError(f'Unexpected HTTP status {response.status} for {label}')
                        result=json.load(response)
                except Exception as e:
                    print(f'MYSQL_NATIVE_TEST_ERROR path={label} process_status={proc.poll()} exception={type(e).__name__}',flush=True)
                    raise
                if label!='/stress': print(f'MYSQL_NATIVE_TEST_END workers={threads} path={label}',flush=True)
                return result
            fn(get)
        finally:
            if proc.poll() is None:
                print(f'MYSQL_NATIVE_STOP_REQUEST {stop_signal.name}',flush=True)
                proc.send_signal(stop_signal)
            try:proc.wait(timeout=30)
            except subprocess.TimeoutExpired:proc.kill();proc.wait()
            print(f'MYSQL_NATIVE_PROCESS_EXIT pid={proc.pid} returncode={proc.returncode}',flush=True)
            if proc.returncode is not None and proc.returncode<0:
                print(f'MYSQL_NATIVE_PROCESS_SIGNAL {signal.Signals(-proc.returncode).name}',flush=True)
            print(path.read_text(errors='replace'),flush=True)
    assert proc.returncode==0, f'Tensekai exited with status {proc.returncode}'
    assert 'Tensekai graceful shutdown requested' in path.read_text(), 'shutdown event not observed'
    m=re.search(r'MYSQL_NATIVE_STATS created=(\d+) reused=(\d+) reset=(\d+) discarded=(\d+) drained=true',path.read_text())
    assert m and int(m[1])==threads and int(m[2])>0 and int(m[4])==0, 'native reuse/reset proof missing'
    auth=re.search(r'MYSQL_NATIVE_DIRECT_AUTH authenticated=(\d+)',path.read_text())
    assert auth and int(auth[1])==int(m[2]), 'native handshake bypass not exercised for every reused session'
    acquire=re.search(r'MYSQL_NATIVE_ACQUISITION ready=(\d+) slow=(\d+) batch_resets=(\d+)',path.read_text())
    assert acquire and int(acquire[1])+int(acquire[2])==int(auth[1]), 'acquisition accounting mismatch'
    assert int(acquire[3])==(int(m[3]) if env.get('TENSEKAI_NATIVE_BATCH_RESET')=='1' else 0), 'reset path accounting mismatch'
    assert int(m[3])==int(m[1])+int(m[2]), 'not all leases were reset'
    physical=re.search(r'MYSQL_NATIVE_PHYSICAL leases=(\d+)',path.read_text())
    assert physical and int(physical[1])==(int(auth[1]) if env.get('TENSEKAI_NATIVE_PHYSICAL','1')=='1' else 0), 'physical transport accounting mismatch'
def isolation(get):
    assert get('/bad-password')=={'ok':True}
    assert get('/bad-user')=={'ok':True}
    assert get('/bad-schema')=={'ok':True}
    assert get('/persistent-refused')=={'ok':True}
    a=get('/mutate');b=get('/verify')
    assert a==b,'connection ID or session defaults changed'
    assert get('/metadata')=={'id':a['id'],'ok':True}
    large=get('/large');assert large=={'ok':True,'id':a['id'],'bytes':262144},large
def stress(get):
    with concurrent.futures.ThreadPoolExecutor(max_workers=32) as ex:
        results=list(ex.map(lambda i:get('/stress?token='+str(i)),range(800)))
    assert all(v['token']==str(i) for i,v in enumerate(results))
    assert len({v['id'] for v in results})<=4
run(1,isolation,signal.SIGINT)
run(4,stress,signal.SIGTERM)
print('MYSQL_NATIVE_PDO_OK normal PDO, actual HTTP request isolation, auth, physical reuse, 800 concurrent requests')
