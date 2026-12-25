#!/usr/bin/env python3
"""Paired original probe / complete HTTP gateway with the SAME native owner."""
import concurrent.futures, http.client, json, os, pathlib, signal, socket, statistics, subprocess, sys, tempfile, time, re
from collections import defaultdict
ROOT=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'experiments/isekai-memory'))
from service_metrics import snapshot,delta
product,probe,php,app,suite,out=map(lambda x:pathlib.Path(x).resolve(),sys.argv[1:7])
frozen=pathlib.Path(sys.argv[7]).resolve() if len(sys.argv)>7 else None
training=os.getenv('TENSEKAI_PROBE_TRAIN')=='1'
paired_restore=os.getenv('TENSEKAI_PAIR_SEALED_RESTORE')=='1' and not training
before_product=os.getenv('TENSEKAI_PAIRED_PRODUCT_CONTROL')
arms=['product'] if training else ['probe','product']+(['historic'] if frozen else [])+(['before-product'] if before_product else [])
product_arms={'product','before-product'}
if paired_restore:
    arms=['original','sealed']
    product_arms=set(arms)

out.mkdir(parents=True,exist_ok=True)
suite=json.loads(suite.read_text())
framework='laravel' if 'SAKER_FIXTURE_LOCAL_APP' in suite['warm_env'] else 'symfony'
assert framework=='laravel' or 'SAKER_SYMFONY_LOCAL' in suite['warm_env']
cpus=sorted(os.sched_getaffinity(0))
server=','.join(map(str,cpus[:4]));driver=','.join(map(str,cpus[4:8] or cpus[:4]))
print('CPU_AFFINITY',server,driver,flush=True)
env=dict(os.environ,**suite['environment']);env.update(suite['warm_env'])
env.update(TENSEI_APP=str(app),TENSEI_BOOTSTRAP=str(ROOT/'experiments/isekai-memory'/f'{framework}.php'),
           TENSEI_RESET_MODE='tracked-verified',TENSEI_TRACKED_EPOCH='128',PHP_INI_SCAN_DIR='',
           USE_ZEND_ALLOC='1',TENSEI_PHASE_TELEMETRY='0',TENSEI_NATIVE_PREFIX='all',
           TENSEI_SCAN_VEC='128',TENSEI_MAP_COPY='block256',TENSEI_NEUTRAL_BOOT='1',
           TENSEI_MM_SPLIT='0',TENSEI_MM_EXACT='0',TENSEI_MM_CENSUS='0')
