#!/usr/bin/env python3
"""Paired original probe / complete HTTP gateway with the SAME native owner."""
import concurrent.futures, http.client, json, os, pathlib, signal, socket, statistics, subprocess, sys, tempfile, time, re
from collections import defaultdict
ROOT=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'engine/isekai-memory'))
from service_metrics import snapshot,delta
product,probe,php,app,suite,out=map(lambda x:pathlib.Path(x).resolve(),sys.argv[1:7])
frozen=pathlib.Path(sys.argv[7]).resolve() if len(sys.argv)>7 else None
training=os.getenv('TENSEKAI_PROBE_TRAIN')=='1'
verify_matrix=os.getenv('TENSEKAI_RESTORE_VERIFY_MATRIX')=='1' and not training
before_product=os.getenv('TENSEKAI_PAIRED_PRODUCT_CONTROL')
arms=['product'] if training else ['probe','product']+(['historic'] if frozen else [])+(['before-product'] if before_product else [])
product_arms={'product','before-product'}
checkpoint_compare=os.getenv('TENSEKAI_COMPARE_CHECKPOINTS')=='1' and not training
if checkpoint_compare:
    assert before_product
    arms=['before-product','product']
if verify_matrix:
    arms=['step-0','step-1','step-10']
    product_arms=set(arms)

