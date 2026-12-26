#!/usr/bin/env python3
"""Native cookie-only files sessions on actual official adapter and one owner."""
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

import re,hashlib
SESSION_CODE=r"""
    $readOnly=($_GET['read']??'')==='1';
    if(!session_start($readOnly?['read_and_close'=>true]:[]))throw new \RuntimeException('Native session start failed');
    if(ini_set('session.save_path','/tmp')!==false)throw new \RuntimeException('Session store mutation accepted');
    $counter=($_SESSION['counter']??0)+($readOnly?0:1);
    if(!$readOnly)$_SESSION['counter']=$counter;
    if(($_GET['slow']??'')==='1'){
        $pdo=new \PDO('pgsql:host=127.0.0.1;port=15432;dbname=tensekai_ci;sslmode=disable','tensekai_ci','tensekai-runtime-ci-test-only',[\PDO::ATTR_ERRMODE=>\PDO::ERRMODE_EXCEPTION,\PDO::ATTR_EMULATE_PREPARES=>false,\PDO::ATTR_TIMEOUT=>5]);
        $disconnect=($_GET['cancel']??'')==='1';
        try { $pdo->query($disconnect?'SELECT pg_sleep(4) /* tensekai_session_disconnect */':'SELECT pg_sleep(0.04)')->fetchColumn(); }
        catch(\PDOException $e) { if(!$disconnect) throw $e; }
        finally { unset($pdo); }
    }
    if(($_GET['regenerate']??'')==='1'&&!session_regenerate_id(true))throw new \RuntimeException('Regenerate failed');
"""
def session_call(p,path,cookie=None):
    c=http.client.HTTPConnection('127.0.0.1',p,timeout=12)
    h={'Connection':'close'}
    if cookie:h['Cookie']=cookie
    try:
        c.request('GET',path,headers=h);r=c.getresponse();body=r.read();headers=r.getheaders()
        assert r.status==200,(r.status,body[:500])
        return json.loads(body),headers
    finally:c.close()
def cookie_of(headers):
    values=[v for k,v in headers if k.lower()=='set-cookie' and v.startswith('TENSHOSTSID=')]
    assert len(values)==1,[(k,v.split(';')[0].split('=')[0] if k.lower()=='set-cookie' else v) for k,v in headers]
    assert 'httponly' in values[0].lower() and 'samesite=lax' in values[0].lower()
    assert 'private, no-store' in ','.join(v for k,v in headers if k.lower()=='cache-control').lower()
    return values[0].split(';',1)[0]
