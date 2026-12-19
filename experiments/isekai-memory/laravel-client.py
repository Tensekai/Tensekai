#!/usr/bin/env python3
"""Real Laravel identity gate followed by exact wrk response checks."""
import concurrent.futures,http.client,json,os,pathlib,re,signal,socket,subprocess,sys,tempfile,time
from window_metrics import parse_windows
binary,php,app,suite_path,output=sys.argv[1:]
binary,php,app=map(lambda x:str(pathlib.Path(x).resolve()),(binary,php,app))
suite=json.loads(pathlib.Path(suite_path).read_text());out=pathlib.Path(output).resolve();out.mkdir(parents=True,exist_ok=True)
assert os.environ.get('GITHUB_ACTIONS')=='true'
diagnostic=os.environ.get('TENSEI_DIAGNOSTIC_NO_ACCEL')=='1'
gate_only=diagnostic or os.environ.get('TENSEI_GATE_ONLY')=='1'
mode=os.environ.get('TENSEI_RESET_MODE','cow');assert mode in ('cow','resident','warm-diagnostic','tracked','tracked-verified','resident-block','resident-bulk','disposable')
disposable=mode=='disposable'
warm_diagnostic=mode=='warm-diagnostic'
neutral_only=warm_diagnostic or os.environ.get('TENSEI_NEUTRAL_CORPUS')=='1'
assert not(neutral_only and gate_only)
assert not(warm_diagnostic and gate_only)
allowed=sorted(os.sched_getaffinity(0));assert len(allowed)>=4
owners=int(os.environ.get('TENSEI_OWNERS','4'));assert owners in (1,2,4)
cpus=','.join(map(str,allowed[:4]))
driver_cpus=','.join(map(str,allowed[4:8] if len(allowed)>=8 else allowed[:4]))
repeats=int(os.environ.get('TENSEI_REPEATS','2'));duration=int(os.environ.get('TENSEI_SECONDS','5'))
order=int(os.environ.get('TENSEI_ORDER','0'))
assert 1<=repeats<=7 and 5<=duration<=60
from service_metrics import snapshot as proc_snapshot,delta as proc_delta
with tempfile.TemporaryDirectory(prefix='tensei-http-') as td:
    ini=pathlib.Path(td)/'php.ini'
    ini.write_text('max_execution_time=0\nmax_input_time=-1\nopcache.enable=1\nopcache.enable_cli=1\nopcache.validate_timestamps=0\nopcache.file_update_protection=0\nopcache.force_restart_timeout=0\nopcache.protect_memory=0\nopcache.memory_consumption=128\nopcache.jit=tracing\nopcache.jit_buffer_size=128M\nsession.auto_start=0\nvariables_order=GPCS\ndisplay_errors=0\nlog_errors=1\nrealpath_cache_size=0\n')
    if diagnostic:
        ini.write_text(ini.read_text().replace('opcache.enable=1','opcache.enable=0').replace('opcache.enable_cli=1','opcache.enable_cli=0').replace('opcache.jit=tracing','opcache.jit=off'))
    env=dict(os.environ,**suite['environment']);env.update(suite['warm_env'])
    env.update(PHP_INI_SCAN_DIR='',USE_ZEND_ALLOC='1',SAKER_EXPERIMENTAL_FIXED32_ACCELERATOR='1',TENSEI_APP=app,TENSEI_BOOTSTRAP=str(pathlib.Path(__file__).with_name('laravel.php').resolve()))
    preflight=r"""require getenv('TENSEI_BOOTSTRAP');"""
    subprocess.run([php,'-c',str(ini),'-r',preflight],cwd=app,env=env,check=True,timeout=60)
    with socket.socket() as s:s.bind(('127.0.0.1',0));port=s.getsockname()[1]
    log=out/'tensei.log'
    def backtrace_live():
        if p.poll() is not None:return
        try:
            raw=subprocess.run(['sudo','-n','gdb','-batch','-ex','set pagination off','-ex','thread apply all bt 40','-ex','detach','-p',str(p.pid)],stdout=subprocess.PIPE,stderr=subprocess.STDOUT,text=True,timeout=20)
            (out/'live-backtrace.txt').write_text(raw.stdout)
            print('TENSEI_LIVE_BACKTRACE',raw.stdout[-20000:],flush=True)
        except (OSError,subprocess.TimeoutExpired) as e:print('TENSEI_LIVE_BACKTRACE_FAILED',repr(e),flush=True)
    def call(case):
        c=http.client.HTTPConnection('127.0.0.1',port,timeout=30)
        try:
            c.request(case.get('method','GET'),case['path'],case.get('body'),case.get('headers',{}))
            r=c.getresponse();body=r.read()
            if r.status==504:backtrace_live()
            assert r.status==case.get('status',200),(case['path'],r.status,body[:400])
            if case.get('status',200)!=200:return None,r.getheader('x-tensei-owner')
            row=json.loads(body)
            for k,v in case.get('expected_json',{}).items():assert k in row and row[k]==v,(case,k,v,row)
            return row,r.getheader('x-tensei-owner')
        finally:c.close()
    with log.open('w') as l:
        p=subprocess.Popen(['taskset','-c',cpus,binary,str(port),str(ini),str(owners)],cwd=app,env=env,stdout=l,stderr=subprocess.STDOUT)
        try:
            until=time.monotonic()+90
            while 'TENSEI_HTTP_READY' not in log.read_text():
                assert p.poll() is None and time.monotonic()<until,log.read_text()[-12000:]
                time.sleep(.05)
            # The no-reset ceiling receives only neutral input. Never call
            # this an isolation gate; it cannot guarantee request isolation.
            cases=[x for x in suite['probes'] if x['expected_json']['identity'] is None] if neutral_only else suite['probes']
            rows=[call(cases[i%len(cases)]) for i in range(64)]
            with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
                rows+=list(pool.map(call,[cases[i%len(cases)] for i in range(128)]))
            def sandbox(value,token):
                return dict(path='/__sandbox/'+value,headers={'X-Fixture-Identity':token} if token else {},expected_json=dict(previous_config=None,previous_binding=None,config=token,binding=token,scope=token,identity=token,route=value,request_binding=True,application_binding=True))
            for i in range(64):
                token='tensei-'+str(i) if i%2==0 and not neutral_only else None
                rows.append(call(sandbox(str(i),token)))
            if not neutral_only:
                for i in range(16):
                    token='epoch-'+str(i) if i%2==0 else None
                    rows.append(call(sandbox('cold',token)))
                call(dict(path='/__sandbox/cold',method='DELETE',status=405))
            if gate_only and os.environ.get('TENSEI_Z2_LONG_GATE')=='1':
                k=int(os.environ['TENSEI_TRACKED_EPOCH'])
                counts={str(i):0 for i in range(owners)}
                for _,owner in rows:counts[owner]+=1
                for batch in range(12*owners+8):
                    if min(counts.values())>=3*k+2:break
                    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
                        extra=list(pool.map(call,[cases[i%len(cases)] for i in range(max(64,2*k))]))
                    rows+=extra
                    for _,owner in extra:counts[owner]+=1
                assert min(counts.values())>=3*k+2,counts
                print('TENSEI_Z2_OWNER_COVERAGE',json.dumps(counts),flush=True)
            boots={}
            fresh=set();fresh_autos=set()
            for row,owner in rows:
                assert owner in {str(i) for i in range(owners)} and isinstance(row['boot'],str) and isinstance(row['autoload'],str),(row,owner)
                key=(row['boot'],row['autoload'])
                if disposable:
                    assert key[0] not in fresh and key[1] not in fresh_autos,(owner,key)
                    fresh.add(key[0]);fresh_autos.add(key[1]);boots.setdefault(owner,key)
                else:assert boots.setdefault(owner,key)==key,(owner,boots,key)
            assert len(boots)==owners and len(set(boots.values()))==owners,boots
            with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
                jit=list(pool.map(call,[dict(path='/__jit')]*64))
            assert {owner for _,owner in jit}==set(boots),jit
            if diagnostic:
                assert all(not row['opcache'] for row,_ in jit),jit
            else:
                assert all(row['opcache'] and row['jit']['on'] and row['jit']['kind']==5 for row,_ in jit),jit
            print('TENSEI_NEUTRAL_CORPUS_ONLY' if neutral_only else 'TENSEI_HTTP_ISOLATION_OK requests='+str(len(rows))+' owners='+str(owners),flush=True)
            def drain():
                t=time.monotonic_ns()
                conn=http.client.HTTPConnection('127.0.0.1',port,timeout=35)
                try:
                    conn.request('GET','/__tensei_drain')
                    res=conn.getresponse();assert res.status==200 and res.read()==b'drained'
                finally:conn.close()
                return time.monotonic_ns()-t
            drain()
            workload=dict(suite['workloads'][0]);holdout=os.environ.get('TENSEI_Z27_HOLDOUT')=='1'
            if holdout:workload['path']='/probe?bench=1&holdout=%E6%9D%B1%E4%BA%AC&x=1&x=2'
            lua=pathlib.Path(__file__).with_name('z25-mixed.lua') if holdout else pathlib.Path(__file__).resolve().parents[2]/'benchmark-preflight/scripts/wrk.lua'
            samples=[]
            for repeat,levels in enumerate(() if gate_only else tuple((1,64) if (i+order)%2==0 else (64,1) for i in range(repeats))):
                for c in levels:
                    def load(sec,timed=False):
                        before=proc_snapshot(p.pid) if timed else None
                        raw=subprocess.check_output(['taskset','-c',driver_cpus,'wrk','-t'+str(min(c,4)),'-c'+str(c),'-d'+str(sec)+'s','--timeout','10s','--latency','-H',f'X-Tensei-Window: {1+repeat*4+(0 if c==1 else 2)+int(timed)}','-s',str(lua),'http://127.0.0.1:'+str(port)+workload['path'],'--','GET',workload['expected']],text=True,timeout=sec+35)
                        if timed:(out/f'wrk-{repeat}-{c}.txt').write_text(raw)
                        m=re.search(r'BENCH_METRIC requests=(\d+) checked=(\d+) bad=(\d+) duration_us=(\d+) p50_us=(\d+) p95_us=(\d+) p99_us=(\d+)',raw)
                        assert m and 'Socket errors:' not in raw and 'Non-2xx or 3xx responses:' not in raw,raw
                        n,checked,bad,elapsed,p50,p95,p99=map(int,m.groups());assert n>0 and n==checked and bad==0 and elapsed>0,raw
                        row=dict(rps=n*1e6/elapsed,p50_ms=p50/1000,p95_ms=p95/1000,p99_ms=p99/1000,concurrency=c,repeat=repeat,mode=mode,requests=n,duration_us=elapsed,server_cpus=cpus,driver_cpus=driver_cpus)
                        drain_ns=drain()
                        if timed:
                            row.update(proc_delta(before,proc_snapshot(p.pid),n))
                            row['drain_ns']=drain_ns
                            row['window']=2+repeat*4+(0 if c==1 else 2)
                        return row
                    load(3);sample=load(duration,True);samples.append(sample)
                    print('TENSEI_HTTP_SAMPLE',json.dumps(sample),flush=True)
            for i in range(32):
                row,owner=call(sandbox('post-load',None))
                if disposable:
                    assert row['boot'] not in fresh and row['autoload'] not in fresh_autos
                    fresh.add(row['boot']);fresh_autos.add(row['autoload'])
                else:assert (row['boot'],row['autoload'])==boots[owner]
            (out/'samples.json').write_text(json.dumps(samples,indent=2))
        finally:
            try:
                if p.poll() is None:p.send_signal(signal.SIGTERM)
                try:p.wait(timeout=40)
                except subprocess.TimeoutExpired:p.kill();p.wait();raise
            finally:print(log.read_text()[-16000:],flush=True)
            assert p.returncode==0,p.returncode
    text=log.read_text()
    if os.environ.get('TENSEI_MM_CENSUS')=='1':
        seal=[line for line in text.splitlines() if 'TENSEI_Z1_SEAL' in line]
        dirty=[line for line in text.splitlines() if 'TENSEI_Z1_DIRTY' in line]
        assert len(seal)>=owners and len(dirty)>=owners, 'missing Z1 HTTP ownership evidence'
        (out/'z1-ownership.json').write_text(json.dumps(dict(seal=seal,dirty=dirty),indent=2))
        for line in seal+dirty:print(line,flush=True)
    if os.environ.get('TENSEI_LARAVEL_OCTANE_PROBE')=='1':
        assert text.count('TENSEI_PROBE_OCTANE_WORKER 2.28.0')==owners, 'missing Octane proof per owner'
    assert text.count('TENSEI_HTTP_OWNER_DRAINED')==owners and f'TENSEI_HTTP_DRAINED owners={owners}' in text,text[-12000:]
    if gate_only and mode in ('resident-block','resident-bulk'):
        assert text.count('TENSEI_LIGHT_HTTP_OK')==owners,text[-12000:]
    if disposable:
        assert text.count('TENSEI_DISPOSABLE_PROFILE')==owners,text[-12000:]
    if mode.startswith('tracked'):
        assert text.count('TENSEI_TRACKED_READY')==owners and text.count('TENSEI_TRACKED_PROFILE')==owners,text[-12000:]
    metrics=parse_windows(text,owners,adaptive=os.environ.get('TENSEI_Z25_ADAPTIVE')=='1')
    if gate_only and os.environ.get('TENSEI_Z2_LONG_GATE')=='1':
        for owner in range(owners):
            records=[line for line in text.splitlines() if 'TENSEI_PHASE ' in line and f'owner={owner} ' in line]
            assert sum(int(re.search(r'\brearmed=(\d+)',line).group(1)) for line in records)>=3, (owner,records)

    if os.environ.get('TENSEI_TRACKED_EPOCH') and os.environ.get('TENSEI_PHASE_TELEMETRY')!='0':assert metrics['phase'],'missing phase telemetry'
    for row in samples:
        w=row['window'];q=metrics['ingress'][w]
        assert q['accepted']>=row['requests'] and q['received']>=row['requests'],(row,q)
        row['accepted']=q['accepted'];row['channel_received']=q['received'];row['channel_canceled']=q['canceled']
        row['excess_jobs']=q['accepted']-row['requests']
    (out/'samples.json').write_text(json.dumps(samples,indent=2))
    (out/'windows.json').write_text(json.dumps(metrics,indent=2))
    if os.environ.get('TENSEI_TRACKED_EPOCH'):
        assert text.count('TENSEI_EPOCH_PROFILE')==owners and text.count('TENSEI_EPOCH_SELFTEST_OK')==owners,text[-12000:]
    print('TENSEI_WARM_DIAGNOSTIC_OK' if warm_diagnostic else 'TENSEI_HTTP_DIAGNOSTIC_OK' if diagnostic else 'TENSEI_HTTP_GATE_ONLY_OK' if gate_only else 'TENSEI_HTTP_BENCH_OK',flush=True)
