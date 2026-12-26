#!/usr/bin/env python3
"""Both native SQL pools on the same registered application and same owner."""
import os,sys,pathlib,tempfile,subprocess as sp,time,socket,json,http.client,signal,shutil,base64,concurrent.futures
runtime,source,bootstrap,out=map(lambda x:pathlib.Path(x).resolve(),sys.argv[1:5])
framework=sys.argv[5]
assert framework in ('laravel','symfony')
out.mkdir(parents=True,exist_ok=True)
env={k:v for k,v in os.environ.items() if not k.startswith(('TENSEI_','TENSEKAI_','TENSEKAI_','TENSEKAI_EXPERIMENTAL_','TENSEKAI_COMPARE_')) and k!='GITHUB_ACTIONS'}
env.update(APP_ENV='testing',APP_DEBUG='false',APP_KEY='base64:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=',SESSION_DRIVER='array',CACHE_STORE='array',LOG_CHANNEL='stderr',TENSEKAI_FIXTURE_DB='0',TENSEKAI_FIXTURE_DB_ENGINE='none',PHP_INI_SCAN_DIR='',USE_ZEND_ALLOC='1',TENSEKAI_FIXTURE_LOCAL_APP='0')
INI="max_execution_time=0\nmax_input_time=-1\nvariables_order=GPCS\ndisplay_errors=0\nlog_errors=1\nopcache.enable=1\nopcache.enable_cli=1\nopcache.validate_timestamps=0\nopcache.file_update_protection=0\nopcache.force_restart_timeout=0\nopcache.memory_consumption=128\nopcache.protect_memory=0\nopcache.jit=tracing\nopcache.jit_buffer_size=128M\nrealpath_cache_size=4M\nrealpath_cache_ttl=120\nsession.auto_start=0\nmemory_limit=128M\n"
FRONT="<?php\ndeclare(strict_types=1);\nrequire_once dirname(__DIR__).'/vendor/autoload.php';\n$factory=static function(){\n    $app=require dirname(__DIR__).'/bootstrap/app.php';\n    $app->instance('fixture.boot',bin2hex(random_bytes(8)));\n    $app->instance('fixture.autoload',bin2hex(random_bytes(8)));\n    $app->scoped('fixture.scope',static fn()=>request()->header('X-Fixture-Identity'));\n    return $app;\n};\n$warmup=static function($app,$kernel){\n    for($i=0;$i<64;$i++){\n        [$status,$headers,$body]=\\Tensekai\\Adapters\\Laravel\\SnapshotDispatcher::dispatch($app,$kernel,'GET','/probe?bench=1','',[]);\n        if($status!==200||$body!=='{\"identity\":null,\"scope\":null,\"cookie\":null,\"header\":null,\"boot\":null,\"autoload\":null}')throw new RuntimeException('neutral prewarm mismatch');\n    }\n    [$status,$headers,$body]=\\Tensekai\\Adapters\\Laravel\\SnapshotDispatcher::dispatch($app,$kernel,'GET','/__sandbox/prewarm','',[]);\n    $row=json_decode($body,true,512,JSON_THROW_ON_ERROR);\n    if($status!==200||$row['previous_config']!==null||$row['previous_binding']!==null||$row['identity']!==null||!$row['request_binding']||!$row['application_binding'])throw new RuntimeException('neutral sandbox prewarm mismatch');\n    \\Tensekai\\Adapters\\Laravel\\SnapshotDispatcher::dispatch($app,$kernel,'GET','/__jit','',[]);\n    error_log(\"TENSEKAI_FIXTURE_NEUTRAL_WARMUP_OK\");\n};\nif (\\Tensekai\\Adapters\\Laravel\\Laravel::serve($factory, $warmup)) return;\n$factory()->handleRequest(\\Illuminate\\Http\\Request::capture());\n"
def port():
    with socket.socket() as s:
        s.bind(('127.0.0.1',0));return s.getsockname()[1]
def get(p,path):
    c=http.client.HTTPConnection('127.0.0.1',p,timeout=2)
    try:
        c.request('GET',path,headers={'Connection':'close'})
        r=c.getresponse();return r.status,r.read()
    finally:c.close()
def wait(p,path,value,proc,seconds=60):
    deadline=time.monotonic()+seconds
    while time.monotonic()<deadline:
        assert proc.poll() is None,proc.returncode
        try:
            code,body=get(p,path)
            if code==200 and body==value:return
        except (OSError,http.client.HTTPException):pass
        time.sleep(.15)
    raise AssertionError((p,path,value,'timeout'))
def start(root,p,ini,log,name,threads):
    cfg=out/(name+'.toml')
    cfg.write_text(f'[server]\nlisten="127.0.0.1:{p}"\nphp_threads={threads}\nmax_inflight={threads*32}\n[application]\nroot={json.dumps(str(root))}\n[php]\nini={json.dumps(str(ini))}\npersistent=false\n')
    return sp.Popen([str(runtime/'tensekai-runtime'),'--config',str(cfg)],env=env,stdout=log,stderr=sp.STDOUT)