with tempfile.TemporaryDirectory(prefix='stage14-sessions-',dir=os.environ['RUNNER_TEMP']) as td:
    work=pathlib.Path(td);app=work/'app';shutil.copytree(source,app)
    (app/'Madosho').write_text('isekai=true\nkage=false\n')
    (app/'.tensekai-generation').unlink(missing_ok=True)
    (app/'public/index.php').write_text(FRONT)
    if framework=='laravel':
        routes=app/'bootstrap/app.php';src=routes.read_text()
        anchor="        // Dedicated correctness probes; excluded from timed routing workload."
        assert src.count(anchor)==1
        extra="        Route::get('/__native_session',static function(){"+SESSION_CODE+"return response()->json(['count'=>$counter]);});\n"
        extra+="        Route::get('/__session_neutral',static fn()=>response()->json(['active'=>session_status()===PHP_SESSION_ACTIVE,'present'=>isset($_SESSION),'id'=>session_id()]));\n"
        routes.write_text(src.replace(anchor,extra+anchor))
    else:
        routes=app/'Kernel.php';src=routes.read_text()
        anchor="        $routes->add('jit','/__jit')->controller([$this,'jit'])->methods(['GET']);"
        assert src.count(anchor)==1
        src=src.replace(anchor,anchor+"\n        $routes->add('native_session','/__native_session')->controller([$this,'nativeSession'])->methods(['GET']);\n        $routes->add('session_neutral','/__session_neutral')->controller([$this,'sessionNeutral'])->methods(['GET']);")
        anchor="    public function probe(Request $request):JsonResponse {"
        assert src.count(anchor)==1
        src=src.replace(anchor,"    public function nativeSession():JsonResponse {"+SESSION_CODE+"return new JsonResponse(['count'=>$counter]);}\n    public function sessionNeutral():JsonResponse{return new JsonResponse(['active'=>session_status()===PHP_SESSION_ACTIVE,'present'=>isset($_SESSION),'id'=>session_id()]);}\n"+anchor)
        routes.write_text(src)
    store=work/'session-base';store.mkdir(mode=0o700)
    ini=work/'php.ini';ini.write_text(INI+f'\nsession.save_handler=files\nsession.save_path="{store}"\nsession.use_strict_mode=1\nsession.use_only_cookies=1\nsession.use_cookies=1\nsession.use_trans_sid=0\nsession.name=TENSHOSTSID\nsession.cookie_httponly=1\nsession.cookie_samesite=Lax\nsession.gc_probability=0\n')
    env.update(TENSEKAI_DB_POOL_MAX_TOTAL='64',TENSEKAI_PG_POOL_COUNT='1',TENSEKAI_PG_POOL_1_NAME='framework',
               TENSEKAI_PG_POOL_1_MAX='64',TENSEKAI_PG_POOL_1_KEEPALIVE_SECONDS='0',
               TENSEKAI_PG_POOL_1_DSN='host=127.0.0.1 port=15432 dbname=tensekai_ci sslmode=disable connect_timeout=5 user=tensekai_ci password=tensekai-runtime-ci-test-only')
    if framework=='laravel':
        # Materialize only package/service deployment metadata before Observer
        # starts. No request replay, route compilation or generation suppression.
        neutral_boot=r"""require 'vendor/autoload.php';
$app=require 'bootstrap/app.php';
$app->instance('request',\Illuminate\Http\Request::create('/'));
$app->make(\Illuminate\Contracts\Http\Kernel::class)->bootstrap();"""
        with (out/'laravel-manifests.log').open('w') as bootlog:
            sp.run([str(runtime/'php'),'-c',str(ini),'-r',neutral_boot],cwd=app,env=env,stdout=bootlog,stderr=sp.STDOUT,check=True,timeout=90)
        for manifest in ('packages.php','services.php'):
            assert (app/'bootstrap/cache'/manifest).is_file(),manifest
        assert not list((app/'bootstrap/cache').glob('routes*.php'))
    p=port();logpath=out/'native-session.log'
    with logpath.open('wb') as log:
        proc=start(app,p,ini,log,'session',1)
        try:
            neutral=lambda:session_call(p,'/__session_neutral')
            end=time.monotonic()+120
            while time.monotonic()<end:
                assert proc.poll() is None,proc.returncode
                try:
                    data,hh=neutral()
                    if data=={'active':False,'present':False,'id':''}:break
                except (OSError,http.client.HTTPException):pass
                time.sleep(.12)
            else:raise AssertionError('native session server readiness')
            data,hh=session_call(p,'/__native_session');assert data=={'count':1},data
            one=cookie_of(hh)
            data,hh=session_call(p,'/__native_session');assert data=={'count':1},data
            two=cookie_of(hh);assert one!=two,'independent session IDs'
            data,hh=session_call(p,'/__native_session',one);assert data=={'count':2},data
            data,hh=session_call(p,'/__native_session?read=1',one);assert data=={'count':2},data
            data,hh=neutral();assert data=={'active':False,'present':False,'id':''} and not any(k.lower()=='set-cookie' for k,v in hh),(data,hh)
            # A measured native PG wait teaches the route scheduler to use
            # Fibers; multiple requests with the same cookie then contend
            # for one file lock on the same PHP owner thread.
            data,hh=session_call(p,'/__native_session?slow=1',one);assert data=={'count':3},data
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                counts=list(pool.map(lambda _:session_call(p,'/__native_session?slow=1',one)[0]['count'],range(8)))
            assert sorted(counts)==list(range(4,12)),counts
            data,hh=session_call(p,'/__native_session',two);assert data=={'count':2},data
            data,hh=session_call(p,'/__native_session?regenerate=1',one);assert data=={'count':12},data
            three=cookie_of(hh);assert three not in (one,two)
            data,hh=session_call(p,'/__native_session',three);assert data=={'count':13},data
            # Exercise cancellation while the actual session is open and a
            # real native PDO wait is suspended. Verify the DB observes the
            # statement before closing TCP, not merely a refused HTTP call.
            with socket.create_connection(('127.0.0.1',p),timeout=3) as peer:
                peer.sendall(('GET /__native_session?slow=1&cancel=1 HTTP/1.1\r\nHost: localhost\r\nCookie: '+three+'\r\nConnection: close\r\n\r\n').encode())
                deadline=time.monotonic()+3
                active=False
                while time.monotonic()<deadline:
                    rows=sp.check_output(['docker','exec','-e','PGPASSWORD=tensekai-runtime-ci-test-only','tensekai-fixture-db','psql','-w','-h','127.0.0.1','-p','15432','-U','tensekai_ci','-d','tensekai_ci','-Atc',"SELECT count(*) FROM pg_stat_activity WHERE pid<>pg_backend_pid() AND state='active' AND query LIKE '%tensekai_session_disconnect%'"],text=True,timeout=3)
                    if int(rows.strip())>0:active=True;break
                    time.sleep(.03)
                assert active,'disconnect canary must have entered its suspended native query'
                peer.shutdown(socket.SHUT_RDWR)
            # A subsequent same-cookie read must not observe changes from
            # the abandoned request. Reopening and committing proves lock release.
            data,hh=session_call(p,'/__native_session?read=1',three);assert data=={'count':13},data
            data,hh=session_call(p,'/__native_session',three);assert data=={'count':14},data
            print('TENSEKAI_NATIVE_SESSION_DISCONNECT_OK framework='+framework,flush=True)
            data,hh=session_call(p,'/__native_session',one);assert data=={'count':1},data
            assert cookie_of(hh)!=one,'destroyed identifier must be replaced in strict mode'
            data,hh=neutral();assert data=={'active':False,'present':False,'id':''}
            scoped=store/('tensekai-'+hashlib.sha256(str(app/'public/index.php').encode()).hexdigest())
            assert scoped.is_dir() and scoped.stat().st_mode&0o777==0o700
            print('TENSEKAI_NATIVE_SESSION_ISOLATION_OK framework='+framework+' worlds=32 separate cookies, serial same-cookie contention, regenerate, neutral restore',flush=True)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:proc.wait(timeout=45)
                except sp.TimeoutExpired:proc.kill();proc.wait()
            print(logpath.read_text()[-20000:])
        assert proc.returncode==0,proc.returncode
    rows=re.findall(r'TENSEKAI_NATIVE_SESSION_LOCKS owner=(\d+) acquisitions=(\d+) contended=(\d+) waits=(\d+) failures=(\d+)',logpath.read_text())
    assert len(rows)==1 and int(rows[0][1])>=16 and int(rows[0][2])>0 and int(rows[0][3])>0 and int(rows[0][4])==0,rows
    assert re.search(r'POSTGRES_LIBPQ_POOL_STATS created=[1-9]\d* reused=[1-9]\d* reset=[1-9]\d* .*?drained=true',logpath.read_text()),'native indexed pool was not used'
    assert re.search(r'TENSEKAI_PROBE_SCHEDULER_DRAINED .*?cancelled=[1-9]\d*',logpath.read_text()),'native scheduler cancellation was not observed'
    print('TENSEKAI_NATIVE_SESSION_COOPERATIVE_LOCK_OK framework='+framework+' '+json.dumps(rows),flush=True)
