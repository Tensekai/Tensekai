#!/usr/bin/env python3
"""Measure native pool on/off in the same process configuration and runner."""
import json,os,pathlib,re,signal,socket,statistics,subprocess,sys,tempfile,time
root=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/'experiments/isekai-memory'))
from service_metrics import snapshot,delta
binary=pathlib.Path(sys.argv[1]).resolve();driver=sys.argv[2];out=pathlib.Path(sys.argv[3]).resolve()
assert driver in ('mysql','pgsql')
engine='MYSQL' if driver=='mysql' else 'PG';prefix=f'PHRUNNER_{engine}_POOL_1_'
base=dict(os.environ,PLAIN_DB=driver,TENSEKAI_CI_PROBE_OWNER='1',TENSEI_RESET_MODE='tracked',TENSEI_TRACKED_EPOCH='128',TENSEI_NATIVE_PREFIX='all',TENSEI_SCAN_VEC='128',TENSEI_MAP_COPY='block256',TENSEI_PHASE_TELEMETRY='0',PHP_INI_SCAN_DIR='',USE_ZEND_ALLOC='1')
pool=dict(PHRUNNER_DB_POOL_MAX_TOTAL='8')
pool.update({f'PHRUNNER_{engine}_POOL_COUNT':'1',prefix+'NAME':'plain',prefix+'MAX':'8',prefix+'KEEPALIVE_SECONDS':'0'})
if driver=='mysql':
    key=subprocess.check_output(['docker','exec','tensekai-plain-db','cat','/var/lib/mysql/public_key.pem'],text=True).replace('\x00','').strip()
    assert re.fullmatch(r'-----BEGIN PUBLIC KEY-----\s+[A-Za-z0-9+/=\s]+?\s+-----END PUBLIC KEY-----',key), 'invalid MySQL fixture public key'
    pool.update({prefix+'UPSTREAM':'127.0.0.1:13306',prefix+'USER':'tensekai',prefix+'DB':'tensekai',prefix+'PASSWORD':'tensekai-ci-only',prefix+'RSA_PUBLIC_KEY':key})
else:
    pool[prefix+'DSN']='host=127.0.0.1 port=15432 dbname=tensekai sslmode=disable client_encoding=UTF8 connect_timeout=3 user=tensekai password=tensekai-ci-only'
def user(i):return dict(id=i,name=f'user{i:05d}',email=f'user{i:05d}@example.test')
cases={'/probe':dict(identity=None,scope=None,cookie=None,header=None,boot=None,autoload=None),
       '/__sandbox/pdo':dict(connected=True),'/__sandbox/select-one':dict(value=1),
       '/__sandbox/user?id=123':user(123),'/__sandbox/search?search=user01':dict(users=[user(i) for i in range(1000,1010)])}