# Gate and performance measurements are separate process lifetimes.
rows=[]
failures={}
with tempfile.TemporaryDirectory() as td:
    td=pathlib.Path(td)
    ini=td/'php.ini'
    ini.write_text('max_execution_time=0\nmax_input_time=-1\nopcache.enable=1\nopcache.enable_cli=1\nopcache.validate_timestamps=0\nopcache.file_update_protection=0\nopcache.force_restart_timeout=0\nopcache.protect_memory=0\nopcache.memory_consumption=128\nopcache.jit=tracing\nopcache.jit_buffer_size=128M\nsession.auto_start=0\nvariables_order=GPCS\ndisplay_errors=0\nlog_errors=1\nrealpath_cache_size=4M\nrealpath_cache_ttl=120\n')
    # Generate only neutral framework metadata before the Observer captures
    # the source generation. Both arms use those identical bytes; no exclusions.
    subprocess.run([str(php),'-c',str(ini),'-r',"require getenv('TENSEI_BOOTSTRAP');"],
                   cwd=app,env=env,check=True,timeout=90)
    if framework=='laravel':
        for name in ('packages.php','services.php'):
            assert (app/'bootstrap/cache'/name).is_file(),name
    for repeat in (range(1) if training else range(-1,3)):
        for arm in arms[repeat%len(arms):]+arms[:repeat%len(arms)]:
            if paired_restore and arm in failures:continue
            try:
                with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
                conf=td/'server.toml'
                conf.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=4\nmax_inflight=128\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\npersistent=true\n')
                child=env.copy()
                child.update(TENSEI_RESET_MODE='tracked-verified' if repeat<0 else 'tracked',
                             TENSEI_PHASE_TELEMETRY='1' if repeat<0 else '0')
                if paired_restore:
                    child['TENSEI_RESET_MODE']='sealed-verified' if arm=='sealed' else 'tracked'
                if arm in product_arms:
                    child['TENSEKAI_CI_PROBE_OWNER']='1'
                    args=[str(product if arm=='product' or paired_restore else pathlib.Path(before_product).resolve()),'--config',str(conf)]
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
                        marker='PHrunner listening on' if arm in product_arms else 'TENSEI_HTTP_READY'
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
                                raw=subprocess.check_output(['taskset','-c',driver,'wrk','-t'+str(min(c,4)),'-c'+str(c),'-d'+str(seconds)+'s','--timeout','10s','--latency','-s',str(ROOT/'benchmark-preflight/scripts/wrk.lua'),f'http://127.0.0.1:{port}'+work['path'],'--','GET',work['expected']],text=True,timeout=seconds+35)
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
                    if paired_restore and arm=='sealed':
                        records=re.findall(r'TENSEI_SEALED_VERIFIED owner=(\d+) world=0 requests=(\d+) full_checks=(\d+) epoch=(\d+)',log.read_text())
                        drains=re.findall(r'TENSEI_HTTP_OWNER_DRAINED requests=(\d+)',log.read_text())
                        assert len(records)==4 and len(drains)==4 and {int(o) for o,_,_,_ in records}==set(range(4)),records
                        assert sorted(int(n) for _,n,_,_ in records)==sorted(map(int,drains)),(records,drains)
                        assert all(int(n)>=384 and int(k)==int(n)//128 and int(f)==int(n)//128+1 for _,n,f,k in records),records
            except Exception as exc:
                if not paired_restore:raise
                failures[arm]=str(exc)
                print('SEALED_PAIR_FAILURE',arm,str(exc),flush=True)

summary={arm:{str(c):{k:statistics.median(r[k] for r in rows if r['arm']==arm and r['c']==c)
                       for k in ('rps','p50_ms','p95_ms','p99_ms','cpu_us_per_response','rss_kib','pss_kib')}
              for c in (1,64) if any(r['arm']==arm and r['c']==c for r in rows)}
         for arm in arms}

(out/'paired.json').write_text(json.dumps(dict(samples=rows,summary=summary,failures=failures,build_profiles={'probe':os.getenv('TENSEKAI_PAIRED_PROBE_PROFILE','matched O2, no PGO'),'product':os.getenv('TENSEKAI_PAIRED_PRODUCT_PROFILE','matched O2, no PGO'),'before-product':'pinned same original owner, O2 no PGO','historic':'frozen PHP/Rust PGO + ThinLTO'},cpu_affinity={'server':server,'driver':driver,'shared':bool(set(server.split(','))&set(driver.split(',')))}),indent=2))
print('PRODUCT_PROBE_SUMMARY',json.dumps(summary),flush=True)

if paired_restore:
    assert not failures,failures
    ratios={str(c):{'rps_ratio':summary['sealed'][str(c)]['rps']/summary['original'][str(c)]['rps'],
                    'cpu_ratio':summary['sealed'][str(c)]['cpu_us_per_response']/summary['original'][str(c)]['cpu_us_per_response'],
                    'p99_ratio':summary['sealed'][str(c)]['p99_ms']/summary['original'][str(c)]['p99_ms']}
            for c in (1,64)}
    (out/'sealed-ratios.json').write_text(json.dumps(ratios,indent=2))
    print('SEALED_MATCHED_RATIOS',json.dumps(ratios),flush=True)
    # Require comparable throughput and tail latency before a later integration.
    assert ratios['64']['rps_ratio']>=0.95 and ratios['64']['p99_ratio']<=1.10,ratios
