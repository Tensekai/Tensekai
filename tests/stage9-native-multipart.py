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
    cfg.write_text(f'[server]\nlisten="127.0.0.1:{p}"\nphp_threads={threads}\nmax_inflight={threads*32}\n[application]\nroot={json.dumps(str(root))}\n[php]\nini={json.dumps(str(ini))}\npersistent=false\n')
    return sp.Popen([str(runtime/'tensekai-runtime'),'--config',str(cfg)],env=env,stdout=log,stderr=sp.STDOUT)
with tempfile.TemporaryDirectory(prefix='stage8-input-',dir=os.environ['RUNNER_TEMP']) as td:
    work=pathlib.Path(td);app=work/'app';shutil.copytree(source,app)
    (app/'Madosho').write_text('isekai=true\n')
    (app/'.tensekai-generation').unlink(missing_ok=True)
    (app/'public/index.php').write_text(FRONT)
    routes=app/'bootstrap/app.php';src=routes.read_text()
    anchor="        // Dedicated correctness probes; excluded from timed routing workload."
    assert src.count(anchor)==1
    extra=r"""
        Route::post('/__native_multipart',static function(){
            $token=request()->input('token');
            $file=request()->file('upload');
            if(!is_string($token)||!preg_match('/\A[a-z0-9-]+\z/',$token)||!$file||!$file->isValid())return response()->json(['invalid'=>true],400);
            $tmp=$file->getPathname();
            $bytes=file_get_contents($tmp);
            $valid=is_uploaded_file($tmp);
            $dest=null;
            if(request()->input('move')==='yes'){
                $dest=dirname(__DIR__).'/storage/tensekai-upload-'.$token;
                if(!move_uploaded_file($tmp,$dest))return response()->json(['move'=>false],500);
            }
            return response()->json(['token'=>$token,'data'=>base64_encode($bytes),'uploaded'=>$valid,'tmp'=>$tmp,'moved'=>$dest]);
        });
        Route::match(['GET','POST'],'/__native_input',static function(){
            $first=file_get_contents('php://input');
            $handle=fopen('php://input','rb');
            $second=stream_get_contents($handle);fclose($handle);
            $f=fopen('php://memory','w+');fwrite($f,'temporary');fclose($f);
            return response()->json(['first'=>base64_encode($first),'second'=>base64_encode($second),'framework'=>base64_encode(request()->getContent())]);
        });
"""
    routes.write_text(src.replace(anchor,extra+anchor))
    ini=work/'php.ini';ini.write_text(INI)
    sp.run([str(runtime/'php'),'-c',str(ini),'-r','require getenv("TENSEI_BOOTSTRAP");'],cwd=app,env={**env,'GITHUB_ACTIONS':'true','TENSEI_APP':str(app),'TENSEI_BOOTSTRAP':str(bootstrap)},check=True,timeout=90)
    assert not (app/'.tensekai-generation').exists()
    p=port();logpath=out/'input.log'
    with logpath.open('wb') as log:
        proc=start(app,p,ini,log,'input',4)
        try:
            wait(p,'/__native_input',b'{"first":"","second":"","framework":""}',proc)
            def request(i):
                # Mixed empty, UTF-8 and binary input. Interleave different
                # bodies and require the same exact bytes via two native reads.
                payload=b'' if i%5==0 else ('input-'+str(i)+'-日本語').encode()+bytes([0,255,i%256])
                c=http.client.HTTPConnection('127.0.0.1',p,timeout=10)
                try:
                    c.request('POST','/__native_input',body=payload,headers={'Content-Type':'application/octet-stream','Connection':'close'})
                    r=c.getresponse();raw=r.read()
                    assert r.status==200,(r.status,raw)
                    expected=base64.b64encode(payload).decode()
                    assert json.loads(raw)==dict(first=expected,second=expected,framework=expected),(i,raw)
                finally:c.close()
            with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
                list(pool.map(request,range(512)))
            def upload(i):
                token=f'upload-{i}'
                boundary='TensekaiBoundary'+str(i)
                data=b'file-'+token.encode()+b'\x00\xff\n'
                move=i%7==0
                body=(f'--{boundary}\r\nContent-Disposition: form-data; name="token"\r\n\r\n{token}\r\n'
                    f'--{boundary}\r\nContent-Disposition: form-data; name="move"\r\n\r\n{"yes" if move else "no"}\r\n'
                    f'--{boundary}\r\nContent-Disposition: form-data; name="upload"; filename="probe.bin"\r\nContent-Type: application/octet-stream\r\n\r\n').encode()+data+f'\r\n--{boundary}--\r\n'.encode()
                c=http.client.HTTPConnection('127.0.0.1',p,timeout=10)
                try:
                    c.request('POST','/__native_multipart',body,headers={'Content-Type':'multipart/form-data; boundary='+boundary,'Connection':'close'})
                    r=c.getresponse();raw=r.read()
                    assert r.status==200,(r.status,raw)
                    row=json.loads(raw)
                    assert row['token']==token and row['data']==base64.b64encode(data).decode() and row['uploaded'] is True,row
                    assert not pathlib.Path(row['tmp']).exists(),row
                    if move:
                        dest=pathlib.Path(row['moved']);assert dest.read_bytes()==data,row
                        dest.unlink()
                    else:assert row['moved'] is None,row
                finally:c.close()
            with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
                list(pool.map(upload,range(128)))
            print('TENSEKAI_NATIVE_MULTIPART_OK uploaded=128 cleanup+move checked',flush=True)
            assert get(p,'/__native_input')==(200,b'{"first":"","second":"","framework":""}')
            assert proc.poll() is None
            assert logpath.read_text().count('TENSEKAI_KAGE_BASELINE owner=')==128,'Kage default not active'
            print('TENSEKAI_LOGICAL_NATIVE_INPUT_OK requests=512 mixed binary and empty native double-read',flush=True)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:proc.wait(timeout=30)
                except sp.TimeoutExpired:proc.kill();proc.wait()
            print(logpath.read_text()[-16000:])
        assert proc.returncode==0,proc.returncode
