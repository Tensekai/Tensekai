#!/usr/bin/env python3
"""Same-run final comparison on disposable loopback fixtures only."""
import ast,http.client,json,os,pathlib,re,shutil,signal,statistics,subprocess as sp,sys,tempfile,time
assert os.environ.get('GITHUB_ACTIONS')=='true'
framework,driver,mode,delay=sys.argv[1:5]
runtime,source,loader,out=map(lambda p:pathlib.Path(p).resolve(),sys.argv[5:9])
assert framework in ('laravel','symfony') and driver in ('none','mysql','postgres') and mode in ('classic','isekai')
assert (driver=='none' and delay=='0') or (driver!='none' and delay in ('500','1000','2000','5000'))
out.mkdir(parents=True,exist_ok=True)
smoke=os.environ.get('FINAL_BENCH_SMOKE')=='1'
reps=1 if smoke else 4
# Use the already-qualified literal Maseki front controller for the PHP candidate.
tree=ast.parse(pathlib.Path('tests/stage14-native-session.py').read_text())
adapter_class='Laravel' if framework=='laravel' else 'Symfony'
needle=chr(92).join(('Adapters',adapter_class,adapter_class))+'::serve'
front=next(ast.literal_eval(n.value) for n in ast.walk(tree) if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='FRONT' for t in n.targets) and needle in ast.literal_eval(n.value))
cpus=sorted(os.sched_getaffinity(0));assert len(cpus)>=4
service=','.join(map(str,cpus[:-2]));loadcpu=str(cpus[-2]);dbcpu=str(cpus[-1])
if driver!='none':sp.run(['docker','update','--cpuset-cpus='+dbcpu,'tensekai-fixture-db'],check=True)
ini=pathlib.Path('benchmarks/comparators/performance.ini').resolve()
assert sp.check_output([str(runtime/'php-cli'),'-n','-r','echo PHP_VERSION;'],text=True)=='8.5.14'
assert framework=='laravel' and mode=='isekai'
arms=['tensekai','tensekai-parallel','tensekai-fast']
reference=pathlib.Path(os.environ['PG_BASELINE_RUNTIME']).resolve()
extras=pathlib.Path(os.environ['RUNNER_TEMP'])/'comparator-binaries'
assert (reference/'tensekai-runtime').is_file()
baseenv={'PATH':os.environ['PATH'],'HOME':os.environ['HOME'],'LC_ALL':'C','APP_ENV':'testing' if framework=='laravel' else 'prod','APP_DEBUG':'false' if framework=='laravel' else '0','APP_KEY':'base64:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=','SESSION_DRIVER':'array','CACHE_STORE':'array','LOG_CHANNEL':'stderr','TENSEKAI_FIXTURE_DB':'0' if driver=='none' else '1','TENSEKAI_FIXTURE_DB_ENGINE':driver}
probe={'identity':None,'scope':None,'cookie':None,'header':None,'boot':None,'autoload':None} if framework=='laravel' else {'identity':None,'header':None,'cookie':None,'boot':None,'autoload':None}
routes=[('GET','/probe?bench=1',probe)] if driver=='none' else [
    ('GET','/db/user',{'id':42,'name':'Author 42'}),
    ('GET','/db/search',[{'id':n,'title':'Post '+str(n),'author':'Author '+str((n-1)%100+1)} for n in range(100,125)]),
    ('POST','/db/crud',{'ok':True})]