cpus=sorted(os.sched_getaffinity(0));server=','.join(map(str,cpus[:4]));client=','.join(map(str,cpus[4:8] or cpus[:4]))
print('DB_CPU_AFFINITY',server,client,'shared',bool(set(server.split(','))&set(client.split(','))),flush=True)
samples=[]
with tempfile.TemporaryDirectory() as temp:
    td=pathlib.Path(temp);app=td/'app';(app/'public').mkdir(parents=True)
    (app/'public/index.php').write_text('<?php throw new RuntimeException("unexpected stock entrypoint");')
    (app/'.phrunner-generation').write_text('1\n')
    base.update(TENSEI_APP=str(app),TENSEI_BOOTSTRAP=str(root/'experiments/isekai-memory/plain-php.php'))
    ini=td/'php.ini'
    ini.write_text('precision=14\nmax_execution_time=0\nmax_input_time=-1\nopcache.enable=1\nopcache.enable_cli=1\nopcache.validate_timestamps=0\nopcache.file_update_protection=0\nopcache.memory_consumption=128\nopcache.jit=tracing\nopcache.jit_buffer_size=128M\nrealpath_cache_size=4M\nrealpath_cache_ttl=120\nsession.auto_start=0\nvariables_order=GPCS\ndisplay_errors=0\nlog_errors=1\n')
    for rep in range(3):
        for arm in (('direct','pool') if rep%2==0 else ('pool','direct')):
            with socket.socket() as s:s.bind(('127.0.0.1',0));port=s.getsockname()[1]
            conf=td/'server.toml';conf.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=4\nmax_inflight=128\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\npersistent=true\n')
            log=out/f'bench-{rep}-{arm}.log'
            with log.open('w') as stream:
                p=subprocess.Popen(['taskset','-c',server,str(binary),'--config',str(conf)],cwd=app,env=dict(base,**(pool if arm=='pool' else {})),stdout=stream,stderr=subprocess.STDOUT)
                try:
                    until=time.monotonic()+100
                    while 'PHrunner listening on' not in log.read_text():
                        assert p.poll() is None and time.monotonic()<until,log.read_text()[-8000:]
                        time.sleep(.1)
                    for route,expected in cases.items():
                        for c in ((1,64) if rep%2==0 else (64,1)):
                            def load(seconds):
                                raw=subprocess.check_output(['taskset','-c',client,'wrk','-t'+str(min(c,4)),'-c'+str(c),'-d'+str(seconds)+'s','--timeout','10s','--latency','-s',str(root/'benchmark-preflight/scripts/wrk.lua'),f'http://127.0.0.1:{port}'+route,'--','GET',json.dumps(expected,separators=(',',':'))],text=True,timeout=seconds+30)
                                m=re.search(r'BENCH_METRIC requests=(\d+) checked=(\d+) bad=(\d+) duration_us=(\d+) p50_us=(\d+) p95_us=(\d+) p99_us=(\d+)',raw)
                                assert m and 'Socket errors:' not in raw and 'Non-2xx or 3xx responses:' not in raw,raw
                                n,checked,bad,d,p50,p95,p99=map(int,m.groups());assert n==checked and n>0 and bad==0,raw
                                return dict(requests=n,rps=n*1e6/d,p50_ms=p50/1000,p95_ms=p95/1000,p99_ms=p99/1000,errors=0)
                            load(2);before=snapshot(p.pid);row=load(5);row.update(delta(before,snapshot(p.pid),row['requests']))
                            row.update(arm=arm,route=route,c=c,repeat=rep);samples.append(row);print('PRODUCT_DB_PAIRED',json.dumps(row),flush=True)
                            (out/'db-paired-samples.json').write_text(json.dumps(samples,indent=2))
                finally:
                    if p.poll() is None:p.send_signal(signal.SIGTERM)
                    try:p.wait(timeout=60)
                    except subprocess.TimeoutExpired:p.kill();p.wait();raise
                    print(log.read_text()[-6000:],flush=True)
            assert p.returncode==0 and log.read_text().count('TENSEI_HTTP_OWNER_DRAINED')==4
            marker='MYSQL_NATIVE_STATS' if driver=='mysql' else 'POSTGRES_LIBPQ_POOL_STATS'
            if arm=='pool':assert re.search(marker+r' created=\d+ reused=[1-9]\d* reset=[1-9]\d* .*?drained=true',log.read_text()),log.read_text()[-8000:]
            else:assert marker not in log.read_text()
summary=[]
for route in cases:
    for c in (1,64):
        for arm in ('direct','pool'):
            rows=[r for r in samples if r['route']==route and r['c']==c and r['arm']==arm]
            summary.append(dict(route=route,c=c,arm=arm,**{k:statistics.median(r[k] for r in rows) for k in ('rps','p50_ms','p95_ms','p99_ms','cpu_us_per_response')},rps_min=min(r['rps'] for r in rows),rps_max=max(r['rps'] for r in rows)))
(out/'db-paired-summary.json').write_text(json.dumps(summary,indent=2))
print('PRODUCT_DB_PAIRED_SUMMARY',json.dumps(summary),flush=True)
