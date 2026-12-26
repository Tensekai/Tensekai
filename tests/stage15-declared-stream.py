#!/usr/bin/env python3
"""Declared Isekai streaming, SSE, backpressure and cancellation with official adapters."""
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
STREAM = r"""
    $kind=KIND;
    return new \Symfony\Component\HttpFoundation\StreamedResponse(static function()use($kind){
        if($kind==='big'){
            for($i=0;$i<192;$i++)echo str_repeat('z',65536);
            return;
        }
        if($kind==='undeclared'){error_log('STREAM_UNDECLARED_CALLBACK_EXECUTED');echo 'forbidden';return;}
        if($kind==='sse')echo "data: first\n\n";else echo "first\n";
        flush();
        $pdo=new \PDO('pgsql:host=127.0.0.1;port=15432;dbname=tensekai_ci;sslmode=disable','tensekai_ci','tensekai-runtime-ci-test-only',[\PDO::ATTR_ERRMODE=>\PDO::ERRMODE_EXCEPTION,\PDO::ATTR_EMULATE_PREPARES=>false,\PDO::ATTR_TIMEOUT=>5]);
        try{$pdo->query($kind==='disconnect'?'SELECT pg_sleep(4) /* tensekai_stream_disconnect */':'SELECT pg_sleep(1.2)')->fetchColumn();}
        finally {unset($pdo);}
        if($kind==='sse')echo "data: last\n\n";else echo "last\n";
    },200,['Content-Type'=>$kind==='sse'?'text/event-stream':'application/octet-stream']);
"""
def call(p,path,headers=None):
    conn=http.client.HTTPConnection('127.0.0.1',p,timeout=12)
    conn.request('GET',path,headers={'Connection':'close',**(headers or {})})
    r=conn.getresponse()
    return conn,r
def read(p,path,expected):
    c,r=call(p,path)
    try:assert r.status==200,(r.status,path);assert r.read()==expected,path
    finally:c.close()
def start_streaming(root,p,ini,log,name,mixed):
    cfg=out/(name+'.toml')
    cfg.write_text(f'[server]\nlisten="127.0.0.1:{p}"\nphp_threads=1\nmax_inflight=32\n[application]\nroot={json.dumps(str(root))}\n[php]\nini={json.dumps(str(ini))}\npersistent=false\n'+('entrypoints=["/index.php","/admin/index.php"]\n' if mixed else ''))
    return sp.Popen([str(runtime/'tensekai-runtime'),'--config',str(cfg)],env=env,stdout=log,stderr=sp.STDOUT)
env.update(TENSEKAI_DB_POOL_MAX_TOTAL='64',TENSEKAI_PG_POOL_COUNT='1',TENSEKAI_PG_POOL_1_NAME='framework',
           TENSEKAI_PG_POOL_1_MAX='64',TENSEKAI_PG_POOL_1_KEEPALIVE_SECONDS='0',
           TENSEKAI_PG_POOL_1_DSN='host=127.0.0.1 port=15432 dbname=tensekai_ci sslmode=disable connect_timeout=5 user=tensekai_ci password=tensekai-runtime-ci-test-only')