if framework=='symfony':
    FRONT="<?php\ndeclare(strict_types=1);\nrequire_once dirname(__DIR__).'/vendor/autoload.php';\n$factory=static function(){require_once dirname(__DIR__).'/Kernel.php';return new FixtureKernel(bin2hex(random_bytes(8)));};\n$warmup=static function($kernel){\n    $container=$kernel->getContainer();\n    $container->get('fixture.unreset');$container->get('fixture.state');\n    for($i=0;$i<64;$i++){\n        [$status,$headers,$body]=\\Tensekai\\Adapters\\Symfony\\SnapshotDispatcher::dispatch($kernel,'GET','/probe?bench=1','',[]);\n        if($status!==200||$body!=='{\"identity\":null,\"header\":null,\"cookie\":null,\"boot\":null,\"autoload\":null}')throw new RuntimeException('neutral prewarm mismatch');\n    }\n    foreach(['GET','POST'] as $method){\n        [$status,$headers,$body]=\\Tensekai\\Adapters\\Symfony\\SnapshotDispatcher::dispatch($kernel,$method,'/probe',$method==='POST'?'{}':'',$method==='POST'?[['content-type','application/json']]:[]);\n        $row=json_decode($body,true,512,JSON_THROW_ON_ERROR);\n        if($status!==200||$row['identity']!==null||$row['header']!==null||$row['cookie']!==null)throw new RuntimeException('neutral input prewarm mismatch');\n    }\n    [$status,$headers,$body]=\\Tensekai\\Adapters\\Symfony\\SnapshotDispatcher::dispatch($kernel,'GET','/__sandbox/prewarm','',[]);\n    $row=json_decode($body,true,512,JSON_THROW_ON_ERROR);\n    if($status!==200||$row['previous']!==null||$row['identity']!==null||!$row['kernel_binding'])throw new RuntimeException('neutral sandbox prewarm mismatch');\n    \\Tensekai\\Adapters\\Symfony\\SnapshotDispatcher::dispatch($kernel,'GET','/__jit','',[]);\n    $kernel->boot();\n    if($container->get('fixture.state')->identity!==null||$container->get('fixture.unreset')->identity!==null||$container->get('request_stack')->getCurrentRequest()!==null)\n        throw new RuntimeException('non-neutral baseline');\n    error_log(\"TENSEKAI_FIXTURE_NEUTRAL_WARMUP_OK\");\n};\nif (\\Tensekai\\Adapters\\Symfony\\Symfony::serve($factory, null, $warmup)) return;\n$kernel=$factory();$request=\\Symfony\\Component\\HttpFoundation\\Request::createFromGlobals();\n$response=$kernel->handle($request);$response->send();$kernel->terminate($request,$response);\n"
    env.update(APP_ENV='prod',APP_DEBUG='0')


import re
key=sp.check_output(['docker','exec','tensekai-fixture-mysql','cat','/var/lib/mysql/public_key.pem'],text=True,timeout=10).replace('\x00','').strip()
assert re.fullmatch(r'-----BEGIN PUBLIC KEY-----\s+[A-Za-z0-9+/=\s]+?\s*-----END PUBLIC KEY-----',key)
env.update(TENSEKAI_DB_POOL_MAX_TOTAL='64',TENSEKAI_PG_POOL_COUNT='1',TENSEKAI_PG_POOL_1_NAME='frameworkpg',
           TENSEKAI_PG_POOL_1_MAX='32',TENSEKAI_PG_POOL_1_KEEPALIVE_SECONDS='0',
           TENSEKAI_PG_POOL_1_DSN='host=127.0.0.1 port=15432 dbname=tensekai_ci sslmode=disable connect_timeout=5 user=tensekai_ci password=tensekai-runtime-ci-test-only',
           TENSEKAI_MYSQL_POOL_COUNT='1',TENSEKAI_MYSQL_POOL_1_NAME='frameworkmysql',TENSEKAI_MYSQL_POOL_1_MAX='32',
           TENSEKAI_MYSQL_POOL_1_KEEPALIVE_SECONDS='0',TENSEKAI_MYSQL_POOL_1_UPSTREAM='127.0.0.1:13306',
           TENSEKAI_MYSQL_POOL_1_USER='tensekai_ci',TENSEKAI_MYSQL_POOL_1_DB='tensekai_ci',
           TENSEKAI_MYSQL_POOL_1_PASSWORD='tensekai-runtime-ci-test-only',TENSEKAI_MYSQL_POOL_1_RSA_PUBLIC_KEY=key)
