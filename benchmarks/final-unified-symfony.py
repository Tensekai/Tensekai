#!/usr/bin/env python3
"""Same-run SQL comparison. Actual PGO core, original native dispatch, real
Laravel Eloquent/Symfony Doctrine controllers. No cached response, and
independent server process/generation per sample."""
import contextlib, http.client, json, os, pathlib, re, shutil, signal, statistics, subprocess as sp, sys, tempfile, time, traceback
ROOT=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'experiments/isekai-memory'))
from service_metrics import snapshot,delta
framework,driver=sys.argv[1:3]
runtime,source,bootstrap,cairo,out=map(lambda x:pathlib.Path(x).resolve(),sys.argv[3:8])
assert os.environ.get('GITHUB_ACTIONS')=='true'
assert framework in ('laravel','symfony') and driver in ('mysql','postgres','none')
no_db=driver=='none'
out.mkdir(parents=True,exist_ok=True)
base=dict(os.environ,APP_ENV='testing' if framework=='laravel' else 'prod',APP_DEBUG='false' if framework=='laravel' else '0',APP_KEY='base64:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=',SESSION_DRIVER='array',CACHE_STORE='array',LOG_CHANNEL='stderr',SAKER_FIXTURE_DB='0' if no_db else '1',SAKER_FIXTURE_DB_ENGINE=driver)
for k in list(base):
    if k.startswith(('TENSEI_','TENSEKAI_','PHRUNNER_','SAKER_COMPARE_','OCTANE_','CAIRO_')):base.pop(k)
base.update(SAKER_FIXTURE_LOCAL_APP='0',SAKER_SYMFONY_LOCAL='0',SAKER_COMPARE_OCTANE='0',SAKER_COMPARE_CAIRO='0',SAKER_COMPARE_SYMFONY_RUNTIME='0',PHP_INI_SCAN_DIR='',USE_ZEND_ALLOC='1')
cpus=sorted(os.sched_getaffinity(0)); assert len(cpus)>=4
latency_us=int(os.environ.get('SQL_DELAY_US','0'))
assert latency_us in (0,100,500,1000,2000,5000,10000)
worker_sweep=os.environ.get('SQL_WORKER_SWEEP')=='1'
reactor_sweep=os.environ.get('SQL_REACTOR_SWEEP')=='1'
local_sweep=os.environ.get('SQL_LOCAL_SWEEP')=='1'
combined_sweep=os.environ.get('SQL_COMBINED_REACTOR_SWEEP')=='1'
classic_sweep=os.environ.get('SQL_CLASSIC_SWEEP')=='1'
official_sweep=os.environ.get('SQL_OFFICIAL_SWEEP')=='1'
final_sweep=os.environ.get('SQL_FINAL_SWEEP')=='1'
optimization_sweep=os.environ.get('SQL_OPTIMIZATION_SWEEP')=='1'
candidate_sweep=os.environ.get('SQL_CANDIDATE_SWEEP')=='1'
profile_only=os.environ.get('SQL_PROFILE_ONLY')=='1'
release_sweep=os.environ.get('SQL_RELEASE_MATRIX')=='1'
compare_owners=os.environ.get('SQL_COMPARE_OWNERS')=='1'
historic_runtime=pathlib.Path(os.environ['SQL_HISTORIC_RUNTIME']).resolve() if 'SQL_HISTORIC_RUNTIME' in os.environ else None
repetitions=4
stage_diag=False
final_matrix=True
smoke=os.environ.get('SQL_FINAL_SMOKE')=='1'
exact_pair=os.environ.get('SQL_EXACT_PAIR')=='1'
pure_diag=os.environ.get('SQL_DIAG_PURE')=='1'
baseline_runtime=pathlib.Path(os.environ['SQL_BASELINE_RUNTIME']).resolve() if release_sweep else None
pgo_training=os.environ.get('SQL_PGO_STAGE')=='training'
assert not pgo_training or not (candidate_sweep or profile_only or release_sweep)
optimization_flags={
    'handoff':'TENSEKAI_CI_FUSED_WAIT_HANDOFF',
    'arena':'TENSEKAI_CI_REUSE_HEADER_ARENA',
    'checkout':'TENSEKAI_CI_PDO_CHECKOUT_FAST',
    'pooldemand':'TENSEKAI_CI_POOL_DEMAND',
    'fiberwait':'TENSEKAI_CI_MEASURE_FIBER_WAIT',
}
dedicated=os.environ.get('SQL_DEDICATED_CPUS')=='1'
if dedicated:
    # Four-core runners: two service CPUs (four owners unchanged), one load,
    # one DB. On larger runners retain four service CPUs.
    nsvc=min(8 if worker_sweep else 4,len(cpus)-2)
    service=','.join(map(str,cpus[:nsvc]));loadcpu=str(cpus[nsvc]);dbcpu=','.join(map(str,cpus[nsvc+1:]))
    if not no_db:sp.run(['docker','update','--cpuset-cpus='+dbcpu,'saker-fixture-db'],check=True)
else:
    service=','.join(map(str,cpus[:4]));loadcpu=','.join(map(str,cpus[4:8] or cpus[:4]));dbcpu=None
if no_db:dbcpu=None
port=18080; name='tensekai-sql-reference'
print('SQL_AFFINITY',service,loadcpu,'shared',bool(set(service.split(','))&set(loadcpu.split(','))),flush=True)
compact=lambda row:json.dumps(row,separators=(',',':'))
nodb=({'identity':None,'scope':None,'cookie':None,'header':None,'boot':None,'autoload':None} if framework=='laravel' else {'identity':None,'header':None,'cookie':None,'boot':None,'autoload':None})
user_expected='{"id":42,"name":"Author 42"}'
search_expected=compact([dict(id=i,title='Post '+str(i),author='Author '+str((i-1)%100+1)) for i in range(100,125)])
cases=[('GET','/probe?bench=1',compact(nodb)),('GET','/db/get-pdo','{"ok":true}'),
       ('GET','/db/connect','{"ok":true}'),('GET','/db/user',user_expected),('GET','/db/user-raw',user_expected),
       ('GET','/db/search',search_expected),('GET','/db/search-raw',search_expected),('POST','/db/crud','{"ok":true}')]
workloads={'/probe?bench=1':'no_sql','/db/get-pdo':'pdo_checkout_no_application_sql','/db/connect':'select_1',
           '/db/user':'framework_user','/db/user-raw':'pdo_user','/db/search':'framework_search',
           '/db/search-raw':'pdo_search','/db/crud':'transactional_crud'}
if no_db:cases=cases[:1]
wide_sweep=os.environ.get('SQL_WIDE_SWEEP')=='1'
concurrencies=(1,64,128) if reactor_sweep else (1,64,128,256) if worker_sweep else ((1,64,128) if wide_sweep else (1,64))
if final_matrix or stage_diag or candidate_sweep or profile_only or pgo_training:concurrencies=(64,)
if smoke and not no_db:cases=[case for case in cases if case[1]=='/db/user']
if pgo_training:
    training_workloads={'no_sql','select_1','framework_user','framework_search'}
    cases=[case for case in cases if workloads[case[1]] in training_workloads]
# Variant selection must ignore comparison-only suffixes. Otherwise a
# reference or smaller pool silently selects a different reset/scheduler.
def arm_config(arm):
    config = arm
    modifiers = set()
    while True:
        stem, sep, suffix = config.rpartition('-')
        if not sep or (suffix not in optimization_flags and suffix not in {'reference','routecache','p32','p128','w8','control','zendfiber','ownedbody','nextcombined','archive','fresh','registered','metadata','optimized','front','frontwarm','frontprod','frontoff','frontold'}):
            break
        assert suffix not in modifiers, arm
        modifiers.add(suffix)
        config = stem
    assert not {'p32','p128'} <= modifiers, arm
    assert len(modifiers & optimization_flags.keys())<=1, arm
    return config, modifiers

def arm_workers(arm):return 8 if 'w8' in arm_config(arm)[1] else 4
def arm_pool_limit(arm):
    mods=arm_config(arm)[1]
    return 32 if 'p32' in mods else 128 if 'p128' in mods else int(pool_limit)
def arm_width(arm):
    if arm.startswith('tensekai-release-'):return None if classic_sweep else 32
    arm=arm_config(arm)[0]
    match=re.search(r'(?:local|scheduler)4x(4|32)-',arm)
    return int(match[1]) if match else (1 if arm.startswith('tensekai-worker') else None)
def cmd(*args,timeout=60): return sp.check_output(args,text=True,timeout=timeout)
def dbquery(query, admin=False):
    if driver=='mysql':
        return cmd('docker','exec','saker-fixture-db','mysql','-N','-B','-h127.0.0.1','-P13306','-u'+('root' if admin else 'phrunner_ci'),'-p'+('phrunner-ci-root-only' if admin else 'phrunner-ci-test-only'),'phrunner_ci','-e',query)
    return cmd('docker','exec','-e','PGPASSWORD=phrunner-ci-test-only','saker-fixture-db','psql','-w','-h','127.0.0.1','-p','15432','-U','phrunner_ci','-d','phrunner_ci','-Atc',query)
def dbstats():
    if no_db:return ''
    query=("SHOW GLOBAL STATUS WHERE Variable_name IN ('Connections','Com_select','Com_insert','Com_update','Com_delete','Com_commit','Com_rollback','Com_stmt_prepare','Com_stmt_execute','Com_stmt_close','Com_stmt_reset','Threads_connected')" if driver=='mysql' else "SELECT xact_commit,xact_rollback,tup_returned,tup_fetched,tup_inserted,tup_updated,tup_deleted,deadlocks,numbackends,sessions,session_time FROM pg_stat_database WHERE datname=current_database()")
    return dbquery(query,admin=True)
def clean_db():
    if no_db:return
    assert dbquery('SELECT COUNT(*) FROM phrunner_bench_writes').strip()=='0','CRUD residue'
