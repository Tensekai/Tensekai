#!/usr/bin/env python3
"""Same-binary, same-one-owner comparison; isolate scheduler effect from worker count."""
import json,os,pathlib,re,signal,socket,statistics,subprocess,sys,tempfile,time,uuid
root=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(root/'experiments/isekai-memory'))
from service_metrics import snapshot,delta
binary=pathlib.Path(sys.argv[1]).resolve(strict=True);driver=sys.argv[2];out=pathlib.Path(sys.argv[3]).resolve()
out.mkdir(parents=True,exist_ok=True)
assert driver in ('mysql','pgsql')
engine='MYSQL' if driver=='mysql' else 'PG';prefix=f'PHRUNNER_{engine}_POOL_1_'
base=dict(os.environ,PLAIN_DB=driver,TENSEKAI_CI_PROBE_OWNER='1',TENSEI_RESET_MODE='tracked-verified',
    TENSEI_TRACKED_EPOCH='128',TENSEI_NATIVE_PREFIX='all',TENSEI_SCAN_VEC='128',TENSEI_MAP_COPY='block256',
    TENSEI_MM_SPLIT='0',TENSEI_MM_EXACT='0',TENSEI_MM_CENSUS='0',TENSEI_PHASE_TELEMETRY='0',
    PHP_INI_SCAN_DIR='',USE_ZEND_ALLOC='1',PHRUNNER_DB_POOL_MAX_TOTAL='8')
base.pop('TENSEKAI_PROBE_FIBER_SLOTS',None);base.pop('TENSEKAI_PROBE_SCHEDULER_TRACE',None)
base.update({f'PHRUNNER_{engine}_POOL_COUNT':'1',prefix+'NAME':'plain',prefix+'MAX':'8',prefix+'KEEPALIVE_SECONDS':'0'})
if driver=='mysql':
    key=subprocess.check_output(['docker','exec','tensekai-plain-db','cat','/var/lib/mysql/public_key.pem'],text=True).replace(chr(0),'').strip()
    assert re.fullmatch(r'-----BEGIN PUBLIC KEY-----\s+[A-Za-z0-9+/=\s]+?\s+-----END PUBLIC KEY-----',key)
    base.update({prefix+'UPSTREAM':'127.0.0.1:13306',prefix+'USER':'tensekai',prefix+'DB':'tensekai',prefix+'PASSWORD':'tensekai-ci-only',prefix+'RSA_PUBLIC_KEY':key})
    sql=['docker','exec','-i','tensekai-plain-db','mysql','-utensekai','-ptensekai-ci-only','tensekai','-N']
    durability='SELECT CONCAT(@@GLOBAL.innodb_flush_log_at_trx_commit,\'/\',@@GLOBAL.sync_binlog);'
    expected_durability='1/1'
else:
    base[prefix+'DSN']='host=127.0.0.1 port=15432 dbname=tensekai sslmode=disable client_encoding=UTF8 connect_timeout=3 user=tensekai password=tensekai-ci-only'
    sql=['docker','exec','-i','-e','PGPASSWORD=tensekai-ci-only','tensekai-plain-db','psql','-h','127.0.0.1','-p','15432','-v','ON_ERROR_STOP=1','-U','tensekai','-d','tensekai','-At']
    durability="SELECT current_setting('fsync')||'/'||current_setting('synchronous_commit')||'/'||current_setting('full_page_writes');"
    expected_durability='on/on/on'
