#!/usr/bin/env python3
"""Actual Symfony FrameworkBundle: classic, warm kernel, request-local kernel.
Exploratory native compatibility; an isolated recycled response is not reuse.
"""
import shutil
import argparse,http.client,json,os,pathlib,signal,socket,subprocess,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
p=argparse.ArgumentParser()
p.add_argument('--vendor',required=True,type=pathlib.Path)
p.add_argument('--binary',type=pathlib.Path,default=ROOT/'target/release/phrunner')
p.add_argument('--output',type=pathlib.Path,default=ROOT/'benchmark-results/symfony-native')
p.add_argument('--probe',action='store_true')
p.add_argument('--export-app',type=pathlib.Path,help='export the identical real framework fixture without starting the server')
p.add_argument('--official-only',action='store_true',help='export with an installed independent Maseki; omit historical combined adapter')
args=p.parse_args()
vendor=args.vendor.resolve()
assert (vendor/'autoload.php').is_file()
installed=json.loads((vendor/'composer/installed.json').read_text())
packages=installed['packages'] if isinstance(installed,dict) else installed
framework=next(p for p in packages if p['name']=='symfony/framework-bundle')
version=framework['version'].lstrip('v')
assert version.startswith('8.2.'),version
args.output.mkdir(parents=True,exist_ok=True)
(args.output/'framework.json').write_text(json.dumps(framework,indent=2))
print('TENSEKAI_SYMFONY_VERSION',version,flush=True)
with tempfile.TemporaryDirectory(prefix='saker-symfony-native-') as td:
    base=pathlib.Path(td);app=base/'app'
    for d in ['public','config','storage/logs','storage/framework/cache']:
        (app/d).mkdir(parents=True,exist_ok=True)
    (app/'vendor').symlink_to(vendor,target_is_directory=True)
    (app/'composer.json').write_text(json.dumps({'name':'saker/symfony-fixture','require':{'symfony/framework-bundle':version}}))
    (app/'compat.php').write_bytes((ROOT/'compat/phrunner.php').read_bytes())
    if args.official_only:
        assert args.export_app, 'official-only is restricted to exported fixtures'
        installed=json.loads((vendor/'composer/installed.json').read_text())
        packages=installed['packages'] if isinstance(installed,dict) else installed
        assert any(x['name']=='tensekai/adapter-symfony' and x.get('extra',{}).get('tensekai',{}).get('snapshot-abi')==1 for x in packages), 'official Maseki not installed'
        assert (vendor/'tensekai/adapter-symfony/src/SnapshotDispatcher.php').is_file()
    else:
        shutil.copytree(ROOT/'adapters/php/src',app/'saker-callback')
    (app/'.phrunner-generation').write_text('fixture')
    (app/'Kernel.php').write_text(r'''<?php
use Symfony\Bundle\FrameworkBundle\Kernel\MicroKernelTrait;
use Symfony\Component\DependencyInjection\Loader\Configurator\ContainerConfigurator;
use Symfony\Component\Routing\Loader\Configurator\RoutingConfigurator;
use Symfony\Component\HttpKernel\Kernel;
use Symfony\Component\HttpFoundation\Request;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpFoundation\Cookie;
final class FixtureState {
    public ?string $identity=null;
    public int $tenseiResetCount=0;
    public function reset():void {$this->identity=null;if(getenv('TENSEI_DETAIL')==='1')++$this->tenseiResetCount;}
}
final class FixtureUnresetState {
    public ?string $identity=null;
}
// Real Doctrine DBAL, shared identically by the reference and Saker arms.
final class FixtureDatabase {
    private ?\Doctrine\DBAL\Connection $connection=null;
    public function run(callable $fn): mixed {
        $pg=getenv('TENSEKAI_FIXTURE_DB_ENGINE')==='postgres';
        $params=[
            'driver'=>$pg?'pdo_pgsql':'pdo_mysql','host'=>'127.0.0.1','port'=>$pg?15432:13306,
            'dbname'=>'phrunner_ci','user'=>'phrunner_ci','password'=>'phrunner-ci-test-only',
            'driverOptions'=>[\PDO::ATTR_PERSISTENT=>false,\PDO::ATTR_EMULATE_PREPARES=>false],
        ];
        if ($pg) {
            $params['sslmode']='disable';
            $params['driverOptions'][\PDO::ATTR_TIMEOUT]=5;
        } else {$params['charset']='utf8mb4';}
        $this->connection ??= \Doctrine\DBAL\DriverManager::getConnection($params);
        try {return $fn($this->connection);}
        finally {$this->reset();}
    }
    public function reset(): void {
        if ($this->connection===null) return;
        try {
            if ($this->connection->isTransactionActive()) $this->connection->rollBack();
        } finally {$this->connection->close(); $this->connection=null;}
    }
}
final class FixtureKernel extends Kernel {
    use MicroKernelTrait;
    private string $fixtureBoot;
    public function __construct(private string $fixtureAutoload) {
        parent::__construct('prod',false);
        $this->fixtureBoot=bin2hex(random_bytes(8));
    }
    public function __clone() {
        parent::__clone();
        // The official Symfony local worker runner clones the kernel after shutdown.
        $this->fixtureBoot=bin2hex(random_bytes(8));
    }
    public function getProjectDir():string {return __DIR__;}
    public function getCacheDir():string {return __DIR__.'/storage/framework/cache';}
    public function getLogDir():string {return __DIR__.'/storage/logs';}
    private function configureContainer(ContainerConfigurator $container):void {
        $container->extension('framework',['secret'=>'fixture-only','http_method_override'=>false]);
        $container->services()->set('fixture.state',FixtureState::class)->public()
            ->tag('kernel.reset',['method'=>'reset']);
        $container->services()->set('fixture.unreset',FixtureUnresetState::class)->public();
        if (getenv('TENSEKAI_FIXTURE_DB')==='1') {
            $container->services()->set('fixture.database',FixtureDatabase::class)->public()
                ->tag('kernel.reset',['method'=>'reset']);
        }
    }
    private function configureRoutes(RoutingConfigurator $routes):void {
        $routes->add('probe','/probe')->controller([$this,'probe'])->methods(['GET','POST']);
        $routes->add('jit','/__jit')->controller([$this,'jit'])->methods(['GET']);
        $routes->add('sandbox_epoch','/__sandbox/epoch/{value}')->controller([$this,'epochProbe'])->methods(['GET','POST']);
        $routes->add('sandbox_probe','/__sandbox/{value}')->controller([$this,'sandboxProbe'])->methods(['GET']);
        if (getenv('TENSEKAI_FIXTURE_DB')==='1') {
            foreach (['connect','user','search','crud'] as $operation) {
                $routes->add('db_'.$operation,'/db/'.$operation)->controller([$this,'database'])
                    ->defaults(['operation'=>$operation])->methods([$operation==='crud'?'POST':'GET']);
            }
            $routes->add('db_rollback','/__db_rollback')->controller([$this,'database'])
                ->defaults(['operation'=>'rollback'])->methods(['POST']);
            $routes->add('db_isolation','/__db_pool_isolation')->controller([$this,'database'])
                ->defaults(['operation'=>'isolation'])->methods(['POST']);
        }
    }
    public function database(string $operation):JsonResponse {
        $data=$this->getContainer()->get('fixture.database')->run(static function (\Doctrine\DBAL\Connection $db) use ($operation):array {
            switch ($operation) {
                case 'connect':
                    if ((int)$db->fetchOne('SELECT 1')!==1) throw new \RuntimeException('Connection probe failed');
                    return ['ok'=>true];
                case 'user':
                    $row=$db->fetchAssociative('SELECT id,name FROM phrunner_bench_authors WHERE id=?',[42]);
                    if ($row===false || (int)$row['id']!==42 || $row['name']!=='Author 42') throw new \RuntimeException('Unexpected author');
                    return ['id'=>(int)$row['id'],'name'=>$row['name']];
                case 'search':
                    $rows=$db->fetchAllAssociative('SELECT p.id,p.title,a.name AS author FROM phrunner_bench_posts p JOIN phrunner_bench_authors a ON a.id=p.author_id WHERE p.id>=? ORDER BY p.id LIMIT 25',[100]);
                    if (count($rows)!==25) throw new \RuntimeException('Unexpected search');
                    return array_map(static fn($r)=>['id'=>(int)$r['id'],'title'=>$r['title'],'author'=>$r['author']],$rows);
                case 'crud':
                    $db->beginTransaction();
                    try {
                        if (getenv('TENSEKAI_FIXTURE_DB_ENGINE')==='postgres') {
                            $id=$db->fetchOne('INSERT INTO phrunner_bench_writes (value) VALUES (?) RETURNING id',['created']);
                            if ($id===false) throw new \RuntimeException('Insert failed');
                        } else {
                            if ($db->insert('phrunner_bench_writes',['value'=>'created'])!==1) throw new \RuntimeException('Insert failed');
                            $id=$db->lastInsertId();
                        }
                        if ($db->update('phrunner_bench_writes',['value'=>'updated'],['id'=>$id])!==1
                            || $db->fetchOne('SELECT value FROM phrunner_bench_writes WHERE id=?',[$id])!=='updated'
                            || $db->delete('phrunner_bench_writes',['id'=>$id])!==1) throw new \RuntimeException('CRUD mismatch');
                        $db->commit();
                    } catch (\Throwable $e) {
                        if ($db->isTransactionActive()) $db->rollBack();
                        throw $e;
                    }
                    return ['ok'=>true];
                case 'rollback':
                    $db->beginTransaction();
                    try {
                        if (getenv('TENSEKAI_FIXTURE_DB_ENGINE')==='postgres') {
                            $id=$db->fetchOne('INSERT INTO phrunner_bench_writes (value) VALUES (?) RETURNING id',['rollback']);
                            if ($id===false) throw new \RuntimeException('Insert failed');
                        } else {
                            if ($db->insert('phrunner_bench_writes',['value'=>'rollback'])!==1) throw new \RuntimeException('Insert failed');
                            $id=$db->lastInsertId();
                        }
                    } finally {$db->rollBack();}
                    if ($db->isTransactionActive() || (int)$db->fetchOne('SELECT COUNT(*) FROM phrunner_bench_writes WHERE id=?',[$id])!==0) throw new \RuntimeException('Rollback failed');
                    return ['rollback'=>true];
                case 'isolation':
                    if (getenv('TENSEKAI_FIXTURE_DB_ENGINE')==='postgres') {
                        $row=$db->fetchAssociative("SELECT current_setting('application_name') AS marker, current_database() AS db, CASE WHEN to_regclass('pg_temp.saker_pool_canary') IS NULL AND NOT EXISTS(SELECT 1 FROM pg_prepared_statements WHERE name='saker_pool_probe') AND NOT EXISTS(SELECT 1 FROM pg_locks WHERE locktype='advisory' AND pid=pg_backend_pid()) AND NOT EXISTS(SELECT 1 FROM pg_listening_channels()) THEN 1 ELSE 0 END AS clean");
                        if ($row===false || $row['marker']!=='' || $row['db']!=='phrunner_ci' || (int)$row['clean']!==1 || $db->isTransactionActive()) throw new \RuntimeException('Dirty PostgreSQL pooled session');
                        foreach (["SET application_name='synthetic'","CREATE TEMP TABLE saker_pool_canary(v int)","PREPARE saker_pool_probe AS SELECT 1","SELECT pg_advisory_lock(941338)","LISTEN saker_pool_channel"] as $sql) $db->executeStatement($sql);
                        return ['clean'=>true];
                    }
                    $row=$db->fetchAssociative("SELECT @saker_pool_canary AS marker, @@autocommit AS ac, DATABASE() AS db");
                    if ($row===false || !array_key_exists('marker',$row) || $row['marker']!==null || (int)$row['ac']!==1 || $row['db']!=='phrunner_ci') throw new \RuntimeException('Dirty pooled session');
                    $db->executeStatement("SET @saker_pool_canary = 'synthetic'");
                    return ['clean'=>true];
            }
            throw new \RuntimeException('Unknown operation');
        });
        if ($operation==='rollback' || $operation==='isolation') {
            $data+=['boot'=>$this->fixtureBoot,'autoload'=>$this->fixtureAutoload];
        }
        return new JsonResponse($data);
    }
    public function epochProbe(Request $request,string $value):JsonResponse {
        $response=$this->sandboxProbe($request,$value);
        $data=json_decode($response->getContent(),true,512,JSON_THROW_ON_ERROR);
        $data['method']=$request->getMethod();
        $data['query']=$request->query->get('canary');
        $data['body']=$request->getPayload()->get('payload');
        return new JsonResponse($data);
    }
    public function sandboxProbe(Request $request, string $value):JsonResponse {
        $container=$this->getContainer();
        $state=$container->get('fixture.unreset');
        $previous=$state->identity;
        $identity=$request->headers->get('X-Fixture-Identity');
        if ($identity!==null) $state->identity=$identity;
        return new JsonResponse(['previous'=>$previous,'identity'=>$state->identity,'route'=>$value,
            'kernel_binding'=>$container->get('kernel')===$this,
            'boot'=>$this->fixtureBoot,'autoload'=>$this->fixtureAutoload]);
    }
    public function jit():JsonResponse {
        $status=opcache_get_status(false);
        return new JsonResponse(['opcache'=>is_array($status)&&($status['opcache_enabled']??false),'jit'=>is_array($status)?($status['jit']??null):null]);
    }
    public function probe(Request $request):JsonResponse {
        $state=$this->getContainer()->get('fixture.state');
        $identity=$request->headers->get('X-Fixture-Identity');
        if($identity!==null) $state->identity=$identity;
        $data=[
            'identity'=>$state->identity,
            'header'=>$identity,
            'cookie'=>$request->cookies->get('fixture'),
            'boot'=>$request->query->get('bench')==='1'?null:$this->fixtureBoot,
            'autoload'=>$request->query->get('bench')==='1'?null:$this->fixtureAutoload,
        ];
        if($request->query->get('bench')!=='1') {
            $data['query']=$request->query->get('canary');
            $data['body']=$request->getPayload()->get('payload');
            $data['auth']=$request->headers->get('Authorization');
        }
        $response=new JsonResponse($data);
        if($identity!==null) $response->headers->setCookie(Cookie::create('fixture',$identity));
        return $response;
    }
}
''')
    (app/'public/index.php').write_text(r'''<?php
use Symfony\Component\HttpFoundation\Request;
if (getenv('TENSEKAI_COMPARE_SYMFONY_RUNTIME') === '1') {
    // Standard Symfony Runtime entrypoint, not our diagnostic worker trampoline.
    // Composer's generated runtime autoloader re-includes this front controller.
    require_once dirname(__DIR__).'/vendor/autoload_runtime.php';
    require_once dirname(__DIR__).'/Kernel.php';
    return static fn()=>new FixtureKernel(bin2hex(random_bytes(8)));
}
require_once dirname(__DIR__).'/compat.php';
if (getenv('TENSEKAI_COMPARE_CALLBACK') === '1') {
    require_once dirname(__DIR__).'/vendor/autoload.php';
    require_once dirname(__DIR__).'/Kernel.php';
    require_once dirname(__DIR__).'/saker-callback/Http.php';
    require_once dirname(__DIR__).'/saker-callback/Symfony.php';
    require_once dirname(__DIR__).'/saker-callback/SymfonySandbox.php';
    $id=bin2hex(random_bytes(8));
    if (\Saker\Callback\Symfony::serve(static fn()=>new FixtureKernel($id),
        warm:getenv('TENSEKAI_SYMFONY_LOCAL')!=='1', sandbox:getenv('TENSEKAI_COMPARE_SANDBOX')==='1')) return;
}
$warm=phrunner_run_once(static function(){
    require_once dirname(__DIR__).'/vendor/autoload.php';
    require_once dirname(__DIR__).'/Kernel.php';
    $autoload=bin2hex(random_bytes(8));
    if(getenv('TENSEKAI_SYMFONY_LOCAL')==='1')return $autoload;
    $kernel=new FixtureKernel($autoload);
    $kernel->boot();
    return $kernel;
});
phrunner_on_request(static function() use($warm){
    $kernel=is_string($warm)?new FixtureKernel($warm):$warm;
    $request=Request::createFromGlobals();
    $response=$kernel->handle($request);
    $response->send(false);
    $kernel->terminate($request,$response);
},native_http:true);
''')
    if args.export_app:
        if args.official_only:
            entry=app/'public/index.php'; source=entry.read_text()
            begin=source.index("if (getenv('TENSEKAI_COMPARE_CALLBACK') === '1') {")
            end=source.index("\n$warm=phrunner_run_once",begin)
            entry.write_text(source[:begin]+source[end:])
            assert not (app/'saker-callback').exists()
            assert 'saker-callback' not in entry.read_text()
        shutil.copytree(app,args.export_app)
        raise SystemExit(0)
    results={}
    identities=['alpha',None,'beta',None,'gamma',None]
    for mode in ('classic','warm','local'):
        with socket.socket() as s:s.bind(('127.0.0.1',0));port=s.getsockname()[1]
        cfg=base/(mode+'.toml')
        cfg.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=1\nmax_inflight=16\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ROOT/"php.ini"))}\npersistent={str(mode!="classic").lower()}\n')
        env=dict(os.environ,APP_ENV='prod',APP_DEBUG='0',TENSEKAI_SYMFONY_LOCAL='0' if mode=='warm' else '1')
        env.pop('TENSEKAI_EXPERIMENTAL_PERSISTENT_BOOTSTRAP',None)
        with (args.output/(mode+'.log')).open('wb') as log:
            proc=subprocess.Popen([str(args.binary.resolve()),'--config',str(cfg)],cwd=ROOT,env=env,stdout=log,stderr=subprocess.STDOUT)
            rows=[];failures=[];isolation=[]
            def get(identity):
                c=http.client.HTTPConnection('127.0.0.1',port,timeout=10)
                try:
                    headers={'Accept':'application/json'}
                    if identity is not None:headers.update({'X-Fixture-Identity':identity,'Cookie':'fixture='+identity})
                    c.request('GET','/probe',headers=headers)
                    r=c.getresponse();body=r.read()
                    assert r.status==200,(mode,r.status,body[:300])
                    row=json.loads(body)
                    row['set_cookie']=bool(r.getheader('Set-Cookie'))
                    return row
                finally:c.close()
            def check(row,identity):
                rows.append(row)
                for key in ('identity','header','cookie'):
                    if row.get(key)!=identity:isolation.append((key,identity,row.get(key)))
                if row['set_cookie']!=(identity is not None):isolation.append(('set_cookie',identity,row['set_cookie']))
            try:
                for _ in range(100):
                    assert proc.poll() is None,(mode,proc.returncode)
                    try:first=get(identities[0]);break
                    except OSError:time.sleep(.1)
                else:raise AssertionError('Symfony fixture not ready')
                check(first,identities[0])
                for identity in identities[1:]:check(get(identity),identity)
                for key,expected in [('boot',1 if mode=='warm' else len(rows)),('autoload',len(rows) if mode=='classic' else 1)]:
                    actual=len({r[key] for r in rows})
                    if actual!=expected:failures.append((key+' lifetime',expected,actual))
            except (AssertionError,RuntimeError,OSError,ValueError,KeyError,http.client.HTTPException) as exc:
                failures.append(('execution',str(exc)))
            finally:
                if proc.poll() is None:proc.send_signal(signal.SIGINT)
                try:proc.wait(timeout=20)
                except subprocess.TimeoutExpired:proc.kill();proc.wait()
            if proc.returncode!=0:failures.append(('server exit',proc.returncode))
            failures.extend(isolation)
            results[mode]={'passed':not failures,'failures':failures,'isolation_failures':isolation,'rows':rows}
            print('TENSEKAI_SYMFONY_PROBE',mode,json.dumps(results[mode]),flush=True)
    (args.output/'results.json').write_text(json.dumps(results,indent=2))
    assert results['classic']['passed'],results['classic']['failures']
    assert not any(results[m]['isolation_failures'] for m in ('warm','local')),results
    if not any(results[m]['passed'] for m in ('warm','local')):
        print('TENSEKAI_SYMFONY_NATIVE_NOT_VALIDATED',flush=True)
        if not args.probe:raise SystemExit(1)
    else:print('TENSEKAI_SYMFONY_PROBE_PASS',','.join(m for m in ('warm','local') if results[m]['passed']),flush=True)