def call(method,path,expect=None,headers=None):
    c=http.client.HTTPConnection('127.0.0.1',port,timeout=15)
    try:
        c.request(method,path,headers={'Accept':'application/json',**(headers or {})})
        r=c.getresponse();body=r.read(); assert r.status==200,(method,path,r.status,body[:350])
        if expect is not None: assert body==expect.encode(),(path,body[:350],expect[:350])
        return json.loads(body),{k.lower():v for k,v in r.getheaders()}
    finally:c.close()
def verify(product=False, pool=False, scheduler=False, actual_front=False):
    for method,path,expected in cases:
        row,h=call(method,path,expected)
        assert ('x-tensei-owner' in h)==product,(path,h)
    if not no_db:assert call('POST','/__db_rollback')[0]['rollback'] is True
    jit=call('GET','/__jit')[0];assert jit['opcache'] and jit['jit']['on'] and jit['jit']['kind']==5,jit
    assert jit['realpath_limit'] in ('4M','4194304') and not jit['open_basedir'],jit
    # PHP expires stale realpath entries during lookup. Occupancy is bounded,
    # not monotonic; the resolved target and populated cache are still required.
    assert jit['realpath_resolved'] and all(0 <= jit[k] <= 4*1024*1024 for k in ('realpath_before','realpath_after')),jit
    assert jit['realpath_after'] > 0,jit
    # The pinned Isekai probe intentionally clears external Zend path entries
    # at capture/restore; zero at entry is expected, unlike persistent peers.
    if product and not actual_front: assert jit['realpath_before']==0,jit
    # The actual adapter may populate realpath entries during dispatch before
    # the controller runs. Check a dedicated unused path across same-world
    # requests instead; native restore still asserts an empty cache at boundary.
    if product:
        path_worlds=set(); repeated_path=False
        for _ in range(32):
            row,h=call('GET','/__native_path_cache')
            key=(h.get('x-tensei-owner'),h.get('x-tensei-world'))
            assert None not in key and row=={'clean':True,'loaded':True},(row,key)
            repeated_path |= key in path_worlds;path_worlds.add(key)
        assert repeated_path,(path_worlds,)
        print('STAGE3_REALPATH_CANARY_OK',sorted(path_worlds),flush=True)
    jit['realpath_policy']='reset-per-world' if product else 'managed-by-runtime'
    for identity in ('alpha',None,'beta',None):
        row,_=call('GET','/probe',headers={'X-Fixture-Identity':identity,'Cookie':'fixture='+identity} if identity else {})
        for k in ('identity','header','cookie'):assert row[k]==identity,(k,row)
        if framework=='laravel':assert row['scope']==identity,row
    if pool and not no_db:
        for _ in range(8):assert call('POST','/__db_pool_isolation')[0]['clean'] is True
    if scheduler and not no_db:assert call('GET','/db/user')[1].get('x-tensei-world') is not None
    clean_db();return jit
pool_limit=os.getenv('SQL_POOL_LIMIT','32')
assert pool_limit in (('32','64','128','256') if driver=='postgres' else ('32','64')),pool_limit
epoch_warmup=os.getenv('SQL_EPOCH_WARMUP')=='1'
if epoch_warmup:assert framework=='symfony' and driver in ('mysql','postgres') and latency_us==0
pool={} if no_db else dict(PHRUNNER_DB_POOL_MAX_TOTAL=pool_limit)
# Frozen scheduler requires an indexed pool even though this fixture runs no SQL.
# A real idle PostgreSQL instance is supplied by the diagnostic workflow.
if no_db and (stage_diag or final_matrix):
    pool=dict(PHRUNNER_DB_POOL_MAX_TOTAL=pool_limit,PHRUNNER_PG_POOL_COUNT='1',PHRUNNER_PG_POOL_1_NAME='framework',PHRUNNER_PG_POOL_1_MAX=pool_limit,PHRUNNER_PG_POOL_1_KEEPALIVE_SECONDS='0',PHRUNNER_PG_POOL_1_DSN='host=127.0.0.1 port=15432 dbname=phrunner_ci sslmode=disable connect_timeout=5 user=phrunner_ci password=phrunner-ci-test-only')
engine='MYSQL' if driver=='mysql' else 'PG';prefix=f'PHRUNNER_{engine}_POOL_1_'
if not no_db:pool.update({f'PHRUNNER_{engine}_POOL_COUNT':'1',prefix+'NAME':'framework',prefix+'MAX':pool_limit,prefix+'KEEPALIVE_SECONDS':'0'})
if driver=='mysql':
    key=cmd('docker','exec','saker-fixture-db','cat','/var/lib/mysql/public_key.pem').replace('\x00','').strip()
    assert re.fullmatch(r'-----BEGIN PUBLIC KEY-----\s+[A-Za-z0-9+/=\s]+?\s+-----END PUBLIC KEY-----',key)
    pool.update({prefix+'UPSTREAM':'127.0.0.1:13306',prefix+'USER':'phrunner_ci',prefix+'DB':'phrunner_ci',prefix+'PASSWORD':'phrunner-ci-test-only',prefix+'RSA_PUBLIC_KEY':key})
elif not no_db:pool[prefix+'DSN']='host=127.0.0.1 port=15432 dbname=phrunner_ci sslmode=disable connect_timeout=5 user=phrunner_ci password=phrunner-ci-test-only' + (' client_encoding=UTF8' if framework=='laravel' else '')
ini_text='''max_execution_time=0
max_input_time=-1
variables_order=GPCS
display_errors=0
log_errors=1
opcache.enable=1
opcache.enable_cli=1
opcache.validate_timestamps=0
opcache.file_update_protection=0
opcache.force_restart_timeout=0
opcache.memory_consumption=128
opcache.protect_memory=0
opcache.jit=tracing
opcache.jit_buffer_size=128M
realpath_cache_size=4M
realpath_cache_ttl=120
session.auto_start=0
memory_limit=128M
'''
def docker_cpu(n):
    raw=cmd('curl','-fsS','--max-time','10','--unix-socket','/var/run/docker.sock','http://localhost/containers/'+n+'/stats?stream=false&one-shot=true')
    stats=json.loads(raw)
    pids=cmd('docker','top',n,'-eo','pid').splitlines()[1:]
    rss=pss=0
    for pid in pids:
        pid=pid.strip()
        assert pid.isdigit(),pid
        data=cmd('sudo','-n','cat',f'/proc/{pid}/smaps_rollup')
        rss+=int(re.search(r'^Rss:\s+(\d+) kB',data,re.M)[1])
        pss+=int(re.search(r'^Pss:\s+(\d+) kB',data,re.M)[1])
    assert rss>0 and pss>0
    return dict(cpu_ns=stats['cpu_stats']['cpu_usage']['total_usage'],rss_kib=rss,pss_kib=pss,
                cgroup_memory_kib=stats['memory_stats']['usage']/1024)