def query(q):return subprocess.check_output(sql,input=q+'\n',text=True).strip()
assert query(durability)==expected_durability
def user(i):return dict(id=i,name=f'user{i:05d}',email=f'user{i:05d}@example.test')
cases=[
    ('zero-sql','GET','/probe',dict(identity=None,scope=None,cookie=None,header=None,boot=None,autoload=None)),
    ('get-pdo','GET','/__sandbox/pdo',dict(connected=True)),
    ('select-one','GET','/__sandbox/select-one',dict(value=1)),
    ('user','GET','/__sandbox/user?id=123',user(123)),
    ('search','GET','/__sandbox/search?search=user01',dict(users=[user(i) for i in range(1000,1010)])),
    ('crud','POST','/__sandbox/crud',dict(ok=True,rolled_back=False)),
]
# Pin the one PHP owner and gateway together to the same fixed service CPU set; leave a separate load CPU if possible.
cpus=sorted(os.sched_getaffinity(0));server=','.join(map(str,cpus[:max(1,len(cpus)//2)]));client=','.join(map(str,cpus[max(1,len(cpus)//2):] or cpus))
print('DB_CPU_AFFINITY',server,client,'shared',bool(set(server.split(','))&set(client.split(','))),flush=True)
samples=[]
with tempfile.TemporaryDirectory() as temp:
    td=pathlib.Path(temp);app=td/'app';(app/'public').mkdir(parents=True)
    (app/'public/index.php').write_text('<?php throw new RuntimeException("unexpected Classic dispatch");')
    (app/'.phrunner-generation').write_text('1\n')
    base.update(TENSEI_APP=str(app),TENSEI_BOOTSTRAP=str(root/'experiments/isekai-memory/plain-php.php'))
    ini=td/'php.ini'
    ini.write_text('precision=14\nmax_execution_time=0\nmax_input_time=-1\nopcache.enable=1\nopcache.enable_cli=1\nopcache.validate_timestamps=0\nopcache.file_update_protection=0\nopcache.memory_consumption=128\nopcache.jit=tracing\nopcache.jit_buffer_size=128M\nrealpath_cache_size=4M\nrealpath_cache_ttl=120\nsession.auto_start=0\nvariables_order=GPCS\ndisplay_errors=0\nlog_errors=1\n')
    for rep in range(3):
        for width in ((1,2,4) if rep%2==0 else (4,2,1)):
            assert query('SELECT COUNT(*) FROM bench_writes;')=='0'
            query('DELETE FROM bench_audit;')
            with socket.socket() as s:s.bind(('127.0.0.1',0));port=s.getsockname()[1]
            conf=td/'server.toml';conf.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=1\nmax_inflight=128\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\npersistent=true\n')
            env=dict(base)
            if width>1:env['TENSEKAI_PROBE_FIBER_SLOTS']=str(width)
            log=out/f'scheduler-{rep}-{width}.log'
            with log.open('w') as stream:
                p=subprocess.Popen(['taskset','-c',server,str(binary),'--config',str(conf)],cwd=app,env=env,stdout=stream,stderr=subprocess.STDOUT)
                try:
                    until=time.monotonic()+120
                    while 'PHrunner listening on' not in log.read_text():
                        assert p.poll() is None and time.monotonic()<until,log.read_text()[-8000:]
                        time.sleep(.1)
                    def live_snapshot():
                        try:return snapshot(p.pid)
                        except ProcessLookupError as exc:
                            raise RuntimeError(f'Probe exited: width={width}, status={p.poll()}\n{log.read_text()[-8000:]}') from exc
                    for name,method,route,expected in cases:
                        for c in ((1,64) if rep%2==0 else (64,1)):
                            def load(seconds):
                                raw=subprocess.check_output(['taskset','-c',client,'wrk','-t'+str(min(c,4)),'-c'+str(c),'-d'+str(seconds)+'s','--timeout','10s','--latency','-s',str(root/'tests/probe_scheduler_bench.lua'),f'http://127.0.0.1:{port}'+route,'--',method,json.dumps(expected,separators=(',',':')),uuid.uuid4().hex[:16]],text=True,timeout=seconds+35)
                                m=re.search(r'BENCH_METRIC requests=(\d+) checked=(\d+) bad=(\d+) duration_us=(\d+) p50_us=(\d+) p95_us=(\d+) p99_us=(\d+)',raw)
                                assert m and 'Socket errors:' not in raw and 'Non-2xx or 3xx responses:' not in raw,raw
                                n,checked,bad,d,p50,p95,p99=map(int,m.groups());assert n==checked and n>0 and bad==0,raw
                                return dict(requests=n,rps=n*1e6/d,p50_ms=p50/1000,p95_ms=p95/1000,p99_ms=p99/1000,errors=0)
                            load(2);before=live_snapshot();row=load(5);row.update(delta(before,live_snapshot(),row['requests']))
                            row.update(width=width,route=name,c=c,repeat=rep);samples.append(row);print('PROBE_SCHEDULER_BENCH_SAMPLE',json.dumps(row),flush=True)
                            (out/'samples.json').write_text(json.dumps(samples,indent=2))
                finally:
                    if p.poll() is None:p.send_signal(signal.SIGTERM)
                    try:p.wait(timeout=60)
                    except subprocess.TimeoutExpired:p.kill();p.wait();raise
            assert p.returncode==0
            data=log.read_text()
            marker='MYSQL_NATIVE_STATS' if driver=='mysql' else 'POSTGRES_LIBPQ_POOL_STATS'
            assert re.search(marker+r' created=\d+ reused=[1-9]\d* reset=[1-9]\d* .*?drained=true',data),data[-8000:]
            if width>1:
                m=re.search(r'TENSEKAI_PROBE_SCHEDULER_DRAINED.*?waits=(\d+).*?peak=(\d+)',data)
                assert m and int(m[1])>0 and int(m[2])>=2,data[-8000:]
            else:assert 'TENSEKAI_PROBE_SCHEDULER_DRAINED' not in data
            assert query('SELECT COUNT(*) FROM bench_writes;')=='0'
            assert int(query('SELECT COUNT(*) FROM bench_audit;'))>=sum(r['requests'] for r in samples if r['repeat']==rep and r['width']==width and r['route']=='crud')
            print('PROBE_SCHEDULER_DB_DRAIN',width,[l for l in data.splitlines() if marker in l or 'SCHEDULER_DRAINED' in l],flush=True)
summary=[]
for name,*_ in cases:
    for c in (1,64):
        for width in (1,2,4):
            rows=[r for r in samples if r['route']==name and r['c']==c and r['width']==width]
            summary.append(dict(route=name,c=c,width=width,**{k:statistics.median(r[k] for r in rows) for k in ('rps','p50_ms','p95_ms','p99_ms','cpu_us_per_response')},rps_min=min(r['rps'] for r in rows),rps_max=max(r['rps'] for r in rows)))
(out/'summary.json').write_text(json.dumps(summary,indent=2))
print('PROBE_SCHEDULER_BENCH_SUMMARY',json.dumps(summary),flush=True)