DUAL=r"""
    $opts=[\PDO::ATTR_ERRMODE=>\PDO::ERRMODE_EXCEPTION,\PDO::ATTR_EMULATE_PREPARES=>false,\PDO::ATTR_TIMEOUT=>5];
    $pg=new \PDO('pgsql:host=127.0.0.1;port=15432;dbname=tensekai_ci;sslmode=disable','tensekai_ci','tensekai-runtime-ci-test-only',$opts);
    $my=new \PDO('mysql:host=127.0.0.1;port=13306;dbname=tensekai_ci;charset=utf8mb4','tensekai_ci','tensekai-runtime-ci-test-only',$opts);
    try{
        $previous=$pg->query("SELECT current_setting('tensekai.dual_nonce',true)")->fetchColumn();
        $old=$my->query('SELECT @tensekai_dual_nonce')->fetchColumn();
        if(($previous!==null&&$previous!==false&&$previous!=='')||$old!==null)throw new \RuntimeException('native connection state leaked');
        $pg->query("SELECT set_config('tensekai.dual_nonce','private',false)")->fetchColumn();
        $my->exec("SET @tensekai_dual_nonce='private'");
        $a=(int)$pg->query('SELECT 42 FROM pg_sleep(0.04)')->fetchColumn();
        $b=(int)$my->query('SELECT 42+SLEEP(0.04)')->fetchColumn();
        return RESPONSE;
    }finally{unset($pg,$my);}
"""
with tempfile.TemporaryDirectory(prefix='stage20-dual-',dir=os.environ['RUNNER_TEMP']) as td:
    work=pathlib.Path(td);app=work/'app';shutil.copytree(source,app)
    (app/'Madosho').write_text('isekai=true\n')
    (app/'.tensekai-generation').unlink(missing_ok=True)
    (app/'public/index.php').write_text(FRONT)
    if framework=='laravel':
        routes=app/'bootstrap/app.php';src=routes.read_text();anchor="        // Dedicated correctness probes; excluded from timed routing workload."
        assert src.count(anchor)==1
        routes.write_text(src.replace(anchor,"        Route::get('/__dual_pool',static function(){"+DUAL.replace('RESPONSE',"response()->json(['pg'=>$a,'mysql'=>$b])")+"});\n"+anchor))
    else:
        routes=app/'Kernel.php';src=routes.read_text();anchor="        $routes->add('jit','/__jit')->controller([$this,'jit'])->methods(['GET']);"
        assert src.count(anchor)==1
        src=src.replace(anchor,anchor+"\n        $routes->add('dual_pool','/__dual_pool')->controller([$this,'dualPool'])->methods(['GET']);")
        anchor="    public function probe(Request $request):JsonResponse {"
        assert src.count(anchor)==1
        routes.write_text(src.replace(anchor,"    public function dualPool():JsonResponse{"+DUAL.replace('RESPONSE',"new JsonResponse(['pg'=>$a,'mysql'=>$b])")+"}\n"+anchor))
    ini=work/'php.ini';ini.write_text(INI)
    if framework=='laravel':
        neutral_boot=r"""require 'vendor/autoload.php';
$app=require 'bootstrap/app.php';
$app->instance('request',\Illuminate\Http\Request::create('/'));
$app->make(\Illuminate\Contracts\Http\Kernel::class)->bootstrap();"""
        sp.run([str(runtime/'php'),'-c',str(ini),'-r',neutral_boot],cwd=app,env=env,check=True,timeout=90)
    p=port();logpath=out/'dual-pool.log'
    with logpath.open('wb') as log:
        proc=start(app,p,ini,log,'dual',1)
        try:
            expected=(b'{"identity":null,"scope":null,"cookie":null,"header":null,"boot":null,"autoload":null}' if framework=='laravel' else b'{"identity":null,"header":null,"cookie":null,"boot":null,"autoload":null}')
            wait(p,'/probe?bench=1',expected,proc,120)
            def request(_):
                c=http.client.HTTPConnection('127.0.0.1',p,timeout=20)
                try:
                    c.request('GET','/__dual_pool',headers={'Connection':'close'})
                    r=c.getresponse();data=r.read()
                    assert r.status==200 and json.loads(data)=={'pg':42,'mysql':42},(r.status,data[:400])
                    assert r.getheader('X-Tensei-Owner') is not None and r.getheader('X-Tensei-World') is not None
                finally:c.close()
            with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:list(pool.map(request,range(96)))
            assert get(p,'/probe?bench=1')==(200,expected)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:proc.wait(timeout=60)
                except sp.TimeoutExpired:proc.kill();proc.wait()
            print(logpath.read_text()[-26000:],flush=True)
        assert proc.returncode==0,proc.returncode
    log=logpath.read_text()
    for marker in ('MYSQL_NATIVE_STATS','POSTGRES_LIBPQ_POOL_STATS'):
        assert re.search(marker+r' created=[1-9]\d* reused=[1-9]\d* reset=[1-9]\d* .*?drained=true',log),marker
    assert re.search(r'TENSEKAI_PROBE_DEMAND .*?fiber_suspended=[1-9]\d*',log), 'dual pool must suspend actual owner Fiber'
    assert not re.search(r'ISEKAI_MEMORY_FAIL|TENSEKAI_NATIVE_RESOURCE_RETAINED',log)
    print('TENSEKAI_DUAL_NATIVE_POOLS_OK '+framework+' requests=96',flush=True)