paths=[('stream','stream'),('sse','sse'),('stream_big','big'),('disconnect','disconnect'),('undeclared','undeclared')]
for mixed in (False,True):
  with tempfile.TemporaryDirectory(prefix='stage15-stream-',dir=os.environ['RUNNER_TEMP']) as td:
    work=pathlib.Path(td);app=work/'app';shutil.copytree(source,app)
    (app/'Madosho').write_text('isekai=true\nkage=false\nstreaming_routes=["/__stream","/__sse","/__stream_big","/__disconnect"]\n')
    (app/'.tensekai-generation').unlink(missing_ok=True)
    (app/'public/index.php').write_text(FRONT)
    if framework=='laravel':
        routes=app/'bootstrap/app.php';src=routes.read_text()
        anchor="        // Dedicated correctness probes; excluded from timed routing workload."
        assert src.count(anchor)==1
        extra=''.join("        Route::get('/__"+path+"',static function(){"+STREAM.replace("KIND",repr(kind))+"});\n" for path,kind in paths)
        routes.write_text(src.replace(anchor,extra+anchor))
    else:
        routes=app/'Kernel.php';src=routes.read_text()
        anchor="        $routes->add('jit','/__jit')->controller([$this,'jit'])->methods(['GET']);"
        assert src.count(anchor)==1
        src=src.replace(anchor,anchor+''.join("\n        $routes->add('stream_"+path+"','/__"+path+"')->controller([$this,'stream_"+path+"'])->methods(['GET']);" for path,kind in paths))
        anchor="    public function probe(Request $request):JsonResponse {"
        assert src.count(anchor)==1
        methods=''.join("    public function stream_"+path+"():\\Symfony\\Component\\HttpFoundation\\StreamedResponse{"+STREAM.replace("KIND",repr(kind))+"}\n" for path,kind in paths)
        routes.write_text(src.replace(anchor,methods+anchor))
    if mixed:
        admin=app/'public/admin';admin.mkdir()
        (admin/'Madosho').write_text('isekai=false\n')
        (admin/'index.php').write_text('<?php if(isset($_GET["stream"])) {header("Content-Type: text/event-stream");echo "data: first\\n\\n";flush();usleep(1200000);echo "data: last\\n\\n";flush();}else echo "classic-admin";')
    ini=work/'php.ini';ini.write_text(INI)
    if framework=='laravel':
        neutral_boot=r"""require 'vendor/autoload.php';
$app=require 'bootstrap/app.php';
$app->instance('request',\Illuminate\Http\Request::create('/'));
$app->make(\Illuminate\Contracts\Http\Kernel::class)->bootstrap();"""
        sp.run([str(runtime/'php-cli' if (runtime/'php-cli').exists() else runtime/'php'),'-c',str(ini),'-r',neutral_boot],cwd=app,env=env,check=True,timeout=90)
        for manifest in ('packages.php','services.php'):
            assert (app/'bootstrap/cache'/manifest).is_file(),manifest
    p=port();label='mixed' if mixed else 'single';logpath=out/('stream-'+label+'.log')
    with logpath.open('wb') as log:
        proc=start_streaming(app,p,ini,log,'stream-'+label,mixed)
        try:
            expected=(b'{"identity":null,"scope":null,"cookie":null,"header":null,"boot":null,"autoload":null}' if framework=='laravel'
                      else b'{"identity":null,"header":null,"cookie":null,"boot":null,"autoload":null}')
            wait(p,'/probe?bench=1',expected,proc,120)
            if mixed:
                read(p,'/admin/index.php',b'classic-admin')
                classic_start=time.monotonic();cc,cr=call(p,'/admin/index.php?stream=1')
                try:
                    assert cr.status==200 and cr.getheader('content-type').startswith('text/event-stream')
                    assert cr.read(len(b'data: first\n\n'))==b'data: first\n\n'
                    assert time.monotonic()-classic_start<1.0,'Classic SSE unexpectedly buffered'
                    assert cr.read()==b'data: last\n\n'
                    assert time.monotonic()-classic_start>=1.0
                    print('TENSEKAI_CLASSIC_STREAM_WITHOUT_DECLARATION_OK '+framework,flush=True)
                finally:cc.close()
            # Both stream headers and first bytes must precede completion;
            # another API progresses on the same single-owner scheduler.
            for path,prefix,suffix in [('/__stream',b'first\n',b'last\n'),('/__sse',b'data: first\n\n',b'data: last\n\n')]:
                start_time=time.monotonic();c,r=call(p,path)
                try:
                    assert r.status==200,(label,path,r.status,r.read()[:200])
                    assert r.read(len(prefix))==prefix
                    assert time.monotonic()-start_time<1.0,(label,path,'first chunk buffered')
                    if path=='/__sse':assert r.getheader('content-type').startswith('text/event-stream')
                    before=time.monotonic();read(p,'/probe?bench=1',expected)
                    assert time.monotonic()-before<1.0,(label,'sibling blocked')
                    assert r.read()==suffix
                    assert time.monotonic()-start_time>=1.0
                finally:c.close()
            c,r=call(p,'/__stream_big')
            try:
                assert r.status==200,(label,r.status)
                # Stop reading until bounded buffers fill, then test sibling
                # progress and exact data without assuming socket capacity.
                time.sleep(.25)
                before=time.monotonic();read(p,'/probe?bench=1',expected)
                assert time.monotonic()-before<1.5,(label,'backpressure blocked sibling')
                payload=r.read();assert len(payload)==192*65536 and payload==b'z'*len(payload),len(payload)
            finally:c.close()
            c,r=call(p,'/__undeclared',{'X-Tensekai-Streaming':'true'})
            try:assert r.status==501 and b'forbidden' not in r.read()
            finally:c.close()
            c,r=call(p,'/__disconnect')
            assert r.status==200 and r.read(6)==b'first\n'
            deadline=time.monotonic()+3;active=False
            while time.monotonic()<deadline:
                rows=sp.check_output(['docker','exec','-e','PGPASSWORD=tensekai-runtime-ci-test-only','tensekai-fixture-db','psql','-w','-h','127.0.0.1','-p','15432','-U','tensekai_ci','-d','tensekai_ci','-Atc',"SELECT count(*) FROM pg_stat_activity WHERE pid<>pg_backend_pid() AND state='active' AND query LIKE '%tensekai_stream_disconnect%'"],text=True,timeout=3)
                if int(rows.strip())>0:active=True;break
                time.sleep(.03)
            assert active,'stream must be waiting in native SQL before disconnect'
            c.close();r.close()
            read(p,'/probe?bench=1',expected)
            if mixed:read(p,'/admin/index.php',b'classic-admin')
            print('TENSEKAI_DECLARED_STREAM_OK framework='+framework+' topology='+label,flush=True)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:proc.wait(timeout=60)
                except sp.TimeoutExpired:proc.kill();proc.wait()
            print(logpath.read_text()[-24000:],flush=True)
        assert proc.returncode==0,proc.returncode
    text=logpath.read_text()
    assert 'STREAM_UNDECLARED_CALLBACK_EXECUTED' not in text
    assert re.search(r'TENSEKAI_STREAM_RESTORED .*?backpressure=[1-9]\d* success=true',text),'large stream must exercise backpressure'
    assert re.search(r'TENSEKAI_PROBE_SCHEDULER_DRAINED .*?cancelled=[1-9]\d*',text), 'disconnect must cancel native wait'
    assert re.search(r'POSTGRES_LIBPQ_POOL_STATS created=[1-9]\d* reused=[1-9]\d* reset=[1-9]\d* .*?drained=true',text), 'native pool not exercised'
    print('TENSEKAI_STREAM_RESTORE_CANCEL_OK '+framework+' '+label,flush=True)
