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

def row(p,path,trace='request-probe'):
    c=http.client.HTTPConnection('127.0.0.1',p,timeout=4)
    try:
        c.request('GET',path,headers={'Connection':'close','X-Trace':trace})
        r=c.getresponse();body=r.read();headers={k.lower():v for k,v in r.getheaders()}
        return r.status,json.loads(body),headers
    finally:c.close()
def await_row(p,path,proc,old_pid=None,seconds=150):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        assert proc.poll() is None,proc.returncode
        try:
            status,r,h=row(p,path)
            if status==200 and (old_pid is None or r['pid']!=old_pid):return r,h
        except (OSError,http.client.HTTPException,ValueError):pass
        time.sleep(.1)
    raise AssertionError(('entrypoint not ready',path))
with tempfile.TemporaryDirectory(prefix='stage12-mixed-',dir=os.environ['RUNNER_TEMP']) as td:
    work=pathlib.Path(td);app=work/'app';shutil.copytree(source,app)
    (app/'Madosho').write_text('isekai=true\nkage=false\n')
    (app/'.tensekai-generation').unlink(missing_ok=True)
    (app/'public/index.php').write_text(FRONT)
    (app/'public/secondary.php').write_text(FRONT)
    admin=app/'public/admin';admin.mkdir(exist_ok=True)
    (admin/'Madosho').write_text('isekai=false\n')
    (admin/'index.php').write_text("""<?php header('Content-Type: application/json');echo json_encode(['pid'=>getmypid(),'entry'=>$_SERVER['SCRIPT_NAME'],'uri'=>$_SERVER['REQUEST_URI'],'trace'=>$_SERVER['HTTP_X_TRACE']??null]);""")
    (app/'public/public-asset.txt').write_text('direct-static')
    routes=app/'bootstrap/app.php';src=routes.read_text()
    anchor="        // Dedicated correctness probes; excluded from timed routing workload."
    assert src.count(anchor)==1
    src=src.replace(anchor,"        Route::get('/',static fn()=>response()->json(['pid'=>getmypid(),'entry'=>request()->server('SCRIPT_NAME'),'uri'=>request()->server('REQUEST_URI'),'trace'=>request()->header('X-Trace')]));\n"+anchor)
    routes.write_text(src)
    ini=work/'php.ini';ini.write_text(INI)
    p=port();cfg=work/'site.toml';logpath=out/'mixed.log'
    cfg.write_text(f'[server]\nlisten="127.0.0.1:{p}"\nphp_threads=1\nmax_inflight=128\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\n')
    # Standalone explicit configurations retain their original equality
    # contract. Only the inherited app IPC child may use queue headroom.
    invalid=work/'standalone-invalid.toml'
    invalid.write_text(cfg.read_text()+'persistent=true\n[php.isekai]\ncount=32\nprewarm=32\nadaptive=false\n')
    reject=sp.run([str(runtime/'tensekai-runtime'),'--check-config',str(invalid)],env=env,capture_output=True,text=True,timeout=10)
    assert reject.returncode!=0 and 'max_inflight must equal' in reject.stderr,(reject.returncode,reject.stderr)
    with logpath.open('wb') as log:
        proc=sp.Popen([str(runtime/'tensekai-runtime'),'--config',str(cfg)],env=env,stdout=log,stderr=sp.STDOUT,cwd=app)
        try:
            first,h1=await_row(p,'/index.php',proc)
            second,h2=await_row(p,'/secondary.php',proc)
            classic,hc=await_row(p,'/admin/index.php',proc)
            assert first['entry']=='/index.php' and second['entry']=='/secondary.php' and classic['entry']=='/admin/index.php',(first,second,classic)
            assert 'x-tensei-owner'in h1 and 'x-tensei-owner'in h2 and 'x-tensei-owner'not in hc,(h1,h2,hc)
            assert first['pid']!=second['pid'] and classic['pid']==proc.pid and first['pid']!=proc.pid and second['pid']!=proc.pid,(first,second,classic)
            for i in range(16):
                for path,initial in [('/index.php',first),('/secondary.php',second),('/admin/index.php',classic)]:
                    status,value,headers=row(p,path+'?n='+str(i),str(i))
                    assert status==200 and value==dict(initial,uri=path+'?n='+str(i),trace=str(i)),(path,status,value)
            # One owner has 32 live worlds. The outer bound is 128 requests;
            # a bounded 64-client burst must queue and complete, not reject
            # solely because the child's world count is smaller.
            def burst(i):
                status,value,headers=row(p,'/index.php?burst='+str(i),str(i))
                assert status==200 and value==dict(first,uri='/index.php?burst='+str(i),trace=str(i)),(status,value)
                assert 'x-tensei-owner' in headers
            with concurrent.futures.ThreadPoolExecutor(max_workers=64) as pool:
                list(pool.map(burst,range(128)))
            print('TENSEKAI_MIXED_BOUNDED_ADMISSION_HEADROOM_OK',flush=True)
            assert get(p,'/public-asset.txt')==(200,b'direct-static')
            assert get(p,'/admin/Madosho')[0] in (403,404)
            # A crash in one app does not stop the satellite or another app.
            os.kill(second['pid'],signal.SIGKILL)
            for _ in range(8):
                assert row(p,'/index.php')[1]['pid']==first['pid']
                assert row(p,'/admin/index.php')[1]['pid']==proc.pid
            new,hnew=await_row(p,'/secondary.php',proc,old_pid=second['pid'])
            assert 'x-tensei-owner'in hnew and new['entry']=='/secondary.php'
            assert row(p,'/index.php')[1]['pid']==first['pid'] and row(p,'/admin/index.php')[1]['pid']==proc.pid
            print('TENSEKAI_MIXED_APPLICATION_CRASH_ISOLATION_OK '+json.dumps({'parent':proc.pid,'first':first['pid'],'second_before':second['pid'],'second_after':new['pid']}),flush=True)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:proc.wait(timeout=45)
                except sp.TimeoutExpired:proc.kill();proc.wait()
            print(logpath.read_text()[-20000:])
        assert proc.returncode==0,proc.returncode