def run(args,**kwargs):return sp.run(args,check=True,timeout=kwargs.pop('timeout',120),**kwargs)
def cmd(*args):return sp.check_output(list(map(str,args)),text=True,timeout=120).strip()
def database_counters():
    if driver=='postgres':
        sql="""SELECT COALESCE(json_object_agg(query,calls),'{}'::json)::text FROM pg_stat_statements WHERE dbid=(SELECT oid FROM pg_database WHERE datname=current_database()) AND (query ILIKE '%tensekai_bench_%' OR query ILIKE 'discard all%' OR query ILIKE 'set search_path%' OR query ILIKE 'begin%' OR query ILIKE 'commit%' OR query ILIKE 'rollback%')"""
        return json.loads(cmd('docker','exec','-e','PGPASSWORD=tensekai-runtime-ci-test-only','tensekai-fixture-db','psql','-w','-h127.0.0.1','-p15432','-Utensekai_ci','-dtensekai_ci','-Atc',sql))
    sql="""SHOW GLOBAL STATUS WHERE Variable_name IN ('Connections','Com_select','Com_insert','Com_update','Com_delete','Com_stmt_prepare','Com_stmt_execute','Com_stmt_close','Com_reset_connection','Com_change_db','Com_set_option','Com_commit','Com_rollback','Questions')"""
    return {k:int(v) for k,v in (l.split('\t') for l in cmd('docker','exec','tensekai-fixture-db','mysql','-N','-B','-uroot','-ptensekai-runtime-ci-root-only','-e',sql).splitlines())}
def db_clean():
    if driver=='postgres':value=cmd('docker','exec','-e','PGPASSWORD=tensekai-runtime-ci-test-only','tensekai-fixture-db','psql','-w','-h','127.0.0.1','-p','15432','-U','tensekai_ci','-d','tensekai_ci','-Atc','SELECT count(*) FROM tensekai_bench_writes')
    elif driver=='mysql':value=cmd('docker','exec','tensekai-fixture-db','mysql','-N','-B','-h127.0.0.1','-P13306','-utensekai_ci','-ptensekai-runtime-ci-test-only','tensekai_ci','-e','SELECT count(*) FROM tensekai_bench_writes')
    else:return
    assert value=='0',value
def get(path,method='GET',headers=None):
    c=http.client.HTTPConnection('127.0.0.1',18080,timeout=15)
    try:
        c.request(method,path,headers=headers or {});r=c.getresponse();data=r.read()
        assert r.status==200,(r.status,data[:300])
        return data,{k.lower():v for k,v in r.getheaders()}
    finally:c.close()
def cg_cpu(cg):return dict((k,int(v)) for k,v in (l.split() for l in (cg/'cpu.stat').read_text().splitlines()))['usage_usec']
def cg_memory(cg):
    totals={'rss_kib':0,'pss_kib':0}
    pids=[int(x) for x in (cg/'cgroup.procs').read_text().split()]
    assert pids
    for pid in pids:
        data=cmd('sudo','-n','cat',f'/proc/{pid}/smaps_rollup')
        for label,key in [('Rss','rss_kib'),('Pss','pss_kib')]:
            totals[key]+=int(re.search(r'^'+label+r':\s+(\d+)',data,re.M).group(1))
    assert totals['rss_kib']>=totals['pss_kib']>0
    totals['cgroup_current_bytes']=int((cg/'memory.current').read_text())
    totals['cgroup_peak_bytes']=int((cg/'memory.peak').read_text())
    totals['processes']=len(pids)
    return totals
def docker_group(name):
    pid=int(cmd('docker','inspect','-f','{{.State.Pid}}',name))
    line=next(l for l in pathlib.Path(f'/proc/{pid}/cgroup').read_text().splitlines() if l.startswith('0::'))
    cg=pathlib.Path('/sys/fs/cgroup')/line[3:].lstrip('/')
    assert cg!=pathlib.Path('/sys/fs/cgroup') and (cg/'memory.peak').is_file()
    return cg
def load(path,method,expected,seconds):
    x=cmd('taskset','-c',loadcpu,str(loader),'http://127.0.0.1:18080'+path,method,expected,'64',str(seconds))
    metric=next(l for l in x.splitlines() if l.startswith('BENCH_METRIC '))
    values={k:int(v) for k,v in re.findall(r'(\w+)=(\d+)',metric)}
    assert values['requests']==values['checked']>0 and values['bad']==0,values
    values['rps']=values['requests']*1_000_000/values['duration_us']
    return values
