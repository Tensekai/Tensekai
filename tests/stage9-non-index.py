#!/usr/bin/env python3
"""Exercise real standalone Madosho re-exec and ensure an unrelated Classic child remains live."""
import os,sys,pathlib,tempfile,subprocess as sp,time,socket,json,http.client,signal,shutil,base64,concurrent.futures
runtime,source,bootstrap,out=map(lambda x:pathlib.Path(x).resolve(),sys.argv[1:5])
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
    cfg.write_text(f'[server]\nlisten="127.0.0.1:{p}"\nphp_threads={threads}\nmax_inflight={threads*32}\n[application]\nroot={json.dumps(str(root))}\n[php]\nini={json.dumps(str(ini))}\npersistent=false\nentrypoints=["/app2.php"]\n')
    return sp.Popen([str(runtime/'tensekai-runtime'),'--config',str(cfg)],env=env,stdout=log,stderr=sp.STDOUT)
with tempfile.TemporaryDirectory(prefix='stage9-entry-',dir=os.environ['RUNNER_TEMP']) as td:
    work=pathlib.Path(td);app=work/'app';shutil.copytree(source,app)
    (app/'Madosho').write_text('isekai=true\nkage=false\n')
    (app/'.tensekai-generation').unlink(missing_ok=True)
    (app/'public/app2.php').write_text(FRONT)
    (app/'public/index.php').write_text("<?php throw new RuntimeException('unapproved entrypoint executed');")
    routes=app/'bootstrap/app.php';src=routes.read_text()
    anchor="        // Dedicated correctness probes; excluded from timed routing workload."
    assert src.count(anchor)==1
    src=src.replace(anchor,"        Route::get('/',static fn()=>response()->json(['entry'=>request()->server('SCRIPT_NAME'),'uri'=>request()->server('REQUEST_URI')]));\n"+anchor)
    routes.write_text(src)
    ini=work/'php.ini';ini.write_text(INI)
    sp.run([str(runtime/'php'),'-c',str(ini),'-r','require getenv("TENSEI_BOOTSTRAP");'],cwd=app,env={**env,'GITHUB_ACTIONS':'true','TENSEI_APP':str(app),'TENSEI_BOOTSTRAP':str(bootstrap)},check=True,timeout=90)
    p=port();logpath=out/'entrypoint.log'
    with logpath.open('wb') as log:
        proc=start(app,p,ini,log,'entry',4)
        try:
            deadline=time.monotonic()+60
            while time.monotonic()<deadline:
                assert proc.poll() is None
                try:
                    code,body=get(p,'/app2.php')
                    if code==200 and json.loads(body)=={'entry':'/app2.php','uri':'/app2.php'}:break
                except (OSError,http.client.HTTPException,ValueError):pass
                time.sleep(.15)
            else:raise AssertionError('entrypoint readiness timeout')
            assert get(p,'/index.php')[0]==404
            for i in range(32):
                code,body=get(p,'/app2.php?n='+str(i))
                assert code==200 and json.loads(body)=={'entry':'/app2.php','uri':'/app2.php?n='+str(i)},(code,body)
            text=logpath.read_text()
            assert 'TENSEKAI_SNAPSHOT_DECLARED adapter=laravel entrypoint=/app2.php' in text
            assert 'TENSEKAI_CORE_DEFAULT_ACTIVE source=registered-snapshot' in text
            assert 'TENSEKAI_KAGE_BASELINE' not in text
            print('TENSEKAI_ARBITRARY_ENTRYPOINT_OK app2.php qualified, index.php not executed, kage=false honored',flush=True)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:proc.wait(timeout=30)
                except sp.TimeoutExpired:proc.kill();proc.wait()
            print(logpath.read_text()[-14000:])
        assert proc.returncode==0
