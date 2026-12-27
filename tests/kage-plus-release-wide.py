#!/usr/bin/env python3
"""Kage+ matched 4-owner, 128-world startup/steady-memory experiment."""
import ast,concurrent.futures,http.client,json,os,pathlib,re,shutil,signal,socket,statistics,subprocess as sp,sys,tempfile,time
frozen,candidate,source,loader,out=map(lambda x:pathlib.Path(x).resolve(),sys.argv[1:6])
assert os.environ.get('GITHUB_ACTIONS')=='true'
out.mkdir(parents=True,exist_ok=True)
for runtime in (frozen,candidate):assert sp.check_output([str(runtime/'php-cli'),'-n','-r','echo PHP_VERSION;'],text=True)=='8.5.14'
tree=ast.parse(pathlib.Path('tests/stage14-native-session.py').read_text())
front=next(ast.literal_eval(n.value) for n in ast.walk(tree) if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='FRONT' for t in n.targets) and 'Adapters\\Laravel\\Laravel::serve' in ast.literal_eval(n.value))
ini=next(ast.literal_eval(n.value) for n in tree.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='INI' for t in n.targets))
env={k:v for k,v in os.environ.items() if not k.startswith(('TENSEI_','TENSEKAI_','OCTANE_','CAIRO_')) and k!='GITHUB_ACTIONS'}
env.update(APP_ENV='testing',APP_DEBUG='false',APP_KEY='base64:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=',SESSION_DRIVER='array',CACHE_STORE='array',LOG_CHANNEL='stderr',TENSEKAI_FIXTURE_DB='1',TENSEKAI_FIXTURE_DB_ENGINE='postgres',PHP_INI_SCAN_DIR='',USE_ZEND_ALLOC='1',TENSEKAI_FIXTURE_LOCAL_APP='0',TENSEKAI_DB_POOL_MAX_TOTAL='128',TENSEKAI_PG_POOL_COUNT='1',TENSEKAI_PG_POOL_1_NAME='framework',TENSEKAI_PG_POOL_1_MAX='128',TENSEKAI_PG_POOL_1_KEEPALIVE_SECONDS='0',TENSEKAI_PG_POOL_1_DSN='host=127.0.0.1 port=15432 dbname=tensekai_ci sslmode=disable connect_timeout=5 user=tensekai_ci password=tensekai-runtime-ci-test-only')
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
probe={'identity':None,'scope':None,'cookie':None,'header':None,'boot':None,'autoload':None}
# A real native PostgreSQL wait must suspend a Fiber, not simply delay a
# network response. Long closed-loop waves exercise all prewarmed worlds.
route_source=r"""
Route::get('/__kage_wait', static function () {
    $identity=request()->header('X-Fixture-Identity');
    if (!is_string($identity) || app()->bound('fixture.kage.active')) throw new \RuntimeException('Kage private state not neutral');
    app()->instance('fixture.kage.active',$identity);
    $pdo=new \PDO('pgsql:host=127.0.0.1;port=15432;dbname=tensekai_ci;sslmode=disable','tensekai_ci','tensekai-runtime-ci-test-only',[\PDO::ATTR_ERRMODE=>\PDO::ERRMODE_EXCEPTION,\PDO::ATTR_EMULATE_PREPARES=>false,\PDO::ATTR_TIMEOUT=>5]);
    $value=(int)$pdo->query('SELECT 42 FROM pg_sleep(0.08)')->fetchColumn();
    unset($pdo);
    if (app('fixture.kage.active')!==$identity || $value!==42) throw new \RuntimeException('Kage resumed state mismatch');
    return response()->json(['identity'=>$identity,'after'=>app('fixture.kage.active'),'value'=>$value,'boot'=>app('fixture.boot')]);
});
Route::get('/__kage_generation', static fn()=>response()->json(['generation'=>'kage-wide-v1']));
"""
arms=[('frozen',frozen,None),('kage-plus',candidate,'default')]
results=[]
for arm,runtime,trial in arms:
    with tempfile.TemporaryDirectory(prefix='kage-wide-',dir=os.environ['RUNNER_TEMP']) as tmp:
        root=pathlib.Path(tmp);app=root/'app';shutil.copytree(source,app)
        (app/'public/index.php').write_text(front);(app/'Madosho').write_text('isekai=true\nkage=true\n')
        (app/'.tensekai-generation').unlink(missing_ok=True)
        routes=app/'routes/database.php'
        text=routes.read_text()+route_source
        routes.write_text(text)
        inip=root/'php.ini';inip.write_text(ini)
        neutral=r"""require 'vendor/autoload.php';$app=require 'bootstrap/app.php';$app->instance('request',\Illuminate\Http\Request::create('/'));$app->make(\Illuminate\Contracts\Http\Kernel::class)->bootstrap();"""
        sp.run([str(runtime/'php-cli'),'-c',str(inip),'-r',neutral],cwd=app,env=env,check=True,timeout=90)
        with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
        config=root/'server.toml';config.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=4\nmax_inflight=512\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(inip))}\npersistent=false\n')
        pathlog=out/f'{arm}-wide.log';current=env.copy()
        current.pop('TENSEKAI_KAGE_PLUS_TRIAL',None)
        cmd=['taskset','-c',service,str(runtime/'tensekai-runtime'),'--config',str(config)]
        cg=group(f'{os.getpid()}-wide-{arm}')
        if cg:
            cmd=['sudo','-n','-E','bash','-c','cg="$1"; uid="$2"; gid="$3"; shift 3; printf "%s" "$$" > "$cg/cgroup.procs"; exec setpriv --reuid="$uid" --regid="$gid" --init-groups "$@"','kage',str(cg),str(os.getuid()),str(os.getgid()),*cmd]
        pid=None
        with pathlog.open('wb') as log:
            p=sp.Popen(cmd,cwd=app,env=current,stdout=log,stderr=sp.STDOUT)
            def fetch(path,identity=None):
                c=http.client.HTTPConnection('127.0.0.1',port,timeout=15)
                try:
                    hdr={'X-Fixture-Identity':identity} if identity else {}
                    c.request('GET',path,headers=hdr);r=c.getresponse();raw=r.read()
                    owner,world=r.getheader('x-tensei-owner'),r.getheader('x-tensei-world')
                    assert r.status==200 and owner is not None and world is not None,(arm,path,r.status,raw[:300])
                    return json.loads(raw),(int(owner),int(world))
                finally:c.close()
            try:
                deadline=time.monotonic()+180
                while True:
                    assert p.poll() is None and time.monotonic()<deadline,(arm,p.returncode)
                    try:assert fetch('/__kage_generation')[0]=={'generation':'kage-wide-v1'};break
                    except OSError:time.sleep(.15)
                pid=runtime_pid(cg,p);assert pid
                initial=memory(pid,cg)
                counts={(o,w):0 for o in range(4) for w in range(32)};boots={}
                import threading
                lock=threading.Lock();complete=threading.Event();deadline=time.monotonic()+120
                def exercise(client):
                    seq=0
                    while not complete.is_set() and time.monotonic()<deadline:
                        identity=f'{client}-{seq}';seq+=1
                        data,key=fetch('/__kage_wait',identity)
                        assert data['identity']==identity and data['after']==identity and data['value']==42,(key,data)
                        with lock:
                            assert key in counts and data['boot']==boots.setdefault(key,data['boot']),(key,data)
                            counts[key]+=1
                            if min(counts.values())>=128:complete.set()
                with concurrent.futures.ThreadPoolExecutor(max_workers=192) as pool:list(pool.map(exercise,range(192)))
                used=sum(v>0 for v in counts.values());minimum=min(counts.values())
                steady=memory(pid,cg)
                row=dict(arm=arm,worlds_visited=used,min_requests=minimum,total_requests=sum(counts.values()),all_worlds_k128=minimum>=128 and len(set(boots.values()))==128,counts={f'{o}:{w}':n for (o,w),n in counts.items()},initial=initial,steady=steady)
                print('KAGE_PLUS_WIDE_COVERAGE',json.dumps(row),flush=True)
                (out/f'{arm}-wide.json').write_text(json.dumps(row,indent=2))
                # A real generation change, not a cold process restart.
                new=routes.with_name('database.php.new')
                new.write_text(text.replace('kage-wide-v1','kage-wide-v2'));os.replace(new,routes)
                deploy_deadline=time.monotonic()+75
                deployed=False
                while time.monotonic()<deploy_deadline:
                    assert p.poll() is None
                    try:
                        data,_=fetch('/__kage_generation')
                        if data=={'generation':'kage-wide-v2'}:deployed=True;break
                    except (OSError,AssertionError):
                        # During deploy record failure; do not claim continuity.
                        row['deploy_probe_failures']=row.get('deploy_probe_failures',0)+1
                    time.sleep(.1)
                row['hot_deploy_observed']=deployed;row['post_deploy']=memory(runtime_pid(cg,p) or pid,cg)
                results.append(row);(out/f'{arm}-wide.json').write_text(json.dumps(row,indent=2))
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
            evidence=pathlog.read_text()
            assert p.returncode==0 and 'ISEKAI_MEMORY_FAIL' not in evidence and 'zend_mm_heap corrupted' not in evidence,(arm,p.returncode)
            waits=re.findall(r'TENSEKAI_PROBE_SCHEDULER_DRAINED owner=(\d+) width=(\d+) admitted=(\d+) completed=(\d+) abandoned=(\d+) waits=(\d+) cancelled=(\d+) peak=(\d+)',evidence)
            row['scheduler_drains']=[list(map(int,w)) for w in waits]
            (out/f'{arm}-wide.json').write_text(json.dumps(row,indent=2))
(out/'kage-plus-wide-summary.json').write_text(json.dumps(results,indent=2));print('KAGE_PLUS_WIDE_SUMMARY',json.dumps([{k:v for k,v in x.items() if k!='counts'} for x in results]),flush=True)
assert len(results)==2 and all(x['all_worlds_k128'] and x['hot_deploy_observed'] and sum(w[5] for w in x['scheduler_drains'])>0 for x in results),'Full-world or generation coverage not established'
