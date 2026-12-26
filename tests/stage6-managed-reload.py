#!/usr/bin/env python3
"""Exercise real standalone Madosho re-exec and ensure an unrelated Classic child remains live."""
import os,sys,pathlib,tempfile,subprocess as sp,time,socket,json,http.client,signal,shutil
runtime,source,bootstrap,out,master=map(lambda x:pathlib.Path(x).resolve(),sys.argv[1:6])
out.mkdir(parents=True,exist_ok=True)
env={k:v for k,v in os.environ.items() if not k.startswith(('TENSEI_','TENSEKAI_','PHRUNNER_','SAKER_EXPERIMENTAL_','SAKER_COMPARE_')) and k!='GITHUB_ACTIONS'}
env.update(APP_ENV='testing',APP_DEBUG='false',APP_KEY='base64:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=',SESSION_DRIVER='array',CACHE_STORE='array',LOG_CHANNEL='stderr',SAKER_FIXTURE_DB='0',SAKER_FIXTURE_DB_ENGINE='none',PHP_INI_SCAN_DIR='',USE_ZEND_ALLOC='1',SAKER_FIXTURE_LOCAL_APP='0')
INI="max_execution_time=0\nmax_input_time=-1\nvariables_order=GPCS\ndisplay_errors=0\nlog_errors=1\nopcache.enable=1\nopcache.enable_cli=1\nopcache.validate_timestamps=0\nopcache.file_update_protection=0\nopcache.force_restart_timeout=0\nopcache.memory_consumption=128\nopcache.protect_memory=0\nopcache.jit=tracing\nopcache.jit_buffer_size=128M\nrealpath_cache_size=4M\nrealpath_cache_ttl=120\nsession.auto_start=0\nmemory_limit=128M\n"
FRONT="<?php\ndeclare(strict_types=1);\nrequire_once dirname(__DIR__).'/vendor/autoload.php';\n$factory=static function(){\n    $app=require dirname(__DIR__).'/bootstrap/app.php';\n    $app->instance('fixture.boot',bin2hex(random_bytes(8)));\n    $app->instance('fixture.autoload',bin2hex(random_bytes(8)));\n    $app->scoped('fixture.scope',static fn()=>request()->header('X-Fixture-Identity'));\n    return $app;\n};\n$warmup=static function($app,$kernel){\n    for($i=0;$i<64;$i++){\n        [$status,$headers,$body]=\\Tensekai\\Adapters\\Laravel\\SnapshotDispatcher::dispatch($app,$kernel,'GET','/probe?bench=1','',[]);\n        if($status!==200||$body!=='{\"identity\":null,\"scope\":null,\"cookie\":null,\"header\":null,\"boot\":null,\"autoload\":null}')throw new RuntimeException('neutral prewarm mismatch');\n    }\n    [$status,$headers,$body]=\\Tensekai\\Adapters\\Laravel\\SnapshotDispatcher::dispatch($app,$kernel,'GET','/__sandbox/prewarm','',[]);\n    $row=json_decode($body,true,512,JSON_THROW_ON_ERROR);\n    if($status!==200||$row['previous_config']!==null||$row['previous_binding']!==null||$row['identity']!==null||!$row['request_binding']||!$row['application_binding'])throw new RuntimeException('neutral sandbox prewarm mismatch');\n    \\Tensekai\\Adapters\\Laravel\\SnapshotDispatcher::dispatch($app,$kernel,'GET','/__jit','',[]);\n    error_log(\"TENSEKAI_FIXTURE_NEUTRAL_WARMUP_OK\");\n};\nif (\\Tensekai\\Adapters\\Laravel\\Laravel::serve($factory, $warmup)) return;\n$factory()->handleRequest(\\Illuminate\\Http\\Request::capture());\n"
def port():
    with socket.socket() as s:
        s.bind(('127.0.0.1',0));return s.getsockname()[1]
def get(p,path,host="a.test"):
    c=http.client.HTTPConnection('127.0.0.1',p,timeout=2)
    try:
        c.request('GET',path,headers={'Connection':'close','Host':host})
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
def wait_host(p,path,host,predicate,proc,seconds=90):
    deadline=time.monotonic()+seconds
    while time.monotonic()<deadline:
        assert proc.poll() is None,proc.returncode
        try:
            code,body=get(p,path,host)
            if code==200 and predicate(body):return body
        except (OSError,http.client.HTTPException):pass
        time.sleep(.15)
    raise AssertionError((p,path,host,'timeout'))
