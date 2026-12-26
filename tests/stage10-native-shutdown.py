#!/usr/bin/env python3
"""Exercise real standalone Madosho re-exec and ensure an unrelated Classic child remains live."""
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
BOOT_CALLBACK=r"""
    register_shutdown_function(static function(){
        $token=$_GET['shutdown_id']??'neutral';
        file_put_contents(getenv('FIXTURE_SHUTDOWN_LOG'),'boot:'.$token."\n",FILE_APPEND|LOCK_EX);
        echo '|boot-'.$token;
    });
"""
CALLBACK=r"""
    $token=$_GET['shutdown_id']??'invalid';
    $resources=static function(string $phase){
        $summary=[];
        foreach(get_resources() as $id=>$resource){
            $type=get_resource_type($resource);
            $summary[$id]=[$type,$type==='stream'?(stream_get_meta_data($resource)['uri']??''):''];
        }
        error_log('TENSEKAI_SHUTDOWN_RESOURCE_DIAG '.$phase.' '.json_encode($summary));
    };
    if($token==='ready')$resources('handler');
    $fiber=\Fiber::getCurrent();
    register_shutdown_function(static function() use($token,$fiber,$resources){
        if($token==='ready')$resources('shutdown-tail');
        if(($_GET['shutdown_id']??null)!==$token||\Fiber::getCurrent()!==$fiber)throw new \RuntimeException('shutdown context changed');
        echo '|request-'.$token;
    });
"""
with tempfile.TemporaryDirectory(prefix='stage10-shutdown-',dir=os.environ['RUNNER_TEMP']) as td:
    work=pathlib.Path(td);app=work/'app';shutil.copytree(source,app)
    env['FIXTURE_SHUTDOWN_LOG']=str(work/'shutdown-events.txt')
    (app/'Madosho').write_text('isekai=true\n')
    (app/'.tensekai-generation').unlink(missing_ok=True)
    (app/'storage').mkdir(exist_ok=True)
    if framework=='laravel':
        front=FRONT.replace("$app=require dirname(__DIR__).'/bootstrap/app.php';","$app=require dirname(__DIR__).'/bootstrap/app.php';"+BOOT_CALLBACK)
        routes=app/'bootstrap/app.php';src=routes.read_text()
        anchor="        // Dedicated correctness probes; excluded from timed routing workload."
        assert src.count(anchor)==1
        extra="        Route::get('/__shutdown',static function(){"+CALLBACK+"return response('body-'.$token);});\n"
        routes.write_text(src.replace(anchor,extra+anchor))
    else:
        old="require_once dirname(__DIR__).'/Kernel.php';return new FixtureKernel(bin2hex(random_bytes(8)));"
        assert old in FRONT
        front=FRONT.replace(old,"require_once dirname(__DIR__).'/Kernel.php';"+BOOT_CALLBACK+"return new FixtureKernel(bin2hex(random_bytes(8)));")
        routes=app/'Kernel.php';src=routes.read_text()
        anchor="        $routes->add('jit','/__jit')->controller([$this,'jit'])->methods(['GET']);"
        assert src.count(anchor)==1
        src=src.replace(anchor,anchor+"\n        $routes->add('shutdown','/__shutdown')->controller([$this,'shutdownProbe'])->methods(['GET']);")
        anchor="    public function probe(Request $request):JsonResponse {"
        assert src.count(anchor)==1
        routes.write_text(src.replace(anchor,"    public function shutdownProbe(): \\Symfony\\Component\\HttpFoundation\\Response {"+CALLBACK+"return new \\Symfony\\Component\\HttpFoundation\\Response('body-'.$token);}\n"+anchor))
    (app/'public/index.php').write_text(front)
    ini=work/'php.ini';ini.write_text(INI)
    sp.run([str(runtime/'php'),'-c',str(ini),'-r','require getenv("TENSEI_BOOTSTRAP");'],cwd=app,env={**env,'GITHUB_ACTIONS':'true','TENSEI_APP':str(app),'TENSEI_BOOTSTRAP':str(bootstrap)},check=True,timeout=90)
    p=port();logpath=out/'shutdown.log'
    with logpath.open('wb') as log:
        proc=start(app,p,ini,log,'shutdown',4)
        try:
            wait(p,'/__shutdown?shutdown_id=ready',b'body-ready|boot-ready|request-ready',proc)
            def request(i):
                tok='req-'+str(i)
                code,body=get(p,'/__shutdown?shutdown_id='+tok)
                assert code==200 and body==('body-'+tok+'|boot-'+tok+'|request-'+tok).encode(),(i,code,body)
            with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
                list(pool.map(request,range(128)))
            assert proc.poll() is None
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:proc.wait(timeout=30)
                except sp.TimeoutExpired:proc.kill();proc.wait()
            print(logpath.read_text()[-12000:])
        assert proc.returncode==0,proc.returncode
    lines=(work/'shutdown-events.txt').read_text().splitlines()
    assert all(lines.count('boot:req-'+str(i))==1 for i in range(128)),lines[-20:]
    assert 'boot:neutral' not in lines,'generation teardown ran logical bootstrap callback'
    assert len(lines)==129,lines[-20:]
    print('TENSEKAI_NATIVE_SHUTDOWN_OK framework='+framework+' callbacks=129 request globals and Fiber identity, no teardown replay',flush=True)
