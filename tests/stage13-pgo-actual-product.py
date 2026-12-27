#!/usr/bin/env python3
"""Train only separate real Madosho/registered-product routes, not holdouts."""
import concurrent.futures, http.client, json, os, pathlib, re, shutil, signal, socket, subprocess as sp, sys, tempfile, time
binary,source,out=map(lambda a:pathlib.Path(a).resolve(),sys.argv[1:4])
out.mkdir(parents=True,exist_ok=True)
php=binary.parent/'php'
assert php.is_file()
env={k:v for k,v in os.environ.items() if not k.startswith(('TENSEI_','TENSEKAI_PROBE_','TENSEKAI_CI_','TENSEKAI_CORE_','TENSEKAI_EXPERIMENTAL_','TENSEKAI_COMPARE_','TENSEKAI_'))}
env.update(APP_ENV='prod',APP_DEBUG='0',TENSEKAI_FIXTURE_DB='0',TENSEKAI_FIXTURE_DB_ENGINE='none',PHP_INI_SCAN_DIR='',USE_ZEND_ALLOC='1',
           TENSEKAI_DB_POOL_MAX_TOTAL='64',TENSEKAI_PG_POOL_COUNT='1',TENSEKAI_PG_POOL_1_NAME='framework',
           TENSEKAI_PG_POOL_1_MAX='64',TENSEKAI_PG_POOL_1_KEEPALIVE_SECONDS='0',
           TENSEKAI_PG_POOL_1_DSN='host=127.0.0.1 port=15432 dbname=tensekai_ci sslmode=disable connect_timeout=5 user=tensekai_ci password=tensekai-runtime-ci-test-only')
