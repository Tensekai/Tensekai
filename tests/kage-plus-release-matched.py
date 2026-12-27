#!/usr/bin/env python3
"""Kage+ matched 4-owner, 128-world startup/steady-memory experiment."""
import ast,concurrent.futures,http.client,json,os,pathlib,re,shutil,signal,socket,statistics,subprocess as sp,sys,tempfile,time
frozen,candidate,source,loader,out=map(lambda x:pathlib.Path(x).resolve(),sys.argv[1:6])
assert os.environ.get('GITHUB_ACTIONS')=='true'
out.mkdir(parents=True,exist_ok=True)
for runtime in (frozen,candidate):assert sp.check_output([str(runtime/'php-cli'),'-n','-r','echo PHP_VERSION;'],text=True)=='8.5.14'
framework=sys.argv[7]
assert framework in ('laravel','symfony')
tree=ast.parse(pathlib.Path('tests/stage14-native-session.py').read_text())
front=next(ast.literal_eval(n.value) for n in ast.walk(tree) if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='FRONT' for t in n.targets) and ('Adapters\\Laravel\\Laravel::serve' if framework=='laravel' else 'Adapters\\Symfony\\Symfony::serve') in ast.literal_eval(n.value))
ini=next(ast.literal_eval(n.value) for n in tree.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='INI' for t in n.targets))
env={k:v for k,v in os.environ.items() if not k.startswith(('TENSEI_','TENSEKAI_','OCTANE_','CAIRO_')) and k!='GITHUB_ACTIONS'}
env.update(APP_ENV='testing' if framework=='laravel' else 'prod',APP_DEBUG='false' if framework=='laravel' else '0',APP_KEY='base64:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=',SESSION_DRIVER='array',CACHE_STORE='array',LOG_CHANNEL='stderr',TENSEKAI_FIXTURE_DB='1',TENSEKAI_FIXTURE_DB_ENGINE='postgres',PHP_INI_SCAN_DIR='',USE_ZEND_ALLOC='1',TENSEKAI_FIXTURE_LOCAL_APP='0',TENSEKAI_DB_POOL_MAX_TOTAL='128',TENSEKAI_PG_POOL_COUNT='1',TENSEKAI_PG_POOL_1_NAME='framework',TENSEKAI_PG_POOL_1_MAX='128',TENSEKAI_PG_POOL_1_KEEPALIVE_SECONDS='0',TENSEKAI_PG_POOL_1_DSN='host=127.0.0.1 port=15432 dbname=tensekai_ci sslmode=disable connect_timeout=5 user=tensekai_ci password=tensekai-runtime-ci-test-only')
cpus=sorted(os.sched_getaffinity(0));assert len(cpus)>=4
service=','.join(map(str,cpus[:-2]));loadcpu=str(cpus[-2]);dbcpu=str(cpus[-1])
sp.run(['docker','update','--cpuset-cpus='+dbcpu,'tensekai-fixture-db'],check=True)
def stat(pid):
    fields=pathlib.Path(f'/proc/{pid}/stat').read_text().rsplit(')',1)[1].split()
    return {k:int(fields[n]) for k,n in [('minor_faults',7),('major_faults',9),('utime_ticks',11),('stime_ticks',12)]}
def memory(pid,cg):
    data=pathlib.Path(f'/proc/{pid}/smaps_rollup').read_text()
    result={k.lower()+'_kib':int(v) for k,v in re.findall(r'^(Rss|Pss|Private_Clean|Private_Dirty|Shared_Clean|Shared_Dirty):\s+(\d+)',data,re.M)}
    assert result['pss_kib']>0 and result['rss_kib']>=result['pss_kib']
    status=pathlib.Path(f'/proc/{pid}/status').read_text()
    m=re.search(r'^VmHWM:\s+(\d+)',status,re.M);result['rss_peak_kib']=int(m.group(1)) if m else None
    totals={};kind='other'
    for line in pathlib.Path(f'/proc/{pid}/smaps').read_text().splitlines():
        if re.match(r'^[0-9a-f]+-[0-9a-f]+ ',line):
            parts=line.split(maxsplit=5);name=parts[5] if len(parts)>5 else ''
            kind='restoration_zero_memfd' if 'memfd:isekai-zend-zero' in name else 'restoration_memfd' if 'memfd:isekai-zend-image' in name else 'anonymous' if not name or name=='[heap]' or name.startswith('[anon:') else 'stack' if name.startswith('[stack') else 'other'
        elif line.startswith('Pss:'):totals[kind]=totals.get(kind,0)+int(line.split()[1])
    result.update(stat(pid));result['mapping_pss_kib']=totals
    result['cgroup_memory_current']=result['cgroup_memory_peak']=None
    if cg:
        result['cgroup_memory_current']=int((cg/'memory.current').read_text())
        result['cgroup_memory_peak']=int((cg/'memory.peak').read_text())
        result['cgroup_memory_stat']={k:int(v) for k,v in (line.split() for line in (cg/'memory.stat').read_text().splitlines()) if k in ('anon','file','shmem','kernel','pagetables','kernel_stack')}
    return result