def php_cache_code():
    if framework=='laravel':
        return r"""require 'vendor/autoload.php';$app=require 'bootstrap/app.php';$app->instance('request',\Illuminate\Http\Request::create('/'));$app->make(\Illuminate\Contracts\Http\Kernel::class)->bootstrap();if($app->routesAreCached()||!is_file($app->getCachedPackagesPath())||!is_file($app->getCachedServicesPath()))throw new RuntimeException('Warm-router deployment metadata mismatch');"""
    return r"""require 'vendor/autoload.php';require 'Kernel.php';$console=new \Symfony\Bundle\FrameworkBundle\Console\Application(new FixtureKernel('route-cache'));$console->setAutoExit(false);$input=new \Symfony\Component\Console\Input\ArrayInput(['command'=>'cache:warmup']);$input->setInteractive(false);exit($console->run($input));"""
def docker_base(name,app,image,env):
    result=['docker','run','--rm','--name',name,'--network','host','--cpuset-cpus='+service,'--volume',f'{app}:/app']
    for k,v in env.items():
        if k not in ('PATH','HOME','LC_ALL','PHP_INI_SCAN_DIR','USE_ZEND_ALLOC'):result+=['-e',f'{k}={v}']
    return result
def candidate_env(env):
    env.update(PHP_INI_SCAN_DIR='',USE_ZEND_ALLOC='1',TENSEKAI_FIXTURE_LOCAL_APP='0')
    if driver!='none':env['TENSEKAI_DB_POOL_MAX_TOTAL']='64'
    if driver=='postgres':
        env.update(TENSEKAI_PG_POOL_COUNT='1',TENSEKAI_PG_POOL_1_NAME='framework',TENSEKAI_PG_POOL_1_MAX='64',TENSEKAI_PG_POOL_1_KEEPALIVE_SECONDS='0',TENSEKAI_PG_POOL_1_DSN='host=127.0.0.1 port=15432 dbname=tensekai_ci sslmode=disable connect_timeout=5 user=tensekai_ci password=tensekai-runtime-ci-test-only'+(' client_encoding=UTF8' if framework=='laravel' else ''))
    elif driver=='mysql':
        key=cmd('docker','exec','tensekai-fixture-db','cat','/var/lib/mysql/public_key.pem').replace('\x00','').strip()
        assert key.startswith('-----BEGIN PUBLIC KEY-----') and key.endswith('-----END PUBLIC KEY-----')
        env.update(TENSEKAI_MYSQL_POOL_COUNT='1',TENSEKAI_MYSQL_POOL_1_NAME='framework',TENSEKAI_MYSQL_POOL_1_MAX='64',TENSEKAI_MYSQL_POOL_1_UPSTREAM='127.0.0.1:13306',TENSEKAI_MYSQL_POOL_1_KEEPALIVE_SECONDS='0',TENSEKAI_MYSQL_POOL_1_USER='tensekai_ci',TENSEKAI_MYSQL_POOL_1_DB='tensekai_ci',TENSEKAI_MYSQL_POOL_1_PASSWORD='tensekai-runtime-ci-test-only',TENSEKAI_MYSQL_POOL_1_RSA_PUBLIC_KEY=key)