with tempfile.TemporaryDirectory(prefix='stage6-managed-',dir=os.environ['RUNNER_TEMP']) as td:
    work=pathlib.Path(td);app=work/'app';shutil.copytree(source,app)
    classic=work/'classic';(classic/'public').mkdir(parents=True)
    (classic/'public/index.php').write_text("<?php echo json_encode(['site'=>'classic','pid'=>getmypid()]);")
    (app/'Madosho').write_text('isekai=true\n')
    (app/'.env').write_text('APP_ENV=testing\nAPP_DEBUG=false\nAPP_KEY=base64:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=\nSESSION_DRIVER=array\nCACHE_STORE=array\nLOG_CHANNEL=stderr\n')
    (app/'public/index.php').write_text(FRONT)
    routes=app/'bootstrap/app.php';src=routes.read_text()
    anchor="        // Dedicated correctness probes; excluded from timed routing workload."
    assert src.count(anchor)==1
    src=src.replace(anchor,"        Route::get('/__reload_version',static fn()=>response()->json(['v'=>'version-1','pid'=>getmypid()]));\n"+anchor)
    routes.write_text(src)
    ini=work/'php.ini';ini.write_text(INI)
    sp.run([str(runtime/'php'),'-c',str(ini),'-r','require getenv("TENSEI_BOOTSTRAP");'],cwd=app,env={**env,'GITHUB_ACTIONS':'true','TENSEI_APP':str(app),'TENSEI_BOOTSTRAP':str(bootstrap)},check=True,timeout=90)
    p=port();mastercfg=work/'master.toml'
    config=f'listen="127.0.0.1:{p}"\nrestart_workers=true\n'
    for root,host,threads in [(app,'a.test',4),(classic,'b.test',1)]:
        cfg=work/(host+'.toml')
        cfg.write_text(f'[server]\nlisten="127.0.0.1:{p}"\nphp_threads={threads}\nmax_inflight={threads*32}\nhosts=["{host}"]\n[application]\nroot={json.dumps(str(root))}\n[php]\nini={json.dumps(str(ini))}\npersistent=false\n')
        config+=f'[[sites]]\nhosts=["{host}"]\nruntime={json.dumps(str(runtime/"phrunner"))}\nconfig={json.dumps(str(cfg))}\n'
    mastercfg.write_text(config)
    logpath=out/'managed.log'
    with logpath.open('wb') as log:
        proc=sp.Popen([str(master),'--config',str(mastercfg)],stdout=log,stderr=sp.STDOUT)
        try:
            a=json.loads(wait_host(p,'/__reload_version','a.test',lambda b:json.loads(b).get('v')=='version-1',proc))
            b=json.loads(wait_host(p,'/index.php','b.test',lambda b:json.loads(b).get('site')=='classic',proc))
            temp=routes.with_suffix('.tmp');temp.write_text(src.replace('version-1','version-2'));os.replace(temp,routes)
            deadline=time.monotonic()+120
            while time.monotonic()<deadline:
                assert proc.poll() is None
                assert json.loads(get(p,'/index.php','b.test')[1])==b
                try:
                    code,body=get(p,'/__reload_version','a.test')
                    if code==200 and json.loads(body)['v']=='version-2':
                        new=json.loads(body);break
                except (OSError,http.client.HTTPException):pass
                time.sleep(.1)
            else:raise AssertionError('managed reload timeout')
            assert new['pid']!=a['pid'],(new,a)
            for _ in range(64):
                assert json.loads(get(p,'/__reload_version','a.test')[1])==new
                assert json.loads(get(p,'/index.php','b.test')[1])==b
            evidence=logpath.read_text()
            assert 'TENSEKAI_SNAPSHOT_APP_DRAINED_SUPERVISOR_RESTART' in evidence,evidence[-12000:]
            assert 'PHRUNNER_WORKER_RESTART pid=' in evidence,evidence[-12000:]
            print('TENSEKAI_MANAGED_APP_RELOAD_OK',a,new,b,flush=True)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:proc.wait(timeout=30)
                except sp.TimeoutExpired:proc.kill();proc.wait()
            print(logpath.read_text()[-18000:])
        assert proc.returncode==0,proc.returncode