def expected_verifications(owner,requests,step):
    # Independent construction of the evenly spaced slots in each block.
    if not requests:return 0
    if not step:return 1
    mask=(1<<64)-1
    def mix(x):
        x=(x+0x9e3779b97f4a7c15)&mask
        x=((x^(x>>30))*0xbf58476d1ce4e5b9)&mask
        x=((x^(x>>27))*0x94d049bb133111eb)&mask
        return x^(x>>31)
    seed=mix(0x7ef105ac^(owner<<32))
    def slots(block):
        offset=mix(seed^block)%1024
        return {(offset+(j*1024+step-1)//step)%1024 for j in range(step)}
    whole,tail=divmod(requests,1024)
    return whole*step+sum(slot<tail for slot in slots(whole))+(0 not in slots(0))


out.mkdir(parents=True,exist_ok=True)
suite=json.loads(suite.read_text())
framework='laravel' if 'TENSEKAI_FIXTURE_LOCAL_APP' in suite['warm_env'] else 'symfony'
assert framework=='laravel' or 'TENSEKAI_SYMFONY_LOCAL' in suite['warm_env']
cpus=sorted(os.sched_getaffinity(0))
server=','.join(map(str,cpus[:4]));driver=','.join(map(str,cpus[4:8] or cpus[:4]))
print('CPU_AFFINITY',server,driver,flush=True)
env=dict(os.environ,**suite['environment']);env.update(suite['warm_env'])
env.update(TENSEI_APP=str(app),TENSEI_BOOTSTRAP=str(ROOT/'engine/isekai-memory'/f'{framework}.php'),
           TENSEI_RESET_MODE='tracked-verified',TENSEI_TRACKED_EPOCH='128',PHP_INI_SCAN_DIR='',
           USE_ZEND_ALLOC='1',TENSEI_PHASE_TELEMETRY='0',TENSEI_NATIVE_PREFIX='all',
           TENSEI_SCAN_VEC='128',TENSEI_MAP_COPY='block256',TENSEI_NEUTRAL_BOOT='1',
           TENSEI_MM_SPLIT='0',TENSEI_MM_EXACT='0',TENSEI_MM_CENSUS='0')
# Gate and performance measurements are separate process lifetimes.
rows=[]
with tempfile.TemporaryDirectory() as td:
    td=pathlib.Path(td)
    ini=td/'php.ini'
    ini.write_text('max_execution_time=0\nmax_input_time=-1\nopcache.enable=1\nopcache.enable_cli=1\nopcache.validate_timestamps=0\nopcache.file_update_protection=0\nopcache.force_restart_timeout=0\nopcache.protect_memory=0\nopcache.memory_consumption=128\nopcache.jit=tracing\nopcache.jit_buffer_size=128M\nsession.auto_start=0\nvariables_order=GPCS\ndisplay_errors=0\nlog_errors=1\nrealpath_cache_size=4M\nrealpath_cache_ttl=120\n')
    module=os.environ.get("TENSEKAI_PGO_OPCACHE_PATH")
    if module:
        module_path=pathlib.Path(module)
        assert module_path.is_absolute() and module_path.is_file()
        target=ini
        target.write_text("zend_extension="+json.dumps(str(module_path))+"\n"+target.read_text())
    # Generate only neutral framework metadata before the Observer captures
    # the source generation. Both arms use those identical bytes; no exclusions.
    subprocess.run([str(php),'-c',str(ini),'-r',"require getenv('TENSEI_BOOTSTRAP');"],
                   cwd=app,env=env,check=True,timeout=90)
    if framework=='laravel':
        for name in ('packages.php','services.php'):
            assert (app/'bootstrap/cache'/name).is_file(),name
    for repeat in (range(1) if training else range(-1,3)):
        for arm in arms[repeat%len(arms):]+arms[:repeat%len(arms)]:
            if verify_matrix and repeat<0 and arm!='step-1':continue
            with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            conf=td/'server.toml'
            conf.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=4\nmax_inflight=128\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\npersistent=true\n')
            if verify_matrix:
                step=int(arm.removeprefix('step-'))
                with conf.open('a') as settings:
                    settings.write(f'restore_verify_interval=1024\nrestore_verify_step={step}\n')
            child=env.copy()
            child.update(TENSEI_RESET_MODE='tracked-verified' if repeat<0 else 'tracked',
                         TENSEI_PHASE_TELEMETRY='1' if repeat<0 else '0')
            if arm in product_arms:
                child['TENSEKAI_CI_PROBE_OWNER']='1'
                args=[str(product if arm=='product' or verify_matrix else pathlib.Path(before_product).resolve()),'--config',str(conf)]
            else:args=[str(frozen if arm=='historic' else probe),str(port),str(ini),'4']
            log=out/f'{repeat}-{arm}.log'
            with log.open('w') as stream:
                p=subprocess.Popen(['taskset','-c',server,*args],cwd=app,env=child,stdout=stream,stderr=subprocess.STDOUT)
                def call(case):
                    c=http.client.HTTPConnection('127.0.0.1',port,timeout=15)
                    try:
                        c.request(case.get('method','GET'),case['path'],case.get('body'),case.get('headers',{}))
                        r=c.getresponse();raw=r.read()
                        assert r.status==case.get('status',200),(arm,case['path'],r.status,raw[:200])
                        data=json.loads(raw)
                        if framework=='symfony' and case['path'].startswith('/probe') and 'identity' in case.get('expected_json',{}):
                            assert bool(r.getheader('Set-Cookie'))==(case['expected_json']['identity'] is not None),(case,r.getheaders())
                        for k,v in case.get('expected_json',{}).items():assert k in data and data[k]==v,(arm,k,data)
                        return r.getheader('x-tensei-owner'),data
                    finally:c.close()
                try:
                    until=time.monotonic()+100
                    marker='Tensekai listening on' if arm in product_arms else 'TENSEI_HTTP_READY'
                    while marker not in log.read_text():
                        assert p.poll() is None and time.monotonic()<until, log.read_text()[-8000:]
                        time.sleep(.1)
                    cases=suite['probes']
                    identities=defaultdict(set)
                    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
                        results=list(pool.map(call,[cases[i%len(cases)] for i in range(2048)]))
                    counts=defaultdict(int)
                    for owner,data in results:
                        assert owner in ('0','1','2','3')
                        identities[owner].add((data['boot'],data['autoload']))
                        counts[owner]+=1
                    assert len(identities)==4 and all(len(v)==1 for v in identities.values()),identities
                    assert len({next(iter(v)) for v in identities.values()})==4,identities
                    if repeat<0:
                        for batch in range(8):
                            if min(counts.values())>=3*128+2:break
                            with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
                                extra=list(pool.map(call,[cases[i%len(cases)] for i in range(512)]))
                            for owner,data in extra:
                                assert (data['boot'],data['autoload']) in identities[owner]
                                counts[owner]+=1
                        assert min(counts.values())>=3*128+2,counts
                    print('PRODUCT_PROBE_ISOLATION',arm,dict(counts),flush=True)
                    # Mutable bindings/config must not leak across requests.
                    for i in range(32):
                        token=f'identity-{i}' if i%2==0 else None
                        expected=(dict(previous_config=None,previous_binding=None,config=token,binding=token,scope=token,identity=token)
                                  if framework=='laravel' else dict(previous=None,identity=token,route='cold',kernel_binding=True))
                        call(dict(path='/__sandbox/cold',headers={'X-Fixture-Identity':token} if token else {},expected_json=expected))
                    for _ in range(16):
                        _,jit=call(dict(path='/__jit'))
                        assert jit['opcache'] and jit['jit']['on'] and jit['jit']['kind']==5,jit
                    work=suite['workloads'][0]
                    for c in (() if repeat<0 else (1,64) if repeat%2==0 else (64,1)):
                        def load(seconds):
                            raw=subprocess.check_output(['taskset','-c',driver,'wrk','-t'+str(min(c,4)),'-c'+str(c),'-d'+str(seconds)+'s','--timeout','10s','--latency','-s',str(ROOT/'benchmarks/wrk.lua'),f'http://127.0.0.1:{port}'+work['path'],'--','GET',work['expected']],text=True,timeout=seconds+35)
                            m=re.search(r'BENCH_METRIC requests=(\d+) checked=(\d+) bad=(\d+) duration_us=(\d+) p50_us=(\d+) p95_us=(\d+) p99_us=(\d+)',raw)
                            assert m and 'Socket errors:' not in raw and 'Non-2xx or 3xx responses:' not in raw,raw
                            n,checked,bad,d,p50,p95,p99=map(int,m.groups());assert n==checked and n>0 and bad==0
                            return dict(requests=n,rps=n*1e6/d,p50_ms=p50/1000,p95_ms=p95/1000,p99_ms=p99/1000,errors=0)
                        load(3);before=snapshot(p.pid);row=load(8);row.update(delta(before,snapshot(p.pid),row['requests']))
                        row.update(arm=arm,c=c,repeat=repeat);rows.append(row);print('PRODUCT_PROBE_PAIRED',json.dumps(row),flush=True)
                    for i in range(32):call(cases[i%len(cases)])
                finally:
                    if p.poll() is None:p.send_signal(signal.SIGTERM)
                    try:p.wait(timeout=60)
                    except subprocess.TimeoutExpired:p.kill();p.wait();raise
                    print(log.read_text()[-6000:],flush=True)
                assert p.returncode==0
                assert log.read_text().count('TENSEI_HTTP_OWNER_DRAINED')==4
                if arm in product_arms:assert 'TENSEKAI_PRODUCT_PROBE_DRAINED owners=4' in log.read_text()
                if verify_matrix:
                    proofs=re.findall(r'TENSEI_RESTORE_VERIFY owner=(\d+) interval=(\d+) step=(\d+) full_mode=(\d+) requests=(\d+) complete=(\d+) rearms=(\d+)',log.read_text())
                    assert len(proofs)==4 and {int(row[0]) for row in proofs}==set(range(4)),proofs
                    for owner,interval,configured,full,requests,complete,rearms in (map(int,row) for row in proofs):
                        assert interval==1024 and configured==step and full==int(repeat<0),proofs
                        assert requests>=128 and rearms==requests//128,proofs
                        expected=requests if full else expected_verifications(owner,requests,step)
                        assert complete==expected,(arm,owner,requests,complete,expected)

metrics=('rps','p50_ms','p95_ms','p99_ms','cpu_us_per_response')+ (('rss_kib','pss_kib') if verify_matrix or checkpoint_compare else ())
summary={arm:{str(c):{k:statistics.median(r[k] for r in rows if r['arm']==arm and r['c']==c) for k in metrics} for c in (1,64)} for arm in arms}
(out/'paired.json').write_text(json.dumps(dict(samples=rows,summary=summary,build_profiles={'probe':os.getenv('TENSEKAI_PAIRED_PROBE_PROFILE','matched O2, no PGO'),'product':os.getenv('TENSEKAI_PAIRED_PRODUCT_PROFILE','matched O2, no PGO'),'before-product':os.getenv('TENSEKAI_BEFORE_PRODUCT_PROFILE','pinned same original owner, O2 no PGO'),'historic':'frozen PHP/Rust PGO + ThinLTO'},cpu_affinity={'server':server,'driver':driver,'shared':bool(set(server.split(','))&set(driver.split(',')))}),indent=2))
print('PRODUCT_PROBE_SUMMARY',json.dumps(summary),flush=True)