def group(name):
    p=pathlib.Path('/sys/fs/cgroup')/('tensekai-kage-'+name)
    try:
        sp.run(['sudo','-n','mkdir',str(p)],check=True,timeout=10)
        if (p/'memory.current').exists() and (p/'memory.peak').exists():return p
        sp.run(['sudo','-n','rmdir',str(p)],check=True)
    except (sp.SubprocessError,OSError) as e:print('KAGE_CGROUP_UNAVAILABLE',str(e),flush=True)
    return None
def runtime_pid(cg,p):
    if not cg:return p.pid
    for value in (cg/'cgroup.procs').read_text().split():
        try:
            if pathlib.Path('/proc',value,'comm').read_text().strip().startswith('tensekai'):return int(value)
        except FileNotFoundError:pass
    return None
probe={'identity':None,'scope':None,'cookie':None,'header':None,'boot':None,'autoload':None} if framework=='laravel' else {'identity':None,'header':None,'cookie':None,'boot':None,'autoload':None}
trial_name=sys.argv[6]
assert trial_name=='sparse-source-zero'
arms=[('frozen',frozen,None),('legacy-kage',candidate,'legacy'),('kage-plus',candidate,'default')]
rows=[]
for rep in range(5):
    offset=rep%len(arms)
    order=arms[offset:]+arms[:offset]
    if rep%2:order=list(reversed(order))
    for arm,runtime,trial in order:
        with tempfile.TemporaryDirectory(prefix='kage-plus-',dir=os.environ['RUNNER_TEMP']) as tmp:
            root=pathlib.Path(tmp);app=root/'app';shutil.copytree(source,app)
            (app/'public/index.php').write_text(front);(app/'Madosho').write_text('isekai=true\nkage=true\n'+('kage_plus=false\n' if trial=='legacy' else ''))
            (app/'.tensekai-generation').unlink(missing_ok=True)
            inip=root/'php.ini';inip.write_text(ini)
            neutral=r"""require 'vendor/autoload.php';$app=require 'bootstrap/app.php';$app->instance('request',\Illuminate\Http\Request::create('/'));$app->make(\Illuminate\Contracts\Http\Kernel::class)->bootstrap();"""
            if framework=='laravel':sp.run([str(runtime/'php-cli'),'-c',str(inip),'-r',neutral],cwd=app,env=env,check=True,timeout=90)
            with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            config=root/'server.toml';config.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=4\nmax_inflight=512\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(inip))}\npersistent=false\n')
            pathlog=out/f'{arm}-{rep}.log';current=env.copy()
            current.pop('TENSEKAI_KAGE_PLUS_TRIAL',None)
            cmd=['taskset','-c',service,str(runtime/'tensekai-runtime'),'--config',str(config)]
            cg=group(f'{os.getpid()}-{rep}-{arm}')
            if cg:
                cmd=['sudo','-n','-E','bash','-c','cg="$1"; uid="$2"; gid="$3"; shift 3; printf "%s" "$$" > "$cg/cgroup.procs"; exec setpriv --reuid="$uid" --regid="$gid" --init-groups "$@"','kage',str(cg),str(os.getuid()),str(os.getgid()),*cmd]
            start=time.monotonic();pid=None
            with pathlog.open('wb') as log:
                p=sp.Popen(cmd,cwd=app,env=current,stdout=log,stderr=sp.STDOUT)
                def fetch(path,identity=None):
                    c=http.client.HTTPConnection('127.0.0.1',port,timeout=15)
                    try:
                        hdr={'X-Fixture-Identity':identity,'Cookie':'fixture='+identity} if identity else {}
                        c.request('GET',path,headers=hdr);r=c.getresponse();raw=r.read()
                        owner,world=r.getheader('x-tensei-owner'),r.getheader('x-tensei-world')
                        assert r.status==200 and owner is not None and world is not None,(arm,path,r.status,raw[:300])
                        return raw,(owner,world)
                    finally:c.close()
                try:
                    deadline=time.monotonic()+180
                    while True:
                        assert p.poll() is None and time.monotonic()<deadline,(arm,p.returncode)
                        try:assert json.loads(fetch('/probe?bench=1')[0])==probe;break
                        except OSError:time.sleep(.15)
                    pid=runtime_pid(cg,p);assert pid
                    startup=time.monotonic()-start
                    jit=json.loads(fetch('/__jit')[0]);assert jit['opcache'] and jit['jit']['enabled'] and jit['jit']['on'],jit
                    idle=memory(pid,cg)
                    def canary(i):
                        identity=f'kage-{i}' if i%2 else None
                        raw,w=fetch('/probe?bench=1',identity)
                        assert json.loads(raw)=={k:identity if k not in ('boot','autoload') else None for k in probe},(i,raw)
                        return w
                    with concurrent.futures.ThreadPoolExecutor(max_workers=128) as pool:visited=set(pool.map(canary,range(512)))
                    assert {o for o,_ in visited}=={'0','1','2','3'},visited
                    cases=[]
                    for path,expected in (('/probe?bench=1',probe),('/db/user',{'id':42,'name':'Author 42'})):
                        raw,_=fetch(path);assert json.loads(raw)==expected,(arm,path,raw)
                        target=root/'expected';target.write_bytes(raw)
                        load=['taskset','-c',loadcpu,str(loader),'--expected-file',f'http://127.0.0.1:{port}{path}','GET',str(target),'128']
                        for seconds in ('3','12'):
                            before=stat(pid);response=sp.check_output([*load,seconds],text=True,timeout=90);after=stat(pid)
                            values={k:int(v) for k,v in re.findall(r'(\w+)=(\d+)',response)}
                            assert values['bad']==0 and values['requests']==values['checked'] and values['requests']>0,response
                        values['rps']=values['requests']*1e6/values['duration_us']
                        values['cpu_us_per_response']=(after['utime_ticks']+after['stime_ticks']-before['utime_ticks']-before['stime_ticks'])*1e6/os.sysconf('SC_CLK_TCK')/values['requests']
                        values['minor_faults']=after['minor_faults']-before['minor_faults'];values['major_faults']=after['major_faults']-before['major_faults']
                        values['route']=path;values['memory']=memory(pid,cg);cases.append(values)
                    assert json.loads(fetch('/probe?bench=1')[0])==probe
                    logtext=pathlog.read_text();worlds=set(re.findall(r'ISEKAI_MEMORY_BASELINE world=(\d+) heap_bytes=\d+ tsrm_bytes=\d+ owner=(\d+)',logtext))
                    assert len(worlds)==128,(arm,len(worlds))
                    assert len(re.findall(r'TENSEKAI_KAGE_BASELINE owner=',logtext))==128,(arm,'Kage must be enabled')
                    diag=[{k:int(v) for k,v in re.findall(r'(\w+)=(\d+)',line)} for line in logtext.splitlines() if 'TENSEKAI_KAGE_PLUS_RECLAIM ' in line]
                    if trial=='default':
                        assert len(diag)==128 and sum(v['zero_pages'] for v in diag)>0,(arm,len(diag))
                        assert len(re.findall(r'TENSEKAI_KAGE_PLUS_SPARSE_KERNEL_OK owner=',logtext))==4
                        assert len(re.findall(r'TENSEKAI_KAGE_PLUS_SEALED_ZERO owner=',logtext))==128
                        assert sum(int(n) for n in re.findall(r'TENSEKAI_KAGE_PLUS_SEALED_ZERO [^\n]* pages=(\d+)',logtext))>0
                    else:
                        assert not diag and 'TENSEKAI_KAGE_PLUS_SEALED_ZERO' not in logtext,(arm,'unexpected Kage+')
                    row=dict(arm=arm,repetition=rep,worlds=len(worlds),visited_worlds=len(visited),startup_seconds=startup,idle=idle,cases=cases,arena_census=diag,cgroup=bool(cg))
                    print('KAGE_PLUS_SAMPLE',json.dumps({**row,'arena_census':{'worlds':len(diag),'zero_pages':sum(x['zero_pages'] for x in diag),'reclaimed':sum(x['zero_pages'] for x in diag)}}),flush=True)
                    rows.append(row);(out/'kage-plus-samples.json').write_text(json.dumps(rows,indent=2))
                finally:
                    pid=pid or runtime_pid(cg,p)
                    if p.poll() is None:
                        if pid:os.kill(pid,signal.SIGTERM)
                        else:p.terminate()
                    try:p.wait(timeout=60)
                    except sp.TimeoutExpired:
                        if pid:os.kill(pid,signal.SIGKILL)
                        p.kill();p.wait();raise
                    finally:
                        if cg:sp.run(['sudo','-n','rmdir',str(cg)],check=False)
                text=pathlog.read_text()
                assert p.returncode==0 and 'ISEKAI_MEMORY_FAIL' not in text and 'zend_mm_heap corrupted' not in text,(arm,p.returncode)
