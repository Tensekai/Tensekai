#!/usr/bin/env python3
"""Actual Laravel/Symfony stateless HTTP adapter gate. Never benchmark a recycled world."""
import concurrent.futures,http.client,json,os,pathlib,re,signal,socket,subprocess,sys,tempfile,time
sys.path.insert(0,str(pathlib.Path(__file__).resolve().parents[1]/'isekai-memory'))
from core_default_test import default_environment, assert_default
from service_metrics import snapshot as proc_snapshot,delta as proc_delta
binary=str(pathlib.Path(sys.argv[1]).resolve())
php=str(pathlib.Path(sys.argv[2]).resolve())
app=pathlib.Path(sys.argv[3]).resolve()
suite=json.loads(pathlib.Path(sys.argv[4]).read_text())
framework=sys.argv[5]
output=pathlib.Path(sys.argv[6]).resolve();output.mkdir(parents=True,exist_ok=True)
assert framework in ('laravel','symfony')
tracing='--tracing' in sys.argv[7:]
profile='--profile' in sys.argv[7:]
adaptive='--adaptive' in sys.argv[7:]
prewarm='--prewarm' in sys.argv[7:]
assert not prewarm or adaptive
cache_enabled='--cache' in sys.argv[7:]
sync_only='--sync' in sys.argv[7:]
benchmark='--benchmark' in sys.argv[7:]
focused='--focused' in sys.argv[7:]
legacy='--legacy' in sys.argv[7:]
native_warm='--native-warm' in sys.argv[7:]
single='--single' in sys.argv[7:]
direct='--direct' in sys.argv[7:]
neutral='--neutral' in sys.argv[7:]
dispatcher='--dispatcher' in sys.argv[7:]
restore_plan='--restore-plan' in sys.argv[7:]
deferred='--deferred-cleanup' in sys.argv[7:]
assert not deferred or (sync_only and prewarm and benchmark)
adapter_profile='--adapter-profile' in sys.argv[7:]
assert not dispatcher or (neutral and framework=='symfony')
assert not set(sys.argv[7:])-{'--tracing','--profile','--adaptive','--cache','--sync','--benchmark','--prewarm','--legacy','--native-warm','--single','--direct','--neutral','--focused','--dispatcher','--adapter-profile','--restore-plan','--deferred-cleanup'}
assert not (legacy and native_warm) and not ((legacy or native_warm) and (adaptive or prewarm or sync_only or cache_enabled or single or profile))
assert not single or (adaptive and prewarm)
assert not (profile and benchmark) and (not (profile or adaptive or cache_enabled or sync_only or benchmark) or tracing)
with tempfile.TemporaryDirectory(prefix='isekai-real-framework-') as td:
    root=pathlib.Path(td)
    ini=root/'php.ini'
    ini.write_text('max_execution_time=0\nmax_input_time=-1\nopcache.enable=0\nopcache.enable_cli=0\nvariables_order=GPCS\nsession.use_only_cookies=1\nsession.use_trans_sid=0\nsession.auto_start=0\ndisplay_errors=0\nlog_errors=1\n')
    if tracing:
        ini.write_text(ini.read_text().replace('opcache.enable=0','opcache.enable=1').replace('opcache.enable_cli=0','opcache.enable_cli=1')+'opcache.validate_timestamps=0\nopcache.file_update_protection=0\nopcache.force_restart_timeout=0\nopcache.protect_memory=0\nopcache.memory_consumption=128\nopcache.jit=tracing\nopcache.jit_buffer_size=128M\n')
    env=dict(os.environ,**suite['environment'])
    env.update(suite['warm_env'])
    env.update(SAKER_COMPARE_CALLBACK='1',USE_ZEND_ALLOC='1',PHP_INI_SCAN_DIR='')
    # Generate immutable metadata before starting the deployment watcher.
    if framework=='laravel':
        cache=root/'manifest';cache.mkdir()
        env.update(APP_RUNNING_IN_CONSOLE='false',APP_PACKAGES_CACHE=str(cache/'packages.php'),APP_SERVICES_CACHE=str(cache/'services.php'))
        code=r"""require 'vendor/autoload.php'; $app=require 'bootstrap/app.php';
$app->instance('request',\Illuminate\Http\Request::create('/')); $app->make(\Illuminate\Contracts\Http\Kernel::class)->bootstrap();"""
        subprocess.run([php,'-c',str(ini),'-r',code],cwd=app,env=env,check=True,timeout=60)
        for f in cache.iterdir():f.chmod(0o444)
        assert (cache/'packages.php').is_file() and (cache/'services.php').is_file()
    else:
        code=r"""require 'vendor/autoload.php';require 'Kernel.php';$kernel=new FixtureKernel('preflight');$kernel->boot();$kernel->getContainer()->get('router')->getMatcher();$kernel->shutdown();"""
        subprocess.run([php,'-c',str(ini),'-r',code],cwd=app,env=env,check=True,timeout=60)
        if dispatcher:
            # Controlled CI fixture only: inspect its declared listener IDs
            # without calling a listener or constructing listener services.
            # Real apps must explicitly review their own allowlist.
            inventory=r"""require 'vendor/autoload.php';require 'Kernel.php';$k=new FixtureKernel('preflight');$k->boot();
$d=$k->getContainer()->get('event_dispatcher');
if(get_class($d)!==\Symfony\Component\EventDispatcher\CompiledEventDispatcher::class)exit(2);
$ids=(static function($d){$ids=[];foreach($d->listeners as $priorities)foreach($priorities as $listeners)foreach($listeners as [$id,$method])$ids[$id]=true;return array_keys($ids);})->bindTo(null,get_class($d))($d);
echo json_encode($ids,JSON_THROW_ON_ERROR);$k->shutdown();"""
            ids=json.loads(subprocess.check_output([php,'-c',str(ini),'-r',inventory],cwd=app,env=env,text=True,timeout=60))
            assert ids and all(isinstance(x,str) and x and ',' not in x for x in ids),ids
            # Only known neutral fixture services; do not construct signature
            # or serialization services or arbitrary application listeners.
            approved={'validate_request_listener','locale_listener','router_listener','response_listener','kernel.controller_attributes_listener'}
            ids=[i for i in ids if i in approved]
            assert ids,ids
            env['ISEKAI_SYMFONY_LISTENER_ALLOWLIST']=','.join(ids)
            print('ISEKAI_FIXTURE_LISTENER_ALLOWLIST',json.dumps(ids),flush=True)
    for mode in (('warm',) if legacy or native_warm else ('fixed32',) if tracing else ('classic','warm','fixed32')):
        e=dict(env)
        if native_warm:e['ISEKAI_NATIVE_WARM']='1'
        if direct:e['ISEKAI_NATIVE_HTTP_DIRECT']='1'
        if neutral:e['ISEKAI_SYMFONY_NEUTRAL_SERVICES']='1'
        if dispatcher:e['ISEKAI_SYMFONY_PREWARM_DISPATCHER']='1'
        if adapter_profile:e['ISEKAI_ADAPTER_PHASE_PROFILE']='1'
        if restore_plan:e['ISEKAI_RESTORE_PLAN']='1'
        if deferred:e['ISEKAI_DEFERRED_CLEANUP']='1'
        if mode=='fixed32':
            e['SAKER_EXPERIMENTAL_FIXED32']='1'
            e['SAKER_TRACE_WARM_SHUTDOWN']='1'
            if tracing:e['SAKER_EXPERIMENTAL_FIXED32_ACCELERATOR']='1'
            if profile:e['SAKER_ISEKAI_PHASE_PROFILE']='1'
            if adaptive:e['SAKER_ISEKAI_ADAPTIVE']='1'
            if cache_enabled:e['SAKER_ISEKAI_CACHE']='1'
            if sync_only:e['SAKER_ISEKAI_SYNC_ONLY']='1'
        else:e.pop('SAKER_EXPERIMENTAL_FIXED32',None)
        default=default_environment(e) if mode=='fixed32' else False
        with socket.socket() as s:
            s.bind(('127.0.0.1',0));port=s.getsockname()[1]
        cfg=root/(mode+'.toml')
        owners=4 if benchmark else 1
        capacity=1 if single else 32
        cfg.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads={owners}\nmax_inflight={owners*capacity}\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\npersistent={str(mode!="classic").lower()}\n')
        if prewarm:cfg.write_text(cfg.read_text()+f'[php.isekai]\ncount={capacity}\n')
        log=output/(mode+'.log')
        with log.open('w+') as out:
            cpus=','.join(map(str,sorted(os.sched_getaffinity(0))[:4]))
            command=(['taskset','-c',cpus] if benchmark else [])+[binary,'--config',str(cfg)]
            p=subprocess.Popen(command,env=e,stdout=out,stderr=subprocess.STDOUT)
            def call(case):
                c=http.client.HTTPConnection('127.0.0.1',port,timeout=30)
                try:
                    c.request(case.get('method','GET'),case['path'],case.get('body'),case.get('headers',{}))
                    r=c.getresponse();body=r.read()
                    assert r.status==200,(framework,mode,r.status,body[:400],log.read_text()[-12000:])
                    row=json.loads(body)
                    for k,v in case['expected_json'].items():assert row.get(k)==v,(mode,k,v,row)
                    assert isinstance(row['boot'],str) and isinstance(row['autoload'],str),row
                    if framework=='symfony':assert bool(r.getheader('Set-Cookie'))==(case['expected_json']['identity'] is not None),row
                    return row
                finally:c.close()
            try:
                deadline=time.monotonic()+30
                while 'PHrunner listening on' not in log.read_text():
                    assert p.poll() is None,log.read_text()
                    assert time.monotonic()<deadline,log.read_text()
                    time.sleep(.05)
                if prewarm:
                    startup_log=log.read_text()
                    assert startup_log.count('ISEKAI_PREWARM_SLOT_READY slot=')==owners*capacity,startup_log[-12000:]
                    assert startup_log.count('ISEKAI_PREWARM_READY owner=')==owners
                # Alternate distinct users and clean requests, then revisit all
                # worlds. A 200 obtained by recycling is not persistent reuse.
                cases=suite['probes']
                rows=[call(cases[i%len(cases)]) for i in range(96)]
                boots={r['boot'] for r in rows}
                autos={r['autoload'] for r in rows}
                hot_default=default and os.environ.get('ISEKAI_HOT_DEFAULT_GATE')=='1'
                if hot_default:assert 'ISEKAI_ADAPTIVE_READY' in log.read_text()
                expected=96 if mode=='classic' else 32 if deferred else 1 if mode=='warm' or adaptive or hot_default else 32
                valid=(1<=len(boots)==len(autos)<=owners*expected) if benchmark else len(boots)==len(autos)==expected
                if not valid:
                    diagnostics=list(dict.fromkeys(line for line in log.read_text().splitlines() if line.startswith('SAKER_NATIVE_')))
                    print('ISEKAI_FRAMEWORK_DIAGNOSTICS',framework,mode,flush=True)
                    for line in diagnostics:print(line,flush=True)
                assert valid,(mode,len(boots),len(autos),log.read_text()[-12000:])
                if mode!='classic' and not benchmark:
                    assert {r['boot'] for r in rows[-32:]}==boots
                if mode=='fixed32':
                    # Concurrent distinct HTTP identities; normal sync routing.
                    with concurrent.futures.ThreadPoolExecutor(max_workers=min(16,owners*capacity)) as pool:
                        more=list(pool.map(call,[cases[i%len(cases)] for i in range(64)]))
                    if benchmark:
                        boots.update(r['boot'] for r in more);autos.update(r['autoload'] for r in more)
                        assert len(boots)==len(autos)<=owners*expected
                    else:
                        assert {r['boot'] for r in more}<=boots
                        assert {r['autoload'] for r in more}<=autos
                if tracing:
                    def endpoint(path):
                        c=http.client.HTTPConnection('127.0.0.1',port,timeout=30)
                        try:
                            c.request('GET',path)
                            r=c.getresponse();body=r.read()
                            assert r.status==200,(path,r.status,body[:400])
                            return body
                        finally:c.close()
                    status=json.loads(endpoint('/__jit'))
                    assert status['opcache'] and status['jit']['on'] and status['jit']['kind']==5,status
                    for workload in suite['workloads']:
                        assert endpoint(workload['path']).decode()==workload['expected']
                    observed={call(cases[i%len(cases)])['boot'] for i in range(64)}
                    if benchmark:
                        boots.update(observed);assert len(boots)<=owners*expected
                    else:assert observed<=boots
                    if adapter_profile:
                        import statistics
                        workload=suite['workloads'][0]
                        metrics=[]
                        for i in range(544):
                            c=http.client.HTTPConnection('127.0.0.1',port,timeout=30)
                            try:
                                c.request('GET',workload['path'])
                                r=c.getresponse();body=r.read()
                                assert r.status==200 and body.decode()==workload['expected']
                                phase=json.loads(r.getheader('X-Isekai-Phase'))
                                assert {'http_prepare','http_handle','http_response','http_restore','kernel_handle','kernel_terminate','kernel_reset'}<=set(phase),phase
                                if i>=32:metrics.append(phase)
                            finally:c.close()
                        report={k:{'mean_us':statistics.mean(x[k] for x in metrics)/1000,'median_us':statistics.median(x[k] for x in metrics)/1000} for k in metrics[0]}
                        (output/'adapter-profile.json').write_text(json.dumps(report,indent=2))
                        print('ISEKAI_ADAPTER_PHASE_PROFILE',framework,json.dumps(report),flush=True)
                        assert {call(cases[i%len(cases)])['boot'] for i in range(32)}<=boots
                    if benchmark:
                        # Direct host A/B (same CPU set for server and driver),
                        # exact validated bodies and error-free wrk output.
                        # Keep every candidate on the same fixture and binary.
                        workload=suite['workloads'][0]
                        lua=pathlib.Path(__file__).resolve().parents[2]/'benchmark-preflight/scripts/wrk.lua'
                        samples=[]
                        # Admission includes response lifetime; even C=capacity can
                        # race the previous response's final permit release.
                        # C1 is the only single-arm timed requirement here.
                        levels=(1,) if single else (1,64) if focused else (1,4,25,64,100)
                        repeats=int(os.environ.get('TENSEI_REPEATS','2'));seconds=int(os.environ.get('TENSEI_SECONDS','5'));order=int(os.environ.get('TENSEI_ORDER','0'))
                        assert 1<=repeats<=7 and 5<=seconds<=60
                        for repeat,concurrencies in enumerate(tuple(levels if (r+order)%2==0 else tuple(reversed(levels)) for r in range(repeats))):
                            for c in concurrencies:
                                def load(seconds,timed=False):
                                    before=proc_snapshot(p.pid) if timed else None
                                    allowed=sorted(os.sched_getaffinity(0))
                                    driver_cpus=','.join(map(str,allowed[4:8])) if os.environ.get('TENSEI_PAIRED')=='1' and len(allowed)>=8 else cpus
                                    cmd=['taskset','-c',driver_cpus,'wrk','-t'+str(min(c,4)),'-c'+str(c),'-d'+str(seconds)+'s','--timeout','10s','--latency','-s',str(lua),'http://127.0.0.1:'+str(port)+workload['path'],'--',workload.get('method','GET'),workload['expected']]
                                    raw=subprocess.check_output(cmd,text=True,timeout=seconds+35)
                                    m=re.search(r'BENCH_METRIC requests=(\d+) checked=(\d+) bad=(\d+) duration_us=(\d+) p50_us=(\d+) p95_us=(\d+) p99_us=(\d+)',raw)
                                    assert m and 'Socket errors:' not in raw and 'Non-2xx or 3xx responses:' not in raw,raw
                                    n,checked,bad,elapsed,p50,p95,p99=map(int,m.groups())
                                    assert n>0 and checked==n and bad==0 and elapsed>0,raw
                                    (output/f'wrk-{repeat}-{c}-{seconds}.txt').write_text(raw)
                                    row={'rps':n*1e6/elapsed,'p50_ms':p50/1000,'p95_ms':p95/1000,'p99_ms':p99/1000,'requests':n,'duration_us':elapsed}
                                    if timed:row.update(proc_delta(before,proc_snapshot(p.pid),n))
                                    return row
                                load(3)
                                cpu_before=time.monotonic()
                                row=load(seconds,True)
                                row.update(concurrency=c,repeat=repeat,variant=output.name,adaptive=adaptive,prewarm=prewarm,cache=cache_enabled,sync=sync_only,legacy=legacy,native_warm=native_warm,single=single,direct=direct,neutral=neutral,dispatcher=dispatcher,restore_plan=restore_plan,deferred_cleanup=deferred,wall_s=time.monotonic()-cpu_before)
                                samples.append(row)
                                print('ISEKAI_OPTIMIZED_SAMPLE',framework,json.dumps(row),flush=True)
                                (output/'samples.json').write_text(json.dumps(samples,indent=2))
                                assert endpoint(workload['path']).decode()==workload['expected']
                        assert len(samples)==repeats*len(levels)
                    if profile:
                        workload=suite['workloads'][0]
                        def sample(_):
                            assert endpoint(workload['path']).decode()==workload['expected']
                        with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
                            list(pool.map(sample,range(4096)))
                        assert {call(cases[i%len(cases)])['boot'] for i in range(64)}<=boots
                    print('ISEKAI_FRAMEWORK_TRACING_OK',framework,json.dumps(status),flush=True)
                if restore_plan:assert 'ISEKAI_RESTORE_PLAN_ENABLED' in log.read_text()
                if default:assert_default(log.read_text())
                assert 'SAKER_NATIVE_RECYCLE' not in log.read_text() if mode=='fixed32' else True
                print('ISEKAI_FRAMEWORK_GATE_OK',framework,mode,'boots='+str(len(boots)),flush=True)
                (output/(mode+'.json')).write_text(json.dumps({'framework':framework,'mode':mode,'boots':len(boots),'rows':rows},indent=2))
            finally:
                if p.poll() is None:p.send_signal(signal.SIGTERM)
                try:p.wait(timeout=30)
                except subprocess.TimeoutExpired:p.kill();p.wait()
            if p.returncode!=0:
                print('ISEKAI_FRAMEWORK_SHUTDOWN_FAILED',framework,mode,p.returncode,flush=True)
                for line in log.read_text().splitlines()[-35:]:print(line,flush=True)
            assert p.returncode==0,(mode,p.returncode,log.read_text()[-12000:])

            if benchmark:
                # Routine 10k rotation is expected during throughput load.
                # Unexpected recycle or rejection invalidates all samples.
                content=log.read_text()
                assert 'SAKER_NATIVE_REQUEST_REJECTED' not in content and 'SAKER_NATIVE_RECYCLE' not in content
                if mode=='fixed32':assert 'ISEKAI_WARM_FIXED32_DRAINED' in content
                if deferred:
                    stats=re.findall(r'ISEKAI_DEFERRED_CLEANUP_DRAINED owner=(\d+) deferred=(\d+) cleaned=(\d+) pressure=(\d+) peak_dirty=(\d+)',content)
                    assert len(stats)==owners and sum(int(s[1]) for s in stats)>0 and all(s[1]==s[2] and int(s[4])<=capacity for s in stats),stats
                    print('ISEKAI_DEFERRED_CLEANUP_STATS',framework,json.dumps(stats),flush=True)
                print('ISEKAI_OPTIMIZED_BENCH_OK',framework,output.name,flush=True)
            if profile:
                phases={}
                for name,calls,ns in re.findall(r'ISEKAI_PHASE_PROFILE phase=(\w+) calls=(\d+) ns=(\d+)',log.read_text()):
                    assert name not in phases,name
                    phases[name]={'calls':int(calls),'total_ns':int(ns),'mean_us':int(ns)/int(calls)/1000}
                required={'select','bootstrap','prepare','dispatch','cleanup','runtime','globals','restore','object_check','static_check','function_check','object_apply','static_apply','function_apply','survivors','weakmap_recheck','finalize','root'}
                assert required<=set(phases) and all(phases[k]['calls']>=4096 for k in required),phases
                assert 'SAKER_NATIVE_RECYCLE' not in log.read_text()
                (output/'phase-profile.json').write_text(json.dumps(phases,indent=2))
                print('ISEKAI_FRAMEWORK_PHASE_PROFILE',framework,json.dumps(phases),flush=True)