ROUTES=r"""
        $routes->add('train_json','/__pgo_train/json')->controller([$this,'pgoTrain'])->methods(['GET','POST']);
        $routes->add('train_sql','/__pgo_train/sql')->controller([$this,'pgoSql'])->methods(['GET']);
"""
METHODS=r"""
    public function pgoTrain(Request $request):JsonResponse{
        $tag=$request->headers->get('X-Train-Tag','neutral');
        $data=$request->query->get('v','0');
        return new JsonResponse(['tag'=>$tag,'v'=>$data,'body'=>$request->getContent(),'cookie'=>$request->cookies->get('train')]);
    }
    public function pgoSql():JsonResponse{
        $pdo=new \PDO('pgsql:host=127.0.0.1;port=15432;dbname=tensekai_ci;sslmode=disable','tensekai_ci','tensekai-runtime-ci-test-only',[\PDO::ATTR_ERRMODE=>\PDO::ERRMODE_EXCEPTION,\PDO::ATTR_EMULATE_PREPARES=>false,\PDO::ATTR_TIMEOUT=>5]);
        $pdo->query('SELECT pg_sleep(0.002)')->fetchColumn();
        $stmt=$pdo->prepare('SELECT CAST(? AS INTEGER)+1');$stmt->execute([23]);
        return new JsonResponse(['n'=>(int)$stmt->fetchColumn()]);
    }
"""
FRONT=r"""<?php
declare(strict_types=1);
require_once dirname(__DIR__).'/vendor/autoload.php';
$factory=static function(){require_once dirname(__DIR__).'/Kernel.php';return new FixtureKernel(bin2hex(random_bytes(8)));};
$warmup=static function($kernel){
    // Only synthetic read-only neutral training route, never held-out work.
    try{
    $kernel->getContainer()->get('fixture.state');
    $kernel->getContainer()->get('fixture.unreset');
    for($i=0;$i<32;$i++){
        [$status,$headers,$body]=\Tensekai\Adapters\Symfony\SnapshotDispatcher::dispatch($kernel,'GET','/__pgo_train/json','',[]);
        if($status!==200||json_decode($body,true)!==['tag'=>'neutral','v'=>'0','body'=>'','cookie'=>null]){error_log('TRAIN_NEUTRAL_MISMATCH status='.$status.' body='.substr($body,0,400));throw new RuntimeException('neutral training bootstrap');}
    }
    }catch(\Throwable $e){error_log('TRAIN_BOOTSTRAP_EXCEPTION '.get_class($e).': '.$e->getMessage());throw $e;}
};
if(\Tensekai\Adapters\Symfony\Symfony::serve($factory,null,$warmup))return;
throw new RuntimeException('actual production training must not fall back to Classic');
"""
INI="max_execution_time=0\nmax_input_time=-1\nvariables_order=GPCS\nrequest_order=GP\ndisplay_errors=0\nlog_errors=1\nopcache.enable=1\nopcache.enable_cli=1\nopcache.validate_timestamps=0\nopcache.file_update_protection=0\nopcache.force_restart_timeout=0\nopcache.memory_consumption=128\nopcache.protect_memory=0\nopcache.jit=tracing\nopcache.jit_buffer_size=128M\nrealpath_cache_size=4M\nrealpath_cache_ttl=120\nsession.auto_start=0\nmemory_limit=128M\n"
with tempfile.TemporaryDirectory(prefix='actual-pgo-training-',dir=os.environ['RUNNER_TEMP']) as td:
    work=pathlib.Path(td);app=work/'app';shutil.copytree(source,app)
    (app/'Madosho').write_text('isekai=true\n')
    (app/'.tensekai-generation').unlink(missing_ok=True)
    kernel=app/'Kernel.php';src=kernel.read_text()
    anchor="        $routes->add('jit','/__jit')->controller([$this,'jit'])->methods(['GET']);"
    assert src.count(anchor)==1
    src=src.replace(anchor,anchor+ROUTES)
    anchor="    public function probe(Request $request):JsonResponse {"
    assert src.count(anchor)==1
    kernel.write_text(src.replace(anchor,METHODS+anchor))
    (app/'public/index.php').write_text(FRONT)
    # Historical owner training may have created Symfony compiled route/cache
    # files in source. Clear only the disposable copy after changing routes.
    shutil.rmtree(app/'storage/framework/cache',ignore_errors=True)
    ini=work/'php.ini';ini.write_text(INI)
    module=os.environ.get("TENSEKAI_PGO_OPCACHE_PATH")
    if module:
        module_path=pathlib.Path(module)
        assert module_path.is_absolute() and module_path.is_file()
        target=ini
        target.write_text("zend_extension="+json.dumps(str(module_path))+"\n"+target.read_text())
    for f in ('Kernel.php','public/index.php'):
        sp.run([str(php),'-n','-l',str(app/f)],check=True,timeout=15)
    neutral=r'''require 'vendor/autoload.php';require 'Kernel.php';$kernel=new FixtureKernel('neutral-training-deployment');$kernel->boot();$kernel->getContainer()->get('router')->getMatcher();$kernel->shutdown();'''
    sp.run([str(php),'-c',str(ini),'-r',neutral],cwd=app,env=env,check=True,timeout=60)
    with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
    config=work/'train.toml'
    config.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=4\nmax_inflight=128\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\nentrypoints=["/index.php"]\n')
    logpath=out/'actual-product.log'
    with logpath.open('w') as log:
        proc=sp.Popen([str(binary),'--config',str(config)],cwd=app,env=env,stdout=log,stderr=sp.STDOUT)
        def call(i):
            c=http.client.HTTPConnection('127.0.0.1',port,timeout=15)
            try:
                if i%5==0:
                    c.request('GET','/__pgo_train/sql',headers={'Connection':'close'})
                    expected={'n':24}
                else:
                    tag='train-'+str(i%31);val=str(i%17);cookie='c'+str(i%19);body=('{"n":'+str(i%23)+'}') if i%3==0 else ''
                    c.request('POST' if body else 'GET','/__pgo_train/json?v='+val,body=body,headers={'Connection':'close','Content-Type':'application/json','X-Train-Tag':tag,'Cookie':'train='+cookie})
                    expected={'tag':tag,'v':val,'body':body,'cookie':cookie}
                r=c.getresponse();raw=r.read();assert r.status==200 and json.loads(raw)==expected,(r.status,raw[:300],expected)
                assert r.getheader('x-tensei-owner') in ('0','1','2','3'),r.getheaders()
                return r.getheader('x-tensei-owner'),r.getheader('x-tensei-world')
            finally:c.close()
        try:
            end=time.monotonic()+180
            while 'TENSEKAI_CORE_DEFAULT_ACTIVE source=registered-snapshot' not in logpath.read_text():
                assert proc.poll() is None and time.monotonic()<end and 'Tensekai listening on' not in logpath.read_text(),logpath.read_text()[-5000:]
                time.sleep(.15)
            end=time.monotonic()+30
            while True:
                try:call(1);break
                except OSError:
                    assert proc.poll() is None and time.monotonic()<end
                    time.sleep(.15)
            with concurrent.futures.ThreadPoolExecutor(max_workers=64) as pool:
                owners=set(pool.map(call,range(512 if os.getenv('TENSEKAI_TRAIN_PREFLIGHT')=='1' else 4096)))
            assert {x[0] for x in owners}=={'0','1','2','3'},owners
            # Complete each batch before stopping, no timed wrk disconnects.
            end=time.monotonic()+(2 if os.getenv('TENSEKAI_TRAIN_PREFLIGHT')=='1' else 12)
            total=0
            with concurrent.futures.ThreadPoolExecutor(max_workers=64) as pool:
                while time.monotonic()<end:
                    list(pool.map(call,range(4096+total,4096+total+256)))
                    total+=256
            print('TRAIN_DRAINED_MIXED_COUNT',total,flush=True)
            print('TENSEKAI_ACTUAL_PRODUCT_PGO_TRAINED owners=4 mixed=4096 no_sql_sustained=12s holdout_excluded',flush=True)
        finally:
            if proc.poll() is None:proc.send_signal(signal.SIGTERM)
            try:proc.wait(timeout=60)
            except sp.TimeoutExpired:proc.kill();proc.wait();raise
            print(logpath.read_text()[-10000:],flush=True)
    assert proc.returncode==0,proc.returncode
    text=logpath.read_text()
    assert text.count('TENSEKAI_PREFERRED_IDLE_WORLD owner=')==4
    waits=re.findall(r'TENSEKAI_PROBE_SCHEDULER_DRAINED owner=\d+ width=32 admitted=(\d+) completed=(\d+) abandoned=(\d+) waits=(\d+) cancelled=(\d+)',text)
    assert len(waits)==4 and sum(int(x[3]) for x in waits)>0 and all(a==b and c==e=='0' for a,b,c,d,e in waits),waits
    assert re.search(r'POSTGRES_LIBPQ_POOL_STATS created=[1-9]\d* reused=[1-9]\d* reset=[1-9]\d* .*?drained=true',text),'native pool not exercised'