rows=[]
for rep in range(reps):
    order=arms[rep%len(arms):]+arms[:rep%len(arms)]
    for arm in order:
        db_clean()
        root=pathlib.Path(tempfile.mkdtemp(prefix='tensekai-final-bench-',dir=os.environ['RUNNER_TEMP']))
        root.chmod(0o755);app=root/'app';shutil.copytree(source,app)
        env=baseenv.copy();name=f'tensekai-final-{os.getpid()}-{rep}-{arm}'
        cg=None;p=None;log=None;started=False
        try:
            (app/'Madosho').write_text('isekai='+('true' if mode=='isekai' else 'false')+'\nkage=true\n')
            if arm.startswith('tensekai'):
                active_runtime=reference if arm=='tensekai' else runtime
                (app/'public/index.php').write_text(front)
                candidate_env(env)
                if arm=='tensekai-fast':
                    if driver=='mysql':
                        env['TENSEKAI_FIXTURE_SKIP_REDUNDANT_USE']='1'
                    elif driver=='postgres':
                        path=app/'config/database.php'
                        s=path.read_text()
                        a=s.index("'pgsql'=>[");b=s.index("'mysql'=>[",a)
                        pg=s[a:b]
                        assert pg.count('PDO::ATTR_EMULATE_PREPARES=>false,')==1
                        pg=pg.replace('PDO::ATTR_EMULATE_PREPARES=>false,','PDO::ATTR_EMULATE_PREPARES=>false,\n                \\Pdo\\Pgsql::ATTR_DISABLE_PREPARES=>true,')
                        path.write_text(s[:a]+pg+s[b:])
                run([str(active_runtime/'php-cli'),'-c',str(ini),'-r',php_cache_code()],cwd=app,env=env)
                cfg=root/'server.toml';cfg.write_text(f'[server]\nlisten="127.0.0.1:18080"\nphp_threads=4\nmax_inflight=512\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\npersistent=false\n')
                cg=pathlib.Path('/sys/fs/cgroup')/name;run(['sudo','-n','mkdir',str(cg)])
                command=['sudo','-n','-E','bash','-c','cg="$1"; uid="$2"; gid="$3"; shift 3; printf "%s" "$$" > "$cg/cgroup.procs"; exec setpriv --reuid="$uid" --regid="$gid" --init-groups "$@"','bench',str(cg),str(os.getuid()),str(os.getgid()),'taskset','-c',service,str(active_runtime/'tensekai-runtime'),'--config',str(cfg)]
                log=(out/f'{rep}-{arm}.log').open('wb');p=sp.Popen(command,cwd=app,env=env,stdout=log,stderr=sp.STDOUT);started=True
            elif arm.startswith('cairo'):
                config=app/'config/database.php';source_config=config.read_text()
                reset='true' if arm=='cairo-reset' else 'false'
                for driver_name in ('pgsql','mysql'):
                    marker="'driver'=>'"+driver_name+"',"
                    assert source_config.count(marker)==1,marker
                    source_config=source_config.replace(marker,marker+"\n 'pool'=>['max'=>16,'hold'=>'request','reset'=>"+reset+"],")
                config.write_text(source_config)
                env.update(TENSEKAI_COMPARE_OCTANE='1',TENSEKAI_COMPARE_CAIRO='1',OCTANE_SERVER='cairo',CAIRO_PHP_INI=str(ini),PHPRC=str(ini),GOMAXPROCS=str(len(cpus)-2))
                binary=str(extras/'cairo')
                run([binary,'php','-r',php_cache_code()],cwd=app,env=env)
                cg=pathlib.Path('/sys/fs/cgroup')/name;run(['sudo','-n','mkdir',str(cg)])
                args=[binary,'php','artisan','octane:cairo','--mode=fibers','--workers=4','--concurrency=16','--max-requests=10000000','--host=127.0.0.1','--port=18080','--binary='+binary]
                command=['sudo','-n','-E','bash','-c','cg="$1"; uid="$2"; gid="$3"; shift 3; printf "%s" "$$" > "$cg/cgroup.procs"; exec setpriv --reuid="$uid" --regid="$gid" --init-groups "$@"','bench',str(cg),str(os.getuid()),str(os.getgid()),'taskset','-c',service]+args
                log=(out/f'{rep}-{arm}.log').open('wb');p=sp.Popen(command,cwd=app,env=env,stdout=log,stderr=sp.STDOUT);started=True
            else:
                image='tensekai-compare:franken' if arm.startswith('franken') else 'tensekai-compare:fpm'
                if arm=='roadrunner':
                    image='tensekai-compare:rr'
                    env.update(TENSEKAI_COMPARE_OCTANE='1',OCTANE_SERVER='roadrunner',APP_BASE_PATH='/app',GOMAXPROCS=str(len(cpus)-2))
                    shutil.copy2(extras/'rr',app/'rr')
                    shutil.copyfile(app/'vendor/laravel/octane/src/Commands/stubs/rr.yaml',app/'.rr.yaml')
                if arm=='franken-worker':
                    if framework=='laravel':env.update(TENSEKAI_COMPARE_OCTANE='1',APP_BASE_PATH='/app',MAX_REQUESTS='10000000',OCTANE_SERVER='frankenphp')
                    else:env.update(TENSEKAI_COMPARE_SYMFONY_RUNTIME='1',APP_RUNTIME=r'Symfony\Component\Runtime\SymfonyRuntime',FRANKENPHP_LOOP_MAX='10000000')
                run(docker_base(name+'-warm',app,image,env)+['--entrypoint','php',image,'-r',php_cache_code()])
                # Only generated application-owned writable directories need FPM's
                # identity; never weaken permissions on the source checkout.
                if arm in ('nginx-fpm','apache-fpm'):
                    for writable in (app/'storage',app/'bootstrap/cache'):
                        if writable.exists():run(['sudo','-n','chown','-R','33:33',str(writable)])
                common=docker_base(name,app,image,env)
                if arm.startswith('franken'):
                    caddy=root/'Caddyfile';worker=arm=='franken-worker'
                    caddy.write_text('{\n auto_https off\n admin off\n frankenphp {\n num_threads '+str(1 if worker else 4)+'\n max_threads '+str(5 if worker else 4)+'\n'+(' worker /app/public/index.php 4\n' if worker else '')+' }\n}\nhttp://127.0.0.1:18080 {\n root * /app/public\n php_server\n}\n')
                    common+=['--volume',f'{caddy}:/etc/caddy/Caddyfile:ro',image]
                elif arm=='roadrunner':
                    common+=['--entrypoint','php',image,'artisan','octane:start','--server=roadrunner','--host=127.0.0.1','--port=18080','--rpc-port=16001','--workers=4','--max-requests=10000000']
                elif arm=='apache-fpm':
                    common+=[image,'sh','-ec','php-fpm -D; exec apache2ctl -D FOREGROUND']
                else:common+=[image]
                run(common[:2]+['-d']+common[3:]);started=True;cg=docker_group(name)
            deadline=time.monotonic()+120
            while True:
                assert time.monotonic()<deadline,(arm,'startup')
                if p:assert p.poll() is None,(arm,p.returncode)
                else:assert cmd('docker','inspect','-f','{{.State.Running}}',name)=='true'
                try:
                    data,headers=get('/probe?bench=1')
                    assert json.loads(data)==probe,(arm,data)
                    assert ('x-tensei-world' in headers)==(mode=='isekai' and arm.startswith('tensekai')),headers
                    break
                except OSError:time.sleep(.15)
            jit=json.loads(get('/__jit')[0]);assert jit['opcache'] and jit['jit']['enabled'] and jit['jit']['on'],(arm,jit)
            for i in range(6):
                identity='release-'+str(i) if i%2 else None
                hdr={'X-Fixture-Identity':identity,'Cookie':'fixture='+identity} if identity else {}
                actual=json.loads(get('/probe?bench=1',headers=hdr)[0])
                assert actual=={k:identity if k not in ('boot','autoload') else None for k in probe},(arm,actual)
            if arm.startswith('tensekai'):
                for _ in range(3):
                    data,_=get('/__db_pool_isolation','POST')
                    assert json.loads(data)['clean'] is True,(arm,'native pool isolation')
                data,_=get('/__db_rollback','POST')
                assert json.loads(data)['rollback'] is True,(arm,'native rollback')
                if driver=='mysql':
                    data,_=get('/__db_connector_baseline')
                    assert json.loads(data)['clean'] is True,(arm,'native connector baseline')
                db_clean()
            for method,path,expected in routes:
                raw,_=get(path,method);assert json.loads(raw)==expected,(arm,path,raw[:300])
                expected_wire=raw.decode()
                load(path,method,expected_wire,1 if smoke else 3)
                db_before=database_counters()
                before=cg_cpu(cg);values=load(path,method,expected_wire,2 if smoke else 10);after=cg_cpu(cg)
                if driver=='postgres':time.sleep(1.1)
                db_after=database_counters()
                values['database_counter_delta']={k:int(v)-int(db_before.get(k,0)) for k,v in db_after.items() if int(v)-int(db_before.get(k,0))!=0}
                print('DB_STATEMENT_EVIDENCE',json.dumps({'arm':arm,'rep':rep,'path':path,'requests':values['requests'],'delta':values['database_counter_delta']}),flush=True)
                values.update(arm=arm,rep=rep,method=method,path=path,cpu_us_per_response=(after-before)/values['requests'],memory=cg_memory(cg))
                rows.append(values);print('FINAL_BENCH_SAMPLE',json.dumps(values),flush=True)
                (out/'samples.json').write_text(json.dumps(rows,indent=2))
                db_clean()
        finally:
            if arm.startswith('tensekai') or arm.startswith('cairo'):
                if p and p.poll() is None:
                    for pid in (cg/'cgroup.procs').read_text().split():os.kill(int(pid),signal.SIGTERM)
                    p.wait(timeout=45)
                if log:
                    log.close()
                    if arm.startswith('tensekai') and driver=='postgres' and mode=='isekai':
                        content=(out/f'{rep}-{arm}.log').read_text(errors='replace')
                        print('\n'.join(l for l in content.splitlines() if any(t in l for t in ('POSTGRES_LIBPQ_POOL_STATS','TENSEKAI_PROBE_SCHEDULER_DRAINED','POSTGRES_ASYNC_RESET_WORKERS','POSTGRES_ASYNC_RESET_PENDING_PEAK','POSTGRES_ASYNC_RESET submitted'))),flush=True)
                        assert re.search(r'POSTGRES_LIBPQ_POOL_STATS created=[1-9]\d* reused=[1-9]\d* reset=[1-9]\d* .*?drained=true',content),'expected native PostgreSQL profile unused'
                        assert re.search(r'TENSEKAI_PROBE_SCHEDULER_DRAINED .*?waits=[1-9]\d*',content),'expected cooperative database wait unused'
                    if p and p.returncode!=0:print((out/f'{rep}-{arm}.log').read_text(errors='replace')[-9000:],flush=True)
                if cg:run(['sudo','-n','rmdir',str(cg)])
                if p:assert p.returncode==0 or (arm.startswith('cairo') and p.returncode in (-15,143)),(arm,p.returncode)
            elif started:
                # Capture logs before removing the disposable container.
                run(['docker','stop','-t','20',name],timeout=35)
                with (out/f'{rep}-{arm}.log').open('w') as logfile:
                    sp.run(['docker','logs',name],stdout=logfile,stderr=sp.STDOUT,timeout=20,check=True)
                run(['docker','rm',name],timeout=25)
            run(['sudo','-n','chown','-R',f'{os.getuid()}:{os.getgid()}',str(root)])
            shutil.rmtree(root)