@contextlib.contextmanager
def launch(arm,folder,profile=False,syscalls=False):
    folder.mkdir(parents=True,exist_ok=True)
    # Docker can leave Symfony cache directories owned by its own UID.
    # Give every arm/repetition an empty fixture on the disposable runner.
    app=pathlib.Path(tempfile.mkdtemp(prefix='framework-sql-',dir=os.environ['RUNNER_TEMP']))/'app'
    shutil.copytree(source,app)
    arm_bootstrap=bootstrap
    if arm.endswith(('-optimized','-front','-frontwarm','-frontprod','-frontoff')):
        shutil.copyfile(pathlib.Path(os.environ['SQL_OPTIMIZED_ADAPTER'])/'src/SnapshotDispatcher.php',app/'vendor/tensekai/adapter-symfony/src/SnapshotDispatcher.php')
        arm_bootstrap=folder/'optimized-bootstrap.php'
        src=bootstrap.read_text();needle='$serverMetadata)'
        assert src.count(needle)==1
        arm_bootstrap.write_text(src.replace(needle,'$serverMetadata,true)'))
    real_front=arm.endswith(('-front','-frontwarm','-frontprod','-frontoff','-frontold'))
    if real_front:
        # Test the exact pinned package, not the earlier Composer installation
        # with only SnapshotDispatcher replaced. Serve() itself changed.
        if real_front:
            shutil.copytree(pathlib.Path(os.environ['SQL_PREVIOUS_ADAPTER' if arm.endswith('-frontold') else 'SQL_OPTIMIZED_ADAPTER'])/'src',app/'vendor/tensekai/adapter-symfony/src',dirs_exist_ok=True)
        # An ordinary Composer front controller, no external dispatch function
        # or registration wrapper. The app explicitly owns its optional neutral hook.
        front=r"""<?php
declare(strict_types=1);
require_once dirname(__DIR__).'/vendor/autoload.php';
$factory=static function(){require_once dirname(__DIR__).'/Kernel.php';return new FixtureKernel(bin2hex(random_bytes(8)));};
WARMUP
if (\Tensekai\Adapters\Symfony\Symfony::serve($factory, null, $warmup)) return;
$kernel=$factory();$request=\Symfony\Component\HttpFoundation\Request::createFromGlobals();
$response=$kernel->handle($request);$response->send();$kernel->terminate($request,$response);
"""
        warm=r"""$warmup=static function($kernel){
    $container=$kernel->getContainer();
    $container->get('fixture.unreset');$container->get('fixture.state');
    for($i=0;$i<64;$i++){
        [$status,$headers,$body]=\Tensekai\Adapters\Symfony\SnapshotDispatcher::dispatch($kernel,'GET','/probe?bench=1','',[]);
        if($status!==200||$body!=='{"identity":null,"header":null,"cookie":null,"boot":null,"autoload":null}')throw new RuntimeException('neutral prewarm mismatch');
    }
    foreach(['GET','POST'] as $method){
        [$status,$headers,$body]=\Tensekai\Adapters\Symfony\SnapshotDispatcher::dispatch($kernel,$method,'/probe',$method==='POST'?'{}':'',$method==='POST'?[['content-type','application/json']]:[]);
        $row=json_decode($body,true,512,JSON_THROW_ON_ERROR);
        if($status!==200||$row['identity']!==null||$row['header']!==null||$row['cookie']!==null)throw new RuntimeException('neutral input prewarm mismatch');
    }
    [$status,$headers,$body]=\Tensekai\Adapters\Symfony\SnapshotDispatcher::dispatch($kernel,'GET','/__sandbox/prewarm','',[]);
    $row=json_decode($body,true,512,JSON_THROW_ON_ERROR);
    if($status!==200||$row['previous']!==null||$row['identity']!==null||!$row['kernel_binding'])throw new RuntimeException('neutral sandbox prewarm mismatch');
    \Tensekai\Adapters\Symfony\SnapshotDispatcher::dispatch($kernel,'GET','/__jit','',[]);
    $kernel->boot();
    if($container->get('fixture.state')->identity!==null||$container->get('fixture.unreset')->identity!==null||$container->get('request_stack')->getCurrentRequest()!==null)
        throw new RuntimeException('non-neutral baseline');
    error_log("TENSEKAI_FIXTURE_NEUTRAL_WARMUP_OK");
};"""
        (app/'public/index.php').write_text(front.replace('WARMUP',warm if arm.endswith(('-frontwarm','-frontprod','-frontoff','-frontold')) else '$warmup=null;'))
    ini=folder/'php.ini';ini.write_text(ini_text)
    e=base.copy();proc=None;stream=None;tracer=None
    if arm.startswith('tensekai-release-candidate') and (pure_diag or arm.endswith('-legacy')):
        adapter=app/'vendor/tensekai/adapter-symfony/src/SnapshotDispatcher.php'
        body=adapter.read_text()
        anchor='        if($nativeLifecycle&&!'
        assert body.count(anchor)==1
        if pure_diag:
            body=body.replace(anchor, "        if($uri==='/probe?bench=1')return [200,[['Content-Type','application/json']],'"+compact(nodb)+"'];\n"+anchor)
        elif arm.endswith('-legacy'):
            body=body.replace(anchor,"        if($uri==='/probe?bench=1')$serverMetadata=null;\n"+anchor)
        adapter.write_text(body)
    docker=arm.startswith('franken') or arm in ('nginx-fpm','apache-classic')
    promoted=arm.startswith('tensekai-release-')
    product=arm.startswith('tensekai-worker')
    classic=arm.startswith('tensekai-classic') or (promoted and classic_sweep)
    pooled=not no_db and (product or promoted or arm=='tensekai-classic-pool')
    selected_runtime=baseline_runtime if arm=='tensekai-release-baseline' else runtime
    config_arm, modifiers=arm_config(arm)
    if 'archive' in modifiers and not modifiers & {'fresh','registered','metadata','optimized','front','frontwarm','frontprod','frontoff','frontold'}:selected_runtime=historic_runtime
    if arm.endswith('-frontold'):selected_runtime=baseline_runtime
    variant=next((v for v in ('combined','buffers','stack','reset','acquire','adaptive','unused','demand','preborn','lazy','reactor','pressure','grace25','grace75','demand1000','pressure1000','pressuregrace25') if config_arm.endswith('-'+v)),None)
    width=arm_width(arm)
    adaptive=variant in ('adaptive','combined','buffers','stack','reset','acquire','demand','preborn','lazy','reactor','pressure','grace25','grace75','demand1000','pressure1000','pressuregrace25')
    unused=worker_sweep or variant in ('unused','demand','lazy','reactor','pressure','grace25','grace75','demand1000','pressure1000','pressuregrace25')
    arm_base=config_arm.removesuffix('-'+variant) if variant else config_arm
    historic=arm_base.endswith('-historic')
    backend_arm=arm_base.removesuffix('-historic')
    sched=width is not None and width>1
    workers=arm_workers(arm)
    log=folder/'server.log'; started=False
    try:
        if product:
            e.update(pool,TENSEKAI_CI_PROBE_OWNER='1',TENSEI_APP=str(app),TENSEI_BOOTSTRAP=str(bootstrap.with_name('framework-sql-reference.php') if 'reference' in modifiers else arm_bootstrap),
                TENSEI_RESET_MODE='tracked' if historic else 'tracked-verified',TENSEI_TRACKED_EPOCH='128',
                TENSEI_NATIVE_PREFIX='all',TENSEI_SCAN_VEC='128',TENSEI_MAP_COPY='block256',TENSEI_PHASE_TELEMETRY='0',TENSEI_NEUTRAL_BOOT='1',
                TENSEI_MM_SPLIT='0',TENSEI_MM_EXACT='0',TENSEI_MM_CENSUS='0')
            if not no_db:
                e['PHRUNNER_DB_POOL_MAX_TOTAL']=str(arm_pool_limit(arm))
                e[prefix+'MAX']=str(arm_pool_limit(arm))
            if unused and driver=='mysql' and not release_sweep:e['TENSEKAI_CI_UNUSED_MYSQL_RESET']='1'
            if 'routecache' in modifiers and framework=='laravel':
                assert framework=='laravel' and 'reference' not in modifiers
                # Laravel memoizes routes.cached during boot. Check the new
                # artifact in a fresh PHP process before Isekai prewarm.
                php=[str(runtime/'php'),'-c',str(ini),'-r']
                compile_code = r"""require 'vendor/autoload.php';
$app=require 'bootstrap/app.php';
$kernel=$app->make(\Illuminate\Contracts\Console\Kernel::class);
if ($kernel->call('route:cache')!==0) throw new \RuntimeException('Route cache compilation failed: '.$kernel->output());
echo $kernel->output();"""
                compile_result=sp.check_output(php+[compile_code],cwd=app,env=e,text=True,timeout=90)
                (folder/'route-cache-compile.log').write_text(compile_result)
                verify_code = r"""require 'vendor/autoload.php';
$app=require 'bootstrap/app.php';
$app->make(\Illuminate\Contracts\Console\Kernel::class)->bootstrap();
$path=$app->getCachedRoutesPath();
if (!is_file($path) || !$app->routesAreCached()) throw new \RuntimeException('Missing route cache: '.$path);
if (!($app->make('router')->getRoutes() instanceof \Illuminate\Routing\CompiledRouteCollection)) throw new \RuntimeException('Laravel did not load the compiled route collection');
$hash=hash_file('sha256',$path);
if ($hash===false || preg_match('/\A[0-9a-f]{64}\z/',$hash)!==1) throw new \RuntimeException('Invalid route cache SHA-256: '.$path);
printf("ROUTE_CACHE_COMPILED %s\n",$hash);"""
                cache_result=sp.check_output(php+[verify_code],cwd=app,env=e,text=True,timeout=90)
                assert re.fullmatch(r'ROUTE_CACHE_COMPILED [0-9a-f]{64}',cache_result.strip()),cache_result
                (folder/'route-cache.txt').write_text(cache_result)
            if 'routecache' in modifiers and framework=='symfony':
                assert 'reference' not in modifiers
                php=[str(runtime/'php'),'-c',str(ini),'-r']
                compile_code = r"""require 'vendor/autoload.php';
require 'Kernel.php';
$console=new \Symfony\Bundle\FrameworkBundle\Console\Application(new FixtureKernel('route-cache'));
$console->setAutoExit(false);
$input=new \Symfony\Component\Console\Input\ArrayInput(['command'=>'cache:warmup']);
$input->setInteractive(false);
exit($console->run($input));"""
                with (folder/'route-cache-compile.log').open('w') as output:
                    sp.run(php+[compile_code],cwd=app,env=e,stdout=output,stderr=sp.STDOUT,check=True,timeout=90)
                verify_code = r"""require 'vendor/autoload.php';
require 'Kernel.php';
$kernel=new FixtureKernel('route-cache');
$kernel->boot();
$router=$kernel->getContainer()->get('router');
$directory=$router->getOption('cache_dir');
if (!is_string($directory)) throw new \RuntimeException('Symfony routing cache is disabled');
$path=realpath($directory.'/url_matching_routes.php');
if ($path===false || !is_file($path)) throw new \RuntimeException('Missing deploy-time Symfony route cache');
$hash=hash_file('sha256',$path);
if ($hash===false || preg_match('/\A[0-9a-f]{64}\z/',$hash)!==1) throw new \RuntimeException('Invalid Symfony route cache SHA-256');
$matcher=$router->getMatcher();
if (!($matcher instanceof \Symfony\Component\Routing\Matcher\CompiledUrlMatcher) ||
    !in_array($path,get_included_files(),true) || hash_file('sha256',$path)!==$hash) {
    throw new \RuntimeException('Symfony did not load the deploy-time compiled route cache');
}
if (($matcher->match('/probe')['_route']??null)!=='probe') throw new \RuntimeException('Compiled Symfony probe route is missing');
printf("ROUTE_CACHE_COMPILED %s\n",$hash);"""
                cache_result=sp.check_output(php+[verify_code],cwd=app,env=e,text=True,timeout=90)
                assert re.fullmatch(r'ROUTE_CACHE_COMPILED [0-9a-f]{64}',cache_result.strip()),cache_result
                (folder/'route-cache.txt').write_text(cache_result)
            # Only neutral bootstrap metadata may be created before observer admission.
            pre=dict(e)
            if wide_sweep:e['TENSEKAI_CI_HTTP_ADMISSION_HEADROOM']='2' if worker_sweep else '1'
            if profile:
                e['SAKER_ISEKAI_PHASE_PROFILE']='1'
                # The concurrent probe explicitly rejects serial epoch-detail mode.
                # Its own scheduler phase counters remain enabled in profiling runs.
                if not sched:e['TENSEI_DETAIL']='1'
            if sched:
                e.update(TENSEKAI_CI_MULTI_OWNER_SCHEDULER='1',
                         TENSEKAI_PROBE_WAIT_BACKEND='local' if '-local4x' in backend_arm else 'tokio')
                for modifier in modifiers & optimization_flags.keys():e[optimization_flags[modifier]]='1'
                if modifiers & {'zendfiber','nextcombined'}:e['TENSEKAI_CI_ZEND_FIBER_SUSPEND']='1'
                if modifiers & {'ownedbody','nextcombined'}:e['TENSEKAI_CI_OWNED_RESPONSE_BODY']='1'
                if variant in ('reactor','pressure','pressure1000','pressuregrace25'):e['TENSEKAI_PROBE_WAIT_BACKEND']='reactor'
                if variant in ('pressure','pressure1000','pressuregrace25'):e['TENSEKAI_CI_REACTOR_PRESSURE']='1'
                if width!=32 or 'archive' in modifiers:e['TENSEKAI_PROBE_FIBER_SLOTS']=str(width)
                if historic:e['TENSEKAI_PROBE_HISTORIC_SCHEDULER']='1'
                if adaptive:e['TENSEKAI_CI_ADAPTIVE_READY']='1'
                if variant in ('combined','buffers','demand','preborn','lazy','reactor','pressure','grace25','grace75','demand1000','pressure1000','pressuregrace25'):e['TENSEKAI_CI_REUSE_FRAMES']='1'
                if variant in ('combined','stack','demand','preborn','lazy','reactor','pressure','grace25','grace75','demand1000','pressure1000','pressuregrace25'):e['TENSEKAI_CI_REUSE_FIBER_STACK']='1'
                if variant in ('combined','reset','demand','preborn','lazy','reactor','pressure','grace25','grace75','demand1000','pressure1000','pressuregrace25'):
                    e['TENSEKAI_CI_ASYNC_SQL_RESET']='1'
                    if driver=='postgres' and os.getenv('SQL_PG_RESET_WORKERS')=='16':e['TENSEKAI_CI_PG_RESET_WORKERS']='16'
                if variant in ('combined','acquire','demand','preborn','lazy','reactor','pressure','grace25','grace75','demand1000','pressure1000','pressuregrace25'):e['TENSEKAI_CI_COOPERATIVE_ACQUIRE']='1'
                if variant in ('demand','lazy','reactor','pressure','grace25','grace75','demand1000','pressure1000','pressuregrace25'):e['TENSEKAI_CI_DEMAND_IO_US']='1000' if variant in ('demand1000','pressure1000') else '250'
                if variant in ('grace25','grace75','pressuregrace25'):e['TENSEKAI_CI_READY_GRACE_US']='75' if variant=='grace75' else '25'
                if variant=='pressuregrace25':e['TENSEKAI_CI_READY_GRACE_ADAPTIVE']='1'
                if variant=='preborn' or (width==32 and variant in ('demand','reactor','pressure','grace25','grace75','demand1000','pressure1000','pressuregrace25')):e['TENSEKAI_CI_PREBORN_FIBER']='1'
                if profile:e['SAKER_ISEKAI_PHASE_PROFILE']='1'
            (folder/'arm-config.json').write_text(json.dumps(dict(base=config_arm,modifiers=sorted(modifiers),variant=variant,historic=historic,workers=workers,width=width,pool_limit=arm_pool_limit(arm),flags={k:v for k,v in e.items() if k.startswith(('TENSEKAI_CI_','TENSEKAI_PROBE_','TENSEI_RESET_MODE','TENSEI_TRACKED_EPOCH'))}),indent=2))
            sp.run([str(selected_runtime/'php'),'-c',str(ini),'-r','require getenv("TENSEI_BOOTSTRAP");'],cwd=app,env=pre,check=True,timeout=90)
            if not arm.endswith('-archive'):e['TENSEI_REGISTERED_ADAPTER']='1'
            if modifiers&{'metadata','optimized','front','frontwarm','frontprod','frontoff','frontold'}:e['TENSEI_REGISTERED_METADATA']='1'
            if real_front:e['TENSEI_BOOTSTRAP']=str(app/'public/index.php')
            if arm.endswith(('-frontprod','-frontoff','-frontold')):
                for k in list(e):
                    if k.startswith(('TENSEI_','TENSEKAI_CI_','TENSEKAI_PROBE_')) or k=='GITHUB_ACTIONS':e.pop(k)
                (app/'Madosho').write_text('isekai=true\n'+('kage=false\n' if arm.endswith('-frontoff') else '')+'streaming_routes=["/__stream_not_measured"]\n')
                (app/'.phrunner-generation').unlink(missing_ok=True)
        if promoted:
            e.pop('GITHUB_ACTIONS',None)
            e.update(pool)
            if not classic:
                e['TENSEKAI_BENCH_OFFICIAL']='1'
                if profile:e['SAKER_ISEKAI_PHASE_PROFILE']='1'
                if framework=='laravel':
                    # Laravel writes its package/service manifests on the first
                    # kernel boot. Prepare them as deployment metadata, before
                    # the observer watches this fresh fixture. No route cache,
                    # HTTP request, DB prewarm or scheduler override.
                    neutral_boot=r"""require 'vendor/autoload.php';
$app=require 'bootstrap/app.php';
$app->instance('request',\Illuminate\Http\Request::create('/'));
$app->make(\Illuminate\Contracts\Http\Kernel::class)->bootstrap();"""
                    with (folder/'laravel-manifests.log').open('w') as output:
                        sp.run([str(selected_runtime/'php'),'-c',str(ini),'-r',neutral_boot],
                               cwd=app,env=e,stdout=output,stderr=sp.STDOUT,check=True,timeout=90)
                    for manifest in ('packages.php','services.php'):
                        assert (app/'bootstrap/cache'/manifest).is_file(),manifest
                    assert not list((app/'bootstrap/cache').glob('routes*.php'))
            (folder/'runtime-sha.txt').write_text((selected_runtime/'core-sha.txt').read_text())
        if product or classic or promoted:
            if classic:
                # Use the same normal framework controller and ordinary PHP SAPI.
                e.update(SAKER_FIXTURE_LOCAL_APP='1',SAKER_SYMFONY_LOCAL='1')
                if pooled:e.update(pool)
                if profile:e.update(PHRUNNER_SAPI_PROFILE='1',SAKER_ISEKAI_PHASE_PROFILE='1')
            # Classic has no world-count constraint: allow bounded transport overlap
            # at C128 without changing worker count, work or error checks.
            http_budget=512 if classic else workers*32
            cfg=folder/'server.toml';cfg.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads={workers}\nmax_inflight={http_budget}\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\npersistent={str((product and not arm.endswith(('-frontprod','-frontoff','-frontold'))) or (promoted and not classic)).lower()}\n')
            if product and width==32 and 'archive' not in modifiers:
                with cfg.open('a') as toml:toml.write('[php.isekai]\ncount=32\nprewarm=32\n')
            args=[str(selected_runtime/'phrunner'),'--config',str(cfg)]
        elif config_arm=='cairo-world':
            e.update(SAKER_COMPARE_CAIRO='1',CAIRO_HOST='127.0.0.1',CAIRO_PORT=str(port),CAIRO_THREADS=str(workers),CAIRO_IN_FLIGHT='8',CAIRO_POOL='off',CAIRO_WARM='/probe?bench=1',CAIRO_PHP_INI=str(ini))
            args=[str(cairo),'serve',str(app/'server.php'),'--threads',str(workers),'--php-ini',str(ini)]
        elif arm=='cairo-classic':
            e.update(SAKER_FIXTURE_LOCAL_APP='1',SAKER_SYMFONY_LOCAL='1')
            args=[str(cairo),'serve',str(app/'public/index.php'),'--listen',f'127.0.0.1:{port}','--threads',str(workers),'--php-ini',str(ini)]
        elif docker:
            # Use the same absolute path inside references so generated framework
            # caches never contain a path from another mount or configuration.
            worker=config_arm=='franken-worker'
            if worker and framework=='laravel':
                e.update(SAKER_COMPARE_OCTANE='1',APP_BASE_PATH='/app',MAX_REQUESTS='10000000',OCTANE_SERVER='frankenphp')
            if worker and framework=='symfony':
                e.update(SAKER_COMPARE_SYMFONY_RUNTIME='1',FRANKENPHP_RESET_KERNEL='0',FRANKENPHP_LOOP_MAX='10000000',APP_RUNTIME=r'Symfony\Component\Runtime\SymfonyRuntime')
            if not worker:e.update(SAKER_FIXTURE_LOCAL_APP='1',SAKER_SYMFONY_LOCAL='1')
            # FPM user must be able to write app-owned storage/metadata.
            for writable in (app/'storage',app/'bootstrap/cache'):
                if writable.exists():
                    writable.chmod(0o777)
                    for p in writable.rglob('*'):p.chmod(0o777 if p.is_dir() else 0o666)
            common=['docker','run','-d','--name',name,'--network','host','--cpuset-cpus='+service,'-v',f'{app}:/app','-v',f'{ini}:/usr/local/etc/php/conf.d/zzzz-tensekai.ini:ro']
            # Forward application settings only; no runner authentication or secrets.
            for k,v in e.items():
                if k.startswith(('SAKER_','APP_','SESSION_','CACHE_','LOG_','OCTANE_','FRANKENPHP_','MAX_REQUESTS')):common+=['-e',f'{k}={v}']
            if arm=='apache-classic':
                cfg=folder/'apache.conf';cfg.write_text('Listen 127.0.0.1:18080\n<VirtualHost 127.0.0.1:18080>\nDocumentRoot /app/public\nProxyTimeout 15\n<Directory /app/public>\nAllowOverride None\nRequire all granted\nDirectoryIndex index.php\nFallbackResource /index.php\n</Directory>\n<FilesMatch "\\.php$">\nSetHandler "proxy:fcgi://127.0.0.1:19000"\n</FilesMatch>\n</VirtualHost>\n')
                fpm=folder/'apache-fpm.conf';fpm.write_text('[www]\nlisten=127.0.0.1:19000\npm=static\npm.max_children=4\npm.max_requests=0\nclear_env=no\ncatch_workers_output=yes\n')
                common+=['-v',f'{cfg}:/etc/apache2/sites-enabled/000-default.conf:ro','-v',f'{fpm}:/usr/local/etc/php-fpm.d/zzzz-benchmark.conf:ro','saker-competitive-apache']
            elif arm=='nginx-fpm':
                fpm=folder/'fpm.conf';fpm.write_text('[www]\nlisten=127.0.0.1:19000\npm=static\npm.max_children=4\npm.max_requests=0\nclear_env=no\ncatch_workers_output=yes\n')
                cfg=folder/'nginx.conf';shutil.copyfile(ROOT/'benchmark-preflight/docker/nginx.conf',cfg)
                common+=['-v',f'{fpm}:/usr/local/etc/php-fpm.d/zzzz-benchmark.conf:ro','-v',f'{cfg}:/etc/nginx/nginx.conf:ro','saker-competitive-fpm']
            else:
                cfg=folder/'Caddyfile';cfg.write_text('{\n auto_https off\n admin off\n frankenphp {\n num_threads '+str(1 if worker else workers)+'\n max_threads '+str(workers+int(worker))+'\n'+(' worker /app/public/index.php '+str(workers)+'\n' if worker else '')+' }\n}\nhttp://127.0.0.1:18080 {\n root * /app/public\n php_server\n}\n')
                common+=['-v',f'{cfg}:/etc/caddy/Caddyfile:ro','saker-competitive-franken']
            cmd(*common);started=True
        else:raise AssertionError(arm)
        if not docker:
            stream=log.open('w');proc=sp.Popen(['taskset','-c',service,*args],cwd=app,env=e,stdout=stream,stderr=sp.STDOUT);started=True
        until=time.monotonic()+(240 if width==32 else 120)
        while time.monotonic()<until:
            if proc:assert proc.poll() is None,(arm,log.read_text()[-6000:])
            else:assert cmd('docker','inspect','-f','{{.State.Running}}',name).strip()=='true',arm
            try:call('GET','/__jit');break
            except OSError:time.sleep(.2)
        else:raise RuntimeError('readiness timeout')
        if syscalls:
            pid=cmd('docker','inspect','-f','{{.State.Pid}}',name).strip() if docker else str(proc.pid)
            tracer=sp.Popen(['sudo','-n','timeout','-k','3s','-s','INT','8s','strace','-f','-c',
                             '-p',pid,'-o',str(folder/'syscalls.txt')])
        def read_cpu():return docker_cpu(name) if docker else snapshot(proc.pid)
        def cpu_cost(a,b,n):return (b['cpu_ns']-a['cpu_ns'])/n/1000 if docker else delta(a,b,n)['cpu_us_per_response']
        yield read_cpu,cpu_cost,product,sched and not promoted
    finally:
        if docker and started:
            sp.run(['docker','stop','-t','20',name],capture_output=True,timeout=35)
            ret=sp.run(['docker','logs',name],capture_output=True,text=True,timeout=30)
            log.write_text(ret.stdout+ret.stderr)
            sp.run(['docker','rm','-f',name],capture_output=True,timeout=30)
        elif proc:
            if proc.poll() is None:proc.send_signal(signal.SIGTERM)
            try:proc.wait(timeout=60)
            except sp.TimeoutExpired:proc.kill();proc.wait();raise
            finally:stream.close()
            assert proc.returncode==0,(arm,proc.returncode,log.read_text()[-6000:])
        if tracer:
            assert tracer.wait(timeout=12) in (0,124) and (folder/'syscalls.txt').stat().st_size>0,arm
        if promoted and not classic and started:
            output=log.read_text()
            if arm.startswith('tensekai-release-candidate'):
                # The tested production binary must select the Composer
                # registered buffered owner without an experimental selector.
                assert 'TENSEKAI_CORE_DEFAULT_ACTIVE source=buffered-adapter' in output,(arm,output[-6500:])
                assert output.count('TENSEKAI_PRODUCTION_BUFFERED_READY owner=')==workers,(arm,output[-6500:])
                assert output.count('ISEKAI_PRODUCTION_REACTOR owner=')==workers,(arm,output[-6500:])
                drains=re.findall(r'TENSEKAI_PROBE_SCHEDULER_DRAINED owner=(\d+) width=(\d+) admitted=(\d+) completed=(\d+) abandoned=(\d+) waits=(\d+) cancelled=(\d+)',output)
                assert len(drains)==workers and all(int(w)==32 and int(a)==int(c) and int(ab)==int(ca)==0 for _,w,a,c,ab,_,ca in drains),(arm,drains)
                assert sum(int(waits) for _,_,_,_,_,waits,_ in drains)==0 if no_db else (latency_us==0 or sum(int(waits) for _,_,_,_,_,waits,_ in drains)>0),(arm,drains)
                verification=re.findall(r'TENSEI_RESTORE_VERIFY owner=(\d+) interval=(\d+) step=(\d+) full_mode=(\d+) requests=(\d+) complete=(\d+) rearms=(\d+)',output)
                assert len(verification)==workers and all(int(i)==1024 and int(s)==1 and int(f)==0 and 0<int(k)<=int(n) for _,i,s,f,n,k,_ in verification),(arm,verification)
                worlds=re.findall(r'TENSEKAI_PROBE_SCHEDULER_WORLD owner=(\d+) slot=(\d+) restores=(\d+) rearmed=(\d+)',output)
                assert len(worlds)==workers*32 and all(int(k)==int(n)//128 for _,_,n,k in worlds),(arm,worlds)
                if not no_db:
                    marker='MYSQL_NATIVE_ASYNC_RESET' if driver=='mysql' else 'POSTGRES_ASYNC_RESET'
                    completed=re.search(marker+r' submitted=(\d+) completed=(\d+)',output)
                    assert completed and int(completed[1])>0 and completed[1]==completed[2],(arm,output[-6500:])
                    if driver=='postgres':
                        assert re.search(r'POSTGRES_FIFO_WAITERS .*remaining=0',output),(arm,output[-6500:])
            else:
                assert 'TENSEKAI_CORE_DEFAULT_ACTIVE source=native-adapter' in output,(arm,output[-6500:])
                assert output.count('ISEKAI_WARM_FIXED32_DRAINED')==workers,(arm,output[-6500:])
                waits=re.findall(r'ISEKAI_NATIVE_FD_WAITS owner=\d+ count=(\d+)',output)
                assert len(waits)==workers and (no_db or sum(map(int,waits))>0),(arm,waits,output[-6500:])
        if (classic or promoted) and pooled and started and log.exists():
            marker='MYSQL_NATIVE_STATS' if driver=='mysql' else 'POSTGRES_LIBPQ_POOL_STATS'
            assert re.search(marker+r' created=\d+ reused=[1-9]\d* reset=[1-9]\d* .*?drained=true',log.read_text()),(arm,'missing Classic native pool proof')
        if product and started and log.exists():
            output=log.read_text()
            if 'handoff' in modifiers:
                handoffs=re.findall(r'TENSEKAI_PROBE_FUSED_WAIT_HANDOFF owner=\d+ waits=(\d+)',output)
                assert len(handoffs)==workers and sum(map(int,handoffs))>0,(arm,handoffs)
            if modifiers & {'zendfiber','nextcombined'}:
                native=re.findall(r'TENSEKAI_PROBE_ZEND_SUSPEND owner=\d+ waits=(\d+)',output)
                assert len(native)==workers and sum(map(int,native))>0,(arm,native)
            if modifiers & {'ownedbody','nextcombined'}:
                body_pools=re.findall(r'TENSEKAI_PROBE_BODY_POOL owner=\d+ reused=(\d+) allocated=(\d+)',output)
                assert len(body_pools)==workers and sum(int(n) for n,_ in body_pools)>0,(arm,body_pools)
            if 'arena' in modifiers:
                arenas=re.findall(r'TENSEKAI_PROBE_HEADER_ARENA owner=\d+ requests=([1-9]\d*)',output)
                assert len(arenas)==workers,(arm,arenas)
            if 'fiberwait' in modifiers:
                measured=re.findall(r'TENSEKAI_PROBE_FIBER_WAIT owner=\d+ measured=(\d+) slow=(\d+)',output)
                assert len(measured)==workers and sum(int(n) for n,_ in measured)>0,(arm,measured)
                if latency_us==5000:assert sum(int(n) for _,n in measured)>0,(arm,measured)
            if wide_sweep:assert f'TENSEKAI_PROBE_HTTP_ADMISSION configured={workers*32} effective={512 if worker_sweep else workers*64}' in output,(arm,'missing bounded HTTP admission proof')
            if arm.endswith(('-frontprod','-frontoff','-frontold')):
                assert 'TENSEKAI_CORE_DEFAULT_ACTIVE source=registered-snapshot' in output,(arm,'actual Madosho production selection not proven')
                assert 'TENSEKAI_SNAPSHOT_DECLARED adapter=symfony' in output,(arm,'official Composer entrypoint not proven')
                canonical=re.findall(r'TENSEKAI_SNAPSHOT_CANONICAL_ABI owner=(\d+) enabled=(\d+)',output)
                assert len(canonical)==workers and all(int(state)==1 for _,state in canonical),(arm,canonical)
                print('STAGE5_NEGOTIATED_OWNERS',arm,canonical,flush=True)
                assert output.count('TENSEKAI_KAGE_BASELINE owner=')==(0 if arm.endswith('-frontoff') else workers*width),(arm,'typed Kage selection mismatch')
                if exact_pair or not arm.endswith('-frontold'):
                    choices={int(o):(int(w),int(b),int(old)) for o,w,b,old in re.findall(r'TENSEKAI_PREFERRED_IDLE_WORLD owner=(\d+) slot=(\d+) bytes=(\d+) original_slot0_bytes=(\d+)',output)}
                    assert set(choices)==set(range(workers)) and all(0<=w<width and b<=old for w,b,old in choices.values()),(arm,choices)
                    restore_counts={(int(o),int(w)):int(n) for o,w,n in re.findall(r'TENSEKAI_PROBE_SCHEDULER_WORLD owner=(\d+) slot=(\d+) restores=(\d+)',output)}
                    assert all(restore_counts.get((o,w),0)>0 for o,(w,_,_) in choices.items()),(arm,choices,restore_counts)
                    print('TENSEKAI_PREFERRED_IDLE_PROOF',arm,choices,flush=True)
            if arm.endswith(('-frontwarm','-frontprod','-frontoff','-frontold')):
                assert output.count('TENSEKAI_FIXTURE_NEUTRAL_WARMUP_OK')==workers*width,(arm,'explicit initializer did not run in every world')
            if arm.endswith('-front'):
                assert 'TENSEKAI_FIXTURE_NEUTRAL_WARMUP_OK' not in output,arm
            for line in output.splitlines():
                if line.startswith(('TENSEI_HTTP_OWNER_DRAINED','TENSEI_HTTP_PROFILE','TENSEI_TRACKED_PROFILE','TENSEI_EPOCH_PROFILE','TENSEI_MAP_PROFILE','TENSEI_RESTORE_PHASE')):
                    print('STAGE3_PHASE',arm,line,flush=True)
            assert output.count('TENSEI_HTTP_OWNER_DRAINED')==workers,(arm,output[-8000:])
            assert output.count('TENSEI_TRACKED_PROFILE mode='+('tracked ' if historic else 'tracked-verified '))==workers,(arm,output[-8000:])
            marker='MYSQL_NATIVE_STATS' if driver=='mysql' else 'POSTGRES_LIBPQ_POOL_STATS'
            if not no_db:assert re.search(marker+r' created=\d+ reused=[1-9]\d* reset=[1-9]\d* .*?drained=true',output),(arm,'no native pool proof')
            if not no_db and variant in ('combined','reset','demand','preborn','lazy','reactor','pressure','grace25','grace75','demand1000','pressure1000','pressuregrace25'):
                marker='MYSQL_NATIVE_ASYNC_RESET' if driver=='mysql' else 'POSTGRES_ASYNC_RESET'
                m=re.search(marker+r' submitted=(\d+) completed=(\d+)',output)
                assert m and int(m[1])>0 and m[1]==m[2],(arm,'async reset missing/incomplete',output[-8000:])
                if driver=='postgres':
                    assert re.search(r'POSTGRES_FIFO_WAITERS peak=\d+ grants=\d+ cancelled=\d+ remaining=0',output),(arm,'missing FIFO drain')
                if driver=='postgres' and os.getenv('SQL_PG_RESET_WORKERS')=='16':
                    assert 'POSTGRES_ASYNC_RESET_WORKERS index=1 count=16' in output,(arm,'reset worker proof missing')
                    assert re.search(r'POSTGRES_ASYNC_RESET_PENDING_PEAK \d+',output),(arm,'reset backlog proof missing')
            if variant in ('combined','buffers','demand','preborn','lazy','reactor','pressure','grace25','grace75','demand1000','pressure1000','pressuregrace25'):
                reuse=re.findall(r'TENSEKAI_PROBE_FRAME_REUSE owner=(\d+) slots=(\d+) requests=(\d+)',output)
                assert len(reuse)==workers and all(int(n)>0 and int(w)==width for _,w,n in reuse),(arm,reuse)
            if variant in ('combined','stack','demand','preborn','lazy','reactor','pressure','grace25','grace75','demand1000','pressure1000','pressuregrace25'):
                stack_prewarm=re.findall(r'TENSEKAI_PROBE_STACK_PREWARMED owner=(\d+) slots=(\d+)',output)
                assert len(stack_prewarm)==workers and {(int(o),int(w)) for o,w in stack_prewarm}=={(o,width) for o in range(workers)},(arm,stack_prewarm)
                hits=re.findall(r'TENSEKAI_PROBE_STACK_REUSE owner=(\d+) slots=(\d+) hits=(\d+)',output)
                assert len(hits)==workers and all((variant in ('demand','lazy','reactor','pressure','grace25','grace75','demand1000','pressure1000','pressuregrace25') or int(n)>0) and int(w)==width for _,w,n in hits),(arm,hits)
            if sched:
                if product:
                    if 'archive' in arm_config(arm)[1]:
                        # This exact preserved runtime predates registration logging.
                        # Prove the same owner/world topology from native capture records.
                        registered={(int(o),int(w)) for w,o in re.findall(r'ISEKAI_MEMORY_BASELINE world=(\d+) heap_bytes=\d+ tsrm_bytes=\d+ owner=(\d+)',output)}
                    else:
                        registered={tuple(map(int,m)) for m in re.findall(r'TENSEKAI_STAGE1_REGISTERED owner=(\d+) world=(\d+)',output)}
                    assert registered=={(o,w) for o in range(workers) for w in range(width)},(arm,len(registered),output[-4000:])
                prewarmed=re.findall(r'TENSEKAI_PROBE_PREWARMED owner=(\d+) worlds=(\d+) preborn=(\d+)',output)
                assert len(prewarmed)==workers and {(int(o),int(w)) for o,w,_ in prewarmed}=={(o,width) for o in range(workers)},(arm,prewarmed)
                if variant in ('demand','lazy','reactor','pressure','grace25','grace75','demand1000','pressure1000','pressuregrace25') and width==32:
                    assert all(int(eager)==int(variant in ('demand','reactor','pressure','grace25','grace75','demand1000','pressure1000','pressuregrace25')) for _,_,eager in prewarmed),(arm,prewarmed)
                drains=re.findall(r'TENSEKAI_PROBE_SCHEDULER_DRAINED owner=(\d+) width=(\d+) admitted=(\d+) completed=(\d+) abandoned=(\d+) waits=(\d+) cancelled=(\d+) peak=(\d+)',output)
                assert len(drains)==workers,(arm,'missing drain records',drains)
                records={}
                for owner,w,admit,done,abandon,waits,cancel,peak in map(lambda row:map(int,row),drains):
                    assert owner not in records and w==width and admit==done and abandon==cancel==0 and 0<=peak<=width and (variant in ('demand','lazy','reactor','pressure','grace25','grace75','demand1000','pressure1000','pressuregrace25') or waits>0),(arm,drains)
                    records[owner]=dict(admitted=admit,completed=done,waits=waits,peak=peak)
                assert set(records)==set(range(workers)),records
                worlds=[tuple(map(int,m)) for m in re.findall(r'TENSEKAI_PROBE_SCHEDULER_WORLD owner=(\d+) slot=(\d+) restores=(\d+) rearmed=(\d+)',output)]
                expected={(owner,slot) for owner in records for slot in range(width)}
                # A throughput run must report actual traffic, not force every
                # world to K128. Independent saturation gates exercise every
                # slot across the epoch boundary, including all 32 prewarms.
                assert len(worlds)==len(expected) and {(o,s) for o,s,n,k in worlds if k==n//128}==expected,worlds
                if variant in ('demand','lazy','reactor','pressure','grace25','grace75','demand1000','pressure1000','pressuregrace25'):
                    demand=re.findall(r'TENSEKAI_PROBE_DEMAND owner=(\d+) direct=(\d+) direct_wait=(\d+) wait_ns=(\d+) fiber=(\d+) fiber_suspended=(\d+) direct_cancelled=(\d+)',output)
                    assert len(demand)==workers and sum(int(row[1]) for row in demand)>0,demand
                    (folder/'demand.json').write_text(json.dumps(demand))
                if variant in ('grace25','grace75','pressuregrace25'):
                    grace=re.findall(r'TENSEKAI_PROBE_GRACE owner=(\d+) attempts=(\d+) ready=(\d+) wait_ns=(\d+)',output)
                    assert grace and all(0<=int(h)<=int(a) for _,a,h,_ in grace),(arm,grace)
                    (folder/'grace.json').write_text(json.dumps(grace))
                    print('FRAMEWORK_SQL_GRACE',arm,grace,flush=True)
                if variant in ('pressure','pressure1000','pressuregrace25'):
                    pressure=re.findall(r'TENSEKAI_PROBE_REACTOR_PRESSURE owner=(\d+) min_budget=(\d+) throttled=(\d+)',output)
                    assert len(pressure)==workers and all(4<=int(b)<=width for _,b,_ in pressure),(arm,pressure)
                    (folder/'pressure.json').write_text(json.dumps(pressure))
                    print('FRAMEWORK_SQL_PRESSURE',arm,pressure,flush=True)
                (folder/'scheduler.json').write_text(json.dumps(dict(owners=records,width=width,epoch=128,worlds=worlds,prewarmed=prewarmed,used=sum(n>0 for _,_,n,_ in worlds),k128_covered=sum(n>=128 for _,_,n,_ in worlds))))
            else:
                assert 'TENSEKAI_PROBE_SCHEDULER_DRAINED' not in output,(arm,'unexpected scheduler')

def measure(method,path,expect,c,seconds):
    raw=sp.check_output(['taskset','-c',loadcpu,os.environ['DRAINED_HTTP'],f'http://127.0.0.1:{port}'+path,method,expect,str(c),str(seconds)],text=True,stderr=sp.STDOUT,timeout=seconds+40)
    m=re.search(r'BENCH_METRIC requests=(\d+) checked=(\d+) bad=(\d+) duration_us=(\d+) p50_us=(\d+) p95_us=(\d+) p99_us=(\d+)',raw)
    assert m and 'Socket errors:' not in raw and 'Non-2xx or 3xx responses:' not in raw,raw
    n,checked,bad,d,p50,p95,p99=map(int,m.groups());assert n==checked and n>0 and bad==0,(method,path,c,raw)
    return dict(requests=n,rps=n*1e6/d,p50_ms=p50/1000,p95_ms=p95/1000,p99_ms=p99/1000,errors=0)
arms=(['tensekai-worker-serial4-historic','tensekai-worker-local4x4-historic-demand',
       'tensekai-worker-local4x32-historic-combined','tensekai-worker-local4x32-historic-preborn',
       'tensekai-worker-local4x32-historic-demand','franken-worker'] if wide_sweep else
      ['tensekai-worker-serial4-historic','tensekai-worker-local4x4-historic-adaptive',
       'tensekai-worker-local4x4-historic-combined','tensekai-worker-local4x4-historic-demand','tensekai-worker-local4x4-historic-preborn','franken-worker'])
# Isolate individual changes in the zero-delay job, and exercise the combined
# candidate across the full latency sweep. Every comparison stays within a job.
if not wide_sweep and latency_us==0 and os.getenv('SQL_DEMAND_SWEEP')!='1':
    arms+=['tensekai-worker-local4x4-historic-'+v for v in ('buffers','stack','reset','acquire')]
if wide_sweep and os.getenv('SQL_PDO_FAST_SWEEP')=='1':
    arms.insert(arms.index('franken-worker'),'tensekai-worker-local4x32-historic-lazy')
if framework=='laravel':arms+=['cairo-world']
if worker_sweep:
    # Only matched topology arms here. Timing, fixture, DB capacity and
    # affinity are identical; competitor worker count changes too.
    arms=['tensekai-worker-serial4-historic','tensekai-worker-local4x32-historic-demand','franken-worker']
    if framework=='laravel':arms+=['cairo-world']
    arms += [a+'-w8' for a in arms]
    if combined_sweep:
        arms=['tensekai-worker-serial4-historic','tensekai-worker-local4x32-historic-demand',
              'tensekai-worker-local4x32-historic-reactor','tensekai-worker-local4x32-historic-pressure',
              'tensekai-worker-local4x32-historic-pressure1000','tensekai-worker-local4x32-historic-pressuregrace25','franken-worker']
        if framework=='laravel':arms+=['cairo-world']
    elif local_sweep:
        arms=['tensekai-worker-serial4-historic','tensekai-worker-local4x32-historic-demand',
              'tensekai-worker-local4x32-historic-reactor','tensekai-worker-local4x32-historic-grace25',
              'tensekai-worker-local4x32-historic-grace75','tensekai-worker-local4x32-historic-demand1000','franken-worker']
        if framework=='laravel':arms+=['cairo-world']
    elif reactor_sweep:
        arms=[a for a in arms if a!='tensekai-worker-serial4-historic-w8']
        for variant in ('reactor','pressure'):
            a='tensekai-worker-local4x32-historic-'+variant
            arms.extend([a,a+'-w8'])
    elif driver=='postgres' and latency_us==0 and pool_limit=='64':
        arms.append('tensekai-worker-local4x32-historic-demand-w8-p128')

if classic_sweep:
    arms=['tensekai-classic','franken-classic','nginx-fpm','cairo-classic']
    if final_sweep:arms.insert(1,'tensekai-classic-pool')
elif official_sweep:
    arms=['tensekai-worker-serial4-historic','tensekai-worker-local4x32-historic-demand',
          'tensekai-worker-local4x32-historic-pressuregrace25','franken-worker']
    if framework=='laravel':arms+=['cairo-world']
    if final_sweep:
        # Keep the exact pre-package historical dispatch as matched control.
        arms.insert(1,'tensekai-worker-serial4-historic-reference')
        arms.insert(3,'tensekai-worker-local4x32-historic-demand-reference')
        arms.insert(4,'tensekai-worker-local4x32-historic-pressure')
        arms.insert(5,'tensekai-worker-local4x32-historic-demand-p32')
        if driver=='postgres':arms.insert(6,'tensekai-worker-local4x32-historic-demand-p128')
        if os.getenv('SQL_ROUTE_CACHE_SWEEP')=='1':
            arms.insert(4,'tensekai-worker-local4x32-historic-demand-routecache')

if os.getenv('SQL_ROUTE_CACHE_RETRY')=='1':
    controls=['tensekai-worker-local4x32-historic-demand',
              'tensekai-worker-local4x32-historic-demand-routecache','franken-worker','cairo-world']
    assert framework=='laravel' and all(arm in arms for arm in controls),arms
    arms=controls

if optimization_sweep and not classic_sweep:
    control='tensekai-worker-local4x32-historic-demand'
    arms=[control]+[control+'-'+name for name in optimization_flags]
    if framework=='symfony' or latency_us>0:arms.append(control+'-routecache')
    arms.append('franken-worker')
    if framework=='laravel':arms.append('cairo-world')

if release_sweep:
    if classic_sweep:
        arms=['tensekai-release-baseline','tensekai-release-candidate','franken-classic','nginx-fpm']
    else:
        historic_control='tensekai-worker-serial4-historic-archive' if no_db else 'tensekai-worker-local4x32-historic-reactor-archive'
        verified_control=historic_control.replace('-historic','')
        arms=[historic_control,'tensekai-release-candidate',verified_control,'franken-worker']

if candidate_sweep and not classic_sweep:
    control='tensekai-worker-local4x32-historic-demand'
    arms=[control+'-control',control,control+'-zendfiber',control+'-ownedbody',control+'-nextcombined','franken-worker']

if pgo_training:
    arms=['tensekai-classic-pool','tensekai-worker-local4x32-historic-demand']
if final_matrix:
    control='tensekai-worker-local4x32-historic-reactor-archive'
    if classic_sweep:
        arms=['tensekai-release-baseline','tensekai-release-candidate','franken-classic','nginx-fpm','apache-classic']
    else:
        arms=[control,control+'-frontprod',control+'-frontoff','franken-worker']
if stage_diag:
    assert no_db and framework=='symfony' and release_sweep
    control='tensekai-worker-local4x32-historic-reactor-archive'
    arms=[control,control+'-frontold',control+'-frontprod',control+'-frontoff']
    if pure_diag:
        for fixture in [bootstrap,bootstrap.with_name('framework-sql-reference.php')]:
            src=fixture.read_text()
            loc=src.index('{',src.index('function tensei_http_dispatch('))+1
            src=src[:loc]+"\n    if($uri==='/probe?bench=1')return [200,[['Content-Type','application/json']],'"+compact(nodb)+"'];\n"+src[loc:]
            fixture.write_text(src)


if exact_pair:
    assert release_sweep and final_matrix and not stage_diag and not pure_diag
    control='tensekai-worker-local4x32-historic-reactor-archive'
    arms=['tensekai-release-baseline','tensekai-release-candidate'] if classic_sweep else [control+'-frontold',control+'-frontprod']

rows=[];failures={}
for rep in range(0 if profile_only else 1 if pgo_training else repetitions):
    order=arms[rep%len(arms):]+arms[:rep%len(arms)]
    if rep%2:order=order[::-1]
    for arm in order:
        if arm in failures:continue
        folder=out/f'rep-{rep}-{arm}'
        try:
            clean_db()
            with launch(arm,folder) as (read_cpu,cpu_cost,product,scheduler):
                if epoch_warmup and scheduler:
                    delay=ROOT/'scripts/probe-db-delay.sh'
                    m,route,expected=next(case for case in cases if case[1]=='/db/user')
                    try:
                        sp.run(['bash',str(delay),'apply',driver,'1000'],check=True,timeout=20)
                        measure(m,route,expected,64,15)
                    finally:
                        sp.run(['bash',str(delay),'cleanup'],check=True,timeout=20)
                    # Never include any of this shaped traffic in measured rows.
                    assert 'netem' not in cmd('tc','qdisc','show','dev','lo'), 'warmup delay still active'
                    clean_db()
                jit=verify(product,product or arm.startswith('tensekai-release-') or arm=='tensekai-classic-pool',scheduler,arm.endswith(('-front','-frontwarm','-frontprod','-frontoff','-frontold')))
                # Actual framework dispatch: deliberately contaminate all six
                # superglobal arrays and confirm same-world reuse never leaks.
                if product:
                    seen=set(); repeated=False
                    for n in range(32):
                        token='global-'+str(n)
                        row,h=call('GET','/__native_globals?fresh='+token,headers={'Cookie':'fresh='+token,'X-Global-Probe':token})
                        key=(h.get('x-tensei-owner'),h.get('x-tensei-world'))
                        assert None not in key,(arm,h)
                        repeated |= key in seen;seen.add(key)
                        assert row['clean'],(arm,key,row)
                        if not arm.endswith('-archive'):
                            assert row['query']==token and row['cookie']==token and row['actual']==token and row['method']=='GET' and row['uri']=='/__native_globals?fresh='+token,(arm,row)
                    assert repeated,(arm,seen)
                    print('STAGE2_GLOBAL_RESTORE_OK',arm,'worlds',sorted(seen),flush=True)
                print('FRAMEWORK_SQL_RUNTIME',arm,json.dumps(jit),flush=True)
                (folder/'jit.json').write_text(json.dumps(jit))
                for method,path,expected in cases:
                    for c in concurrencies if rep%2==0 else reversed(concurrencies):
                        measure(method,path,expected,c,1 if pgo_training else 2)
                        dbbefore=dbstats();before=read_cpu()
                        row=measure(method,path,expected,c,2 if pgo_training else 6)
                        after=read_cpu();dbafter=dbstats()
                        for key in ('rss_kib','pss_kib','cgroup_memory_kib'):
                            if key in after:row[key]=after[key]
                        if reactor_sweep and 'task_switches' in before:
                            a=before.get('task_switches',{});b=after.get('task_switches',{})
                            stable=a.keys()&b.keys()
                            row['stable_task_context_switches']=sum(max(0,b[k]-a[k]) for k in stable)
                            row['stable_task_count']=len(stable)
                            row['context_switches_per_response']=row['stable_task_context_switches']/row['requests']
                        row.update(arm=arm,workers=arm_workers(arm),pool_capacity=arm_pool_limit(arm) if arm.startswith("tensekai-worker") or arm.startswith('tensekai-release-') or arm=="tensekai-classic-pool" else None,route=path,workload=workloads[path],worlds_per_owner=arm_width(arm),c=c,repeat=rep,cpu_us_per_response=cpu_cost(before,after,row['requests']),db_before=dbbefore,db_after=dbafter)
                        rows.append(row);print('FRAMEWORK_SQL_SAMPLE',json.dumps(row),flush=True)
                        (out/'samples.json').write_text(json.dumps(rows,indent=2))
                    clean_db()
                verify(product,product or arm.startswith('tensekai-release-') or arm=='tensekai-classic-pool',scheduler,arm.endswith(('-front','-frontwarm','-frontprod','-frontoff','-frontold')))
            clean_db()
        except Exception as exc:
            traceback.print_exc()
            failures[arm]=str(exc);print('FRAMEWORK_SQL_ARM_FAILED',arm,repr(exc),flush=True)
# Profile a fresh process per backend; never mix diagnostic samples into the medians.
diagnostic_arms=[] if candidate_sweep or release_sweep or pgo_training else [a for a in arms if arm_width(a) is not None and arm_width(a)>1]
if compare_owners and not classic_sweep and latency_us==0:
    diagnostic_arms=[a for a in arms if a.startswith('tensekai-') and not a.endswith('-archive')]
if stage_diag or final_matrix:diagnostic_arms=[]
if profile_only:
    diagnostic_arms=(['tensekai-classic-pool','franken-classic'] if classic_sweep else
                     ['tensekai-worker-local4x32-historic-demand','franken-worker'])
for arm in diagnostic_arms:
    if arm in failures:continue
    folder=out/f'diagnostic-{arm}'
    try:
        with launch(arm,folder,profile=True) as (_,_,product,scheduler):
            verify(product,product or arm.startswith('tensekai-release-') or arm=='tensekai-classic-pool',scheduler,arm.endswith(('-front','-frontwarm','-frontprod','-frontoff','-frontold')))
            for method,path,expected in cases:
                measure(method,path,expected,max(concurrencies),5)
            verify(product,product or arm.startswith('tensekai-release-') or arm=='tensekai-classic-pool',scheduler,arm.endswith(('-front','-frontwarm','-frontprod','-frontoff','-frontold')))
        lines=(folder/'server.log').read_text().splitlines()
        phase=[line for line in lines if any(marker in line for marker in (
            'TENSEKAI_PROBE_WAIT_PHASE','ISEKAI_PHASE_PROFILE','PHRUNNER_SAPI_PROFILE',
            'MYSQL_PROXY_PROFILE','POSTGRES_STATEMENT_PROFILE','POSTGRES_RESET_PHASE','TENSEI_HTTP_PROFILE','ISEKAI_SCHEDULER_PHASE'
        ))]
        if arm.startswith('tensekai-worker') and arm_width(arm)>1:
            assert sum('TENSEKAI_PROBE_WAIT_PHASE' in line for line in phase)==arm_workers(arm),phase
        if arm=='tensekai-classic-pool':assert any('PHRUNNER_SAPI_PROFILE' in line for line in phase),phase
        if profile_only:
            with launch(arm,folder.with_name('syscalls-'+arm),syscalls=True):
                method,path,expected=next(case for case in cases if case[1]=='/db/user')
                measure(method,path,expected,64,4)
        (folder/'phase.txt').write_text('\n'.join(phase))
        for line in phase:print(line,flush=True)
    except Exception as exc:
        traceback.print_exc();failures[arm+'-diagnostic']=str(exc)
summary=[]
for arm in arms:
    for _,path,_ in cases:
        for c in concurrencies:
            group=[r for r in rows if (r['arm'],r['route'],r['c'])==(arm,path,c)]
            if arm in failures or len(group)!=(1 if pgo_training else repetitions):continue
            summary.append(dict(arm=arm,workers=arm_workers(arm),pool_capacity=arm_pool_limit(arm) if arm.startswith("tensekai-worker") or arm.startswith('tensekai-release-') or arm=="tensekai-classic-pool" else None,route=path,workload=workloads[path],worlds_per_owner=arm_width(arm),c=c,**{k:statistics.median(r[k] for r in group) for k in ('rps','p50_ms','p95_ms','p99_ms','cpu_us_per_response')},rps_min=min(r['rps'] for r in group),rps_max=max(r['rps'] for r in group),errors=sum(r['errors'] for r in group)))
for item in summary:
    g=[r['context_switches_per_response'] for r in rows if (r['arm'],r['route'],r['c'])==(item['arm'],item['route'],item['c']) and 'context_switches_per_response' in r]
    if len(g)==repetitions:item['context_switches_per_response']=statistics.median(g)
    for key in ('rss_kib','pss_kib','cgroup_memory_kib'):
        values=[r[key] for r in rows if (r['arm'],r['route'],r['c'])==(item['arm'],item['route'],item['c']) and key in r]
        if len(values)==repetitions:item[key]=statistics.median(values)
report=dict(classic_sweep=classic_sweep,official_sweep=official_sweep,combined_sweep=combined_sweep,local_sweep=local_sweep,reactor_sweep=reactor_sweep,framework=framework,driver=driver,concurrencies=concurrencies,owners_per_arm={a:arm_workers(a) for a in arms},http_admission_budget_per_arm={a:(512 if a.startswith('tensekai-classic') or worker_sweep else arm_workers(a)*(64 if wide_sweep else 32)) for a in arms if a.startswith('tensekai-classic') or a.startswith("tensekai-worker")},worlds_per_arm={a:arm_width(a) for a in arms},pool_limit_per_arm={a:arm_pool_limit(a) for a in arms if a.startswith("tensekai-worker") or a=="tensekai-classic-pool"},pg_reset_workers=int(os.getenv('SQL_PG_RESET_WORKERS','4')) if driver=='postgres' else None,epoch_warmup=epoch_warmup,added_db_server_packet_delay_us=latency_us,arms=arms,failures=failures,summary=summary,affinity=dict(service=service,load=loadcpu,database=dbcpu,shared=bool(set(service.split(','))&set(loadcpu.split(',')))),limitations=['Isekai clears native realpath entries on reset; the probe reports occupancy before and after an in-request lookup.','Cairo is an internal performance diagnostic, not equivalent Zend/K128 isolation.','Symfony Cairo worker has no qualified framework adapter; not reported.','All Isekai arms use identical K128 sampled full verification policy; pool size and Classic pool opt-in are explicit independent arms. Worker sweep compares four and eight owners on the same assigned CPUs; eight owners are not necessarily eight cores. Wide sweep uses a matched serial, 4-world demand and 32-world combined/preborn/demand arms (plus matched demand without eager Fiber when enabled); actual occupied/K128-covered counts are separate from startup world count. PDO checkout issues no application SQL but a driver may send setup/reset commands. DB counters include server activity and the measurement client itself. Added delay applies to database server TCP packets only, not HTTP or PHP computation. Diagnostic phase samples are separate from timed runs; Local ready_age measures poll observation-to-resume, not the kernel FD readiness instant.'])
if release_sweep:
    report['pool_limit_per_arm'].update({arm:int(pool_limit) for arm in arms[:2]})
    if no_db:report['pool_limit_per_arm']={}
    report['http_admission_budget_per_arm'].update({arm:512 if classic_sweep else arm_workers(arm)*32 for arm in arms[:2]})
    report['profile']={'php':'8.5.13-zts','opcache_jit':'tracing','realpath_cache_bytes':4194304,'k128':not classic_sweep,'fixed32':not classic_sweep}
    report['runtime_shas']={arm:(historic_runtime if arm.endswith('-archive') else baseline_runtime if arm.endswith('-frontold') or arm=='tensekai-release-baseline' else runtime).joinpath('core-sha.txt').read_text().strip() for arm in arms if arm.startswith('tensekai-')}
    report['limitations']=['Both builds use the same official adapters, preferred warm world and mixed routing. Stage14 only adds native file session lifecycle and SDK hooks. No native session is used by measured NoSQL routes. Exact 957c preserved archive reference; Kage on/off separately.']
    pairs={(r['arm'],r['route'],r['c'],r['repeat']):r for r in rows}
    report['paired_candidate_over_baseline']={}
    for _,route,_ in cases:
        for c in concurrencies:
            for control in (a for a in arms if a=='tensekai-release-baseline' or a.endswith('-archive') or (exact_pair and a.endswith('-frontold'))):
                pair_candidate=next((a for a in arms if a.endswith('-frontprod')),'tensekai-release-candidate') if exact_pair and not classic_sweep else 'tensekai-release-candidate'
                if not all((arm,route,c,i) in pairs for arm in (control,pair_candidate) for i in range(repetitions)):continue
                metrics={}
                for key in ('rps','p95_ms','p99_ms','cpu_us_per_response','rss_kib','pss_kib'):
                    ratios=[pairs[pair_candidate,route,c,i][key]/pairs[control,route,c,i][key] for i in range(repetitions)]
                    metrics[key]=dict(median=statistics.median(ratios),min=min(ratios),max=max(ratios))
                report['paired_candidate_over_baseline'].setdefault(control,{}).setdefault(route,{})[str(c)]=metrics
if exact_pair:report['limitations']=['Exact two package artifacts, same official Composer adapter and fixed request workload. No competitor or additional tuning variant. Historical diagnostic artifact not measured.']
if pgo_training:report['pgo_stage']='training'
(out/'summary.json').write_text(json.dumps(report,indent=2))
print('FRAMEWORK_SQL_SUMMARY',json.dumps(report),flush=True)
if failures:raise SystemExit('Incomplete comparison; valid samples retained')

candidate_arms=['tensekai-release-candidate'] if classic_sweep else [a for a in arms if a.endswith(('-frontprod','-frontoff'))]
baseline_arm='tensekai-release-baseline' if classic_sweep else next(a for a in arms if a.endswith('-frontold' if exact_pair else '-archive'))
competitors=[a for a in arms if not a.startswith('tensekai-')]
by={(r['arm'],r['route'],r['c']):r for r in summary}
cells=[]
for _,route,_ in cases:
    for c in concurrencies:
        base=by[baseline_arm,route,c]
        for arm in candidate_arms:
            row=by[arm,route,c]
            ratios={peer:row['rps']/by[peer,route,c]['rps'] for peer in competitors}
            cells.append(dict(arm=arm,route=route,c=c,checkpoint_rps=base['rps'],candidate_rps=row['rps'],
                checkpoint_ratio=row['rps']/base['rps'],p99_ratio=row['p99_ms']/base['p99_ms'],competitor_rps_ratios=ratios,
                errors=row['errors'],checkpoint_errors=base['errors'],competitor_errors={p:by[p,route,c]['errors'] for p in competitors}))
(out/'final-parity.json').write_text(json.dumps(cells,indent=2))
print('TENSEKAI_FINAL_PARITY',json.dumps(cells),flush=True)
