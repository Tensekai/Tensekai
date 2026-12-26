#!/usr/bin/env python3
"""Exercise real standalone Madosho re-exec and ensure an unrelated Classic child remains live."""
import os,sys,pathlib,tempfile,subprocess as sp,time,socket,json,http.client,signal,shutil,base64,concurrent.futures
runtime,source,bootstrap,out=map(lambda x:pathlib.Path(x).resolve(),sys.argv[1:5])
out.mkdir(parents=True,exist_ok=True)
env={k:v for k,v in os.environ.items() if not k.startswith(('TENSEI_','TENSEKAI_','PHRUNNER_','SAKER_EXPERIMENTAL_','SAKER_COMPARE_')) and k!='GITHUB_ACTIONS'}
env.update(APP_ENV='testing',APP_DEBUG='false',APP_KEY='base64:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=',SESSION_DRIVER='array',CACHE_STORE='array',LOG_CHANNEL='stderr',SAKER_FIXTURE_DB='0',SAKER_FIXTURE_DB_ENGINE='none',PHP_INI_SCAN_DIR='',USE_ZEND_ALLOC='1',SAKER_FIXTURE_LOCAL_APP='0')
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

MEMORY_ROUTE=r"""
        Route::get('/__blueprint_memory',static function(){
            $stat=opcache_get_status(true);
            if(!$stat||!$stat['opcache_enabled'])throw new RuntimeException('OPcache missing');
            $vendor=realpath(dirname(__DIR__).'/vendor').DIRECTORY_SEPARATOR;
            $groups=['vendor'=>['files'=>0,'bytes'=>0],'other'=>['files'=>0,'bytes'=>0]];
            foreach($stat['scripts'] as $s){
                $group=str_starts_with($s['full_path'],$vendor)?'vendor':'other';
                ++$groups[$group]['files'];$groups[$group]['bytes']+=$s['memory_consumption'];
            }
            $classes=['vendor'=>0,'other'=>0,'vendor_with_static_properties'=>0];
            foreach(get_declared_classes() as $class){
                $r=new ReflectionClass($class);$file=$r->getFileName();
                if($file&&str_starts_with($file,$vendor)){
                    ++$classes['vendor'];
                    if($r->getProperties(ReflectionProperty::IS_STATIC))++$classes['vendor_with_static_properties'];
                }else ++$classes['other'];
            }
            return response()->json(['opcache'=>$stat['memory_usage'],'interned'=>$stat['interned_strings_usage'],'compiled'=>$groups,'classes'=>$classes,'heap_used'=>memory_get_usage(false),'heap_reserved'=>memory_get_usage(true)]);
        });
"""
import re, statistics
def memory(pid):
    wanted={'Rss','Pss','Private_Clean','Private_Dirty','Shared_Clean','Shared_Dirty','Pss_Anon','Pss_File','Pss_Shmem'}
    return {key:int(value) for key,value in re.findall(r'^([A-Za-z_]+):\s+(\d+)\s+kB',pathlib.Path(f'/proc/{pid}/smaps_rollup').read_text(),re.M) if key in wanted}
rows=[]
with tempfile.TemporaryDirectory(prefix='blueprint-vendor-',dir=os.environ['RUNNER_TEMP']) as td:
    work=pathlib.Path(td);app=work/'app';shutil.copytree(source,app)
    (app/'.phrunner-generation').unlink(missing_ok=True)
    (app/'public/index.php').write_text(FRONT)
    routes=app/'bootstrap/app.php';src=routes.read_text()
    anchor="        // Dedicated correctness probes; excluded from timed routing workload."
    assert src.count(anchor)==1
    routes.write_text(src.replace(anchor,MEMORY_ROUTE+anchor))
    ini=work/'php.ini';ini.write_text(INI)
    for width,kage in [(2,False),(32,False),(32,True)]:
        name=f'worlds-{width}-kage-{int(kage)}'
        (app/'Madosho').write_text('isekai=true\nkage='+str(kage).lower()+'\n')
        p=port();cfg=work/(name+'.toml');logpath=out/(name+'.log')
        cfg.write_text(f'[server]\nlisten="127.0.0.1:{p}"\nphp_threads=1\nmax_inflight={width}\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\npersistent=true\nentrypoints=["/index.php"]\n[php.isekai]\ncount={width}\nprewarm={width}\nadaptive=false\n')
        with logpath.open('wb') as log:
            proc=sp.Popen([str(runtime/'phrunner'),'--config',str(cfg)],env=env,stdout=log,stderr=sp.STDOUT,cwd=app)
            try:
                wait(p,'/probe?bench=1',b'{"identity":null,"scope":null,"cookie":null,"header":null,"boot":null,"autoload":null}',proc,120)
                # Take idle process memory before running a diagnostic
                # reflection request which itself temporarily allocates memory.
                before=memory(proc.pid)
                code,body=get(p,'/__blueprint_memory');assert code==200,(code,body[:400])
                metrics=json.loads(body)
                assert metrics['compiled']['vendor']['files']>0 and metrics['classes']['vendor']>0,metrics
                for _ in range(32):assert get(p,'/probe?bench=1')[0]==200
                after=memory(proc.pid)
                raw=logpath.read_text()
                baselines=[int(x) for x in re.findall(r'ISEKAI_MEMORY_BASELINE world=\d+ heap_bytes=(\d+)',raw)]
                assert len(baselines)==width,(name,baselines,raw[-2000:])
                row=dict(worlds=width,kage=kage,idle_kib=before,after_kib=after,baseline_bytes=sum(baselines),median_world_baseline=statistics.median(baselines),**metrics)
                rows.append(row)
                print('KAGE_VENDOR_MEMORY '+json.dumps(row),flush=True)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:proc.wait(timeout=30)
                    except sp.TimeoutExpired:proc.kill();proc.wait()
                if proc.returncode!=0: print(logpath.read_text()[-12000:])
            assert proc.returncode==0,proc.returncode
    (out/'vendor-memory.json').write_text(json.dumps(rows,indent=2))
    print('KAGE_VENDOR_MEMORY_CENSUS_OK',flush=True)