summary=[]
for case in rows:
    baseline=next(x for x in rows if x['arm']=='tensekai' and x['rep']==case['rep'] and x['path']==case['path'])
    case['paired_rps_ratio_to_tensekai']=case['rps']/baseline['rps']
for arm in arms:
    for method,path,_ in routes:
        values=[x for x in rows if x['arm']==arm and x['path']==path];assert len(values)==reps
        med=lambda key:statistics.median(v[key] for v in values)
        summary.append(dict(arm=arm,path=path,rps=med('rps'),p50_us=med('p50_us'),p95_us=med('p95_us'),p99_us=med('p99_us'),cpu_us_per_response=med('cpu_us_per_response'),pss_kib=statistics.median(v['memory']['pss_kib'] for v in values),cgroup_peak_bytes=max(v['memory']['cgroup_peak_bytes'] for v in values),requests=sum(v['requests'] for v in values),errors=sum(v['bad'] for v in values),paired_rps_ratio_to_tensekai=med('paired_rps_ratio_to_tensekai')))
result=dict(core_sha=json.loads((runtime/'release-manifest.json').read_text())['release'],adapter_sha=(out/'adapter-sha.txt').read_text().strip(),framework=framework,driver=driver,mode=mode,reference_sha=json.loads((reference/'release-manifest.json').read_text())['release'],profile='Stock warm Laravel routes; baseline four reset workers, candidate sixteen reset workers, candidate plus native bound unnamed queries; all mandatory full reset',added_db_delay_us=int(delay),concurrency=64,repetitions=reps,smoke_only=smoke,service_cpus=service,load_cpu=loadcpu,database_cpu=dbcpu,summary=summary)
(out/'samples.json').write_text(json.dumps(rows,indent=2))
(out/'summary.json').write_text(json.dumps(result,indent=2));print('TENSEKAI_FINAL_MATCHED_REPORT',json.dumps(result),flush=True)