summary=[]
for arm,_,_ in arms:
    these=[r for r in rows if r['arm']==arm];assert len(these)==5
    item={'arm':arm,'idle_pss_kib':statistics.median(r['idle']['pss_kib'] for r in these),'startup_seconds':statistics.median(r['startup_seconds'] for r in these),'cases':[]}
    for route in ('/probe?bench=1','/db/user'):
        measured=[c for r in these for c in r['cases'] if c['route']==route]
        original=[c for r in rows if r['arm']=='frozen' for c in r['cases'] if c['route']==route]
        median=lambda data,key:statistics.median(key(c) for c in data)
        item['cases'].append(dict(route=route,rps=median(measured,lambda c:c['rps']),p99_us=median(measured,lambda c:c['p99_us']),pss_kib=median(measured,lambda c:c['memory']['pss_kib']),rps_ratio=median(measured,lambda c:c['rps'])/median(original,lambda c:c['rps']),p99_ratio=median(measured,lambda c:c['p99_us'])/median(original,lambda c:c['p99_us']),pss_ratio=median(measured,lambda c:c['memory']['pss_kib'])/median(original,lambda c:c['memory']['pss_kib'])))
    for case in item['cases']:
        path=case['route']
        paired=[]
        for rep in range(5):
            own=next(c for r in rows if r['arm']==arm and r['repetition']==rep for c in r['cases'] if c['route']==path)
            old=next(c for r in rows if r['arm']=='frozen' and r['repetition']==rep for c in r['cases'] if c['route']==path)
            paired.append((own['rps']/old['rps'],own['p99_us']/old['p99_us']))
        case['paired_rps_ratio']=statistics.median(x[0] for x in paired)
        case['paired_p99_ratio']=statistics.median(x[1] for x in paired)
    item['within_performance_budget']=all(c['rps_ratio']>=.99 and c['p99_ratio']<=1.10 and c['paired_rps_ratio']>=.99 and c['paired_p99_ratio']<=1.10 for c in item['cases'])
    summary.append(item)
report=dict(php='8.5.14',framework=framework,repetitions=5,measurement_seconds=12,worlds=128,owners=4,concurrency=128,max_inflight=512,service_cpus=service,load_cpu=loadcpu,db_cpu=dbcpu,summary=summary,experimental_only=False)
(out/'kage-plus-summary.json').write_text(json.dumps(report,indent=2));print('KAGE_PLUS_SUMMARY',json.dumps(report),flush=True)

assert next(x for x in summary if x['arm']=='kage-plus')['within_performance_budget'], 'Kage+ exceeds cumulative checkpoint budget'
assert all(c['pss_ratio']<0.8 for c in next(x for x in summary if x['arm']=='kage-plus')['cases']), 'Kage+ memory reduction too small'
