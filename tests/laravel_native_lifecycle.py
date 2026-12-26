#!/usr/bin/env python3
"""Compare real Laravel with classic, fully warm and request-local app lifecycles.
Use a Composer vendor tree resolved against supported Laravel 13 releases.
This is an exploratory compatibility test, NOT a certified integration.
No framework source, runtime adapter or Laravel-specific server code.
"""
import shutil
import argparse,http.client,json,os,pathlib,signal,socket,subprocess,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
p=argparse.ArgumentParser()
p.add_argument('--vendor',required=True,type=pathlib.Path)
p.add_argument('--binary',type=pathlib.Path,default=ROOT/'target/release/phrunner')
p.add_argument('--output',type=pathlib.Path,default=ROOT/'benchmark-results/laravel-native')
p.add_argument('--probe',action='store_true',help='report native failures without treating them as a successful compatibility gate')
p.add_argument('--export-app',type=pathlib.Path,help='export the identical real framework fixture without starting the server')
p.add_argument('--official-only',action='store_true',help='export with an installed independent Maseki; omit historical combined adapter')
args=p.parse_args()
vendor=args.vendor.resolve()
assert (vendor/'autoload.php').is_file() and (vendor/'laravel/framework/src/Illuminate/Foundation/Application.php').is_file()
args.output.mkdir(parents=True,exist_ok=True)
installed=json.loads((vendor/'composer/installed.json').read_text())
packages=installed['packages'] if isinstance(installed,dict) else installed
framework=next(p for p in packages if p['name']=='laravel/framework')
framework_version=framework['version'].lstrip('v')
assert framework_version.startswith('13.'),framework_version
(args.output/'framework.json').write_text(json.dumps(framework,indent=2))
print('TENSEKAI_LARAVEL_VERSION',framework_version,flush=True)
with tempfile.TemporaryDirectory(prefix='saker-laravel-native-') as td:
    base=pathlib.Path(td);app=base/'app'
    for d in ['public','bootstrap/cache','config','routes','storage/logs','storage/framework/cache/data','storage/framework/sessions','storage/framework/views']:
        (app/d).mkdir(parents=True,exist_ok=True)
    (app/'vendor').symlink_to(vendor,target_is_directory=True)
    manifest={'name':'saker/laravel-fixture','require':{'laravel/framework':framework_version}}
    if any(p['name']=='laravel/octane' for p in packages):
        # Same dependency tree for all arms; enable Octane provider only in its own arm.
        manifest['extra']={'laravel':{'dont-discover':['laravel/octane']}}
    (app/'composer.json').write_text(json.dumps(manifest))
    (app/'compat.php').write_bytes((ROOT/'compat/phrunner.php').read_bytes())
    if args.official_only:
        assert args.export_app, 'official-only is restricted to exported fixtures'
        installed=json.loads((vendor/'composer/installed.json').read_text())
        packages=installed['packages'] if isinstance(installed,dict) else installed
        assert any(x['name']=='tensekai/adapter-laravel' and x.get('extra',{}).get('tensekai',{}).get('snapshot-abi')==1 for x in packages), 'official Maseki not installed'
        assert (vendor/'tensekai/adapter-laravel/src/SnapshotDispatcher.php').is_file()
    else:
        shutil.copytree(ROOT/'adapters/php/src',app/'saker-callback')
        shutil.copyfile(ROOT/'tests/fixtures/laravel-cleanup-baseline.php',app/'saker-callback/LaravelBaseline.php')
    (app/'.phrunner-generation').write_text('fixture')
    for source,dest in [('laravel-database-config.php','config/database.php'),('laravel-database-routes.php','routes/database.php'),('laravel-database-author.php','routes/database-author.php')]:
        shutil.copyfile(ROOT/'tests/fixtures'/source,app/dest)
    (app/'bootstrap/app.php').write_text(r'''<?php
use Illuminate\Foundation\Application;
use Illuminate\Support\Facades\Route;
use Illuminate\Support\Facades\Auth;
use Illuminate\Support\Facades\Cookie;
use Illuminate\Auth\GenericUser;
$builder=Application::configure(basePath: dirname(__DIR__));
if (getenv('TENSEKAI_COMPARE_OCTANE')==='1' || getenv('TENSEKAI_COMPARE_SANDBOX')==='1') {
    $builder->withProviders([\Laravel\Octane\OctaneServiceProvider::class]);
}
$app=$builder
    ->withRouting(using: static function () {
        if (getenv('TENSEKAI_FIXTURE_DB')==='1') require dirname(__DIR__).'/routes/database.php';
        // Dedicated correctness probes; excluded from timed routing workload.
        Route::get('/__sandbox/{value}', static function (string $value) {
            $identity=request()->header('X-Fixture-Identity');
            $previousConfig=config('fixture.sandbox_canary');
            $previousBinding=app()->bound('fixture.ephemeral')?app('fixture.ephemeral'):null;
            if ($identity!==null) {
                config(['fixture.sandbox_canary'=>$identity]);
                app()->instance('fixture.ephemeral',$identity);
            }
            return response()->json([
                'previous_config'=>$previousConfig,
                'previous_binding'=>$previousBinding,
                'config'=>config('fixture.sandbox_canary'),
                'binding'=>app()->bound('fixture.ephemeral')?app('fixture.ephemeral'):null,
                'scope'=>app('fixture.scope'),
                'identity'=>$identity,
                'route'=>$value,
                'request_binding'=>app('request')===request(),
                'application_binding'=>app('app')===app(),
                'boot'=>app('fixture.boot'),
                'autoload'=>app('fixture.autoload'),
            ]);
        });
        Route::get('/__sandbox_profile', static function () {
            return response()->json([
                'memory_used'=>memory_get_usage(false),
                'memory_allocated'=>memory_get_usage(true),
                'memory_peak'=>memory_get_peak_usage(true),
                'gc'=>gc_status(),
                'autoload'=>app('fixture.autoload'),
                'boot'=>app('fixture.boot'),
            ]);
        });
        Route::get('/__jit', static function () {
            $status=opcache_get_status(false);
            return response()->json(['opcache'=>is_array($status)&&($status['opcache_enabled']??false),'jit'=>is_array($status)?($status['jit']??null):null]);
        });
        Route::match(['GET','POST'],'/probe', static function () {
            $identity = request()->header('X-Fixture-Identity');
            if ($identity !== null) {
                Auth::guard()->setUser(new GenericUser(['id'=>$identity]));
                Cookie::queue('fixture', $identity);
            }
            $data = [
                'identity'=>Auth::id(),
                'scope'=>app('fixture.scope'),
                'cookie'=>Cookie::queued('fixture')?->getValue(),
                'header'=>request()->header('X-Fixture-Identity'),
                'boot'=>request()->query('bench')==='1'?null:app('fixture.boot'),
                'autoload'=>request()->query('bench')==='1'?null:app('fixture.autoload'),
            ];
            if (request()->query('bench') !== '1') {
                $data['query']=request()->query('canary');
                $data['body']=request()->input('payload');
                $data['auth']=request()->header('Authorization');
            }
            return response()->json($data);
        });
    })
    // Register the standard Laravel exception handler, including 404/405 responses.
    ->withExceptions()
    ->create();
if (getenv('TENSEKAI_COMPARE_OCTANE')==='1' || getenv('TENSEKAI_COMPARE_CAIRO')==='1') {
    $app->instance('fixture.boot',bin2hex(random_bytes(8)));
    $app->instance('fixture.autoload',defined('TENSEKAI_FIXTURE_OCTANE_AUTOLOAD')?TENSEKAI_FIXTURE_OCTANE_AUTOLOAD:bin2hex(random_bytes(8)));
    $app->scoped('fixture.scope',static fn()=>request()->header('X-Fixture-Identity'));
}
return $app;
''')
    front=r'''<?php
use Illuminate\Http\Request;
use Illuminate\Contracts\Http\Kernel;
if (getenv('TENSEKAI_COMPARE_OCTANE')==='1') {
    // Execute the upstream Octane worker unchanged (including sandbox clone,
    // request events, cleanup and operationReleased).
    define('TENSEKAI_FIXTURE_OCTANE_AUTOLOAD',bin2hex(random_bytes(8)));
    require dirname(__DIR__).'/vendor/laravel/octane/bin/frankenphp-worker.php';
    return;
}
require_once dirname(__DIR__).'/compat.php';
function fixture_application(string $autoload) {
    $app=require dirname(__DIR__).'/bootstrap/app.php';
    $app->instance('fixture.boot',bin2hex(random_bytes(8)));
    $app->instance('fixture.autoload',$autoload);
    $app->scoped('fixture.scope',static fn()=>request()->header('X-Fixture-Identity'));
    return $app;
}
if (getenv('TENSEKAI_COMPARE_CALLBACK') === '1') {
    require_once dirname(__DIR__).'/vendor/autoload.php';
    require_once dirname(__DIR__).'/saker-callback/Http.php';
    require_once dirname(__DIR__).'/saker-callback/'.(getenv('TENSEKAI_FIXTURE_LEGACY_CLEANUP')==='1'?'LaravelBaseline.php':'Laravel.php');
    require_once dirname(__DIR__).'/saker-callback/LaravelSandbox.php';
    $id=bin2hex(random_bytes(8));
    if (\Saker\Callback\Laravel::serve(static fn()=>fixture_application($id),
        warm:getenv('TENSEKAI_FIXTURE_LOCAL_APP')!=='1', sandbox:getenv('TENSEKAI_COMPARE_SANDBOX')==='1')) return;
}
$warm=phrunner_run_once(static function(){
    require_once dirname(__DIR__).'/vendor/autoload.php';
    $autoload=bin2hex(random_bytes(8));
    if(getenv('TENSEKAI_FIXTURE_LOCAL_APP')==='1') return $autoload;
    $app=fixture_application($autoload);
    // Warm the real kernel/providers/routes before accepting HTTP. The
    // request used for bootstrap is neutral, not a real user's identity.
    $app->instance('request',Request::create('/'));
    $app->make(Kernel::class)->bootstrap();
    return $app;
});
phrunner_on_request(static function() use($warm) {
    $app=is_string($warm)?fixture_application($warm):$warm;
    $app->handleRequest(Request::capture());
},native_http:true);
'''
    (app/'public/index.php').write_text(front)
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
    for mode in ['classic','warm','local']:
        with socket.socket() as s:
            s.bind(('127.0.0.1',0));port=s.getsockname()[1]
        cfg=base/(mode+'.toml')
        cfg.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=1\nmax_inflight=16\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ROOT/"php.ini"))}\npersistent={str(mode!="classic").lower()}\n')
        env=dict(os.environ,APP_ENV='testing',APP_DEBUG='false',APP_KEY='base64:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=',SESSION_DRIVER='array',CACHE_STORE='array',LOG_CHANNEL='stderr',TENSEKAI_FIXTURE_LOCAL_APP='0' if mode=='warm' else '1')
        env.pop('TENSEKAI_EXPERIMENTAL_PERSISTENT_BOOTSTRAP',None)
        with (args.output/(mode+'.log')).open('wb') as log:
            proc=subprocess.Popen([str(args.binary.resolve()),'--config',str(cfg)],cwd=ROOT,env=env,stdout=log,stderr=subprocess.STDOUT)
            def get(identity=None):
                conn=http.client.HTTPConnection('127.0.0.1',port,timeout=5)
                try:
                    headers={'Accept':'application/json'}
                    if identity is not None:headers['X-Fixture-Identity']=identity
                    conn.request('GET','/probe',headers=headers)
                    r=conn.getresponse();body=r.read()
                    assert r.status==200,(mode,r.status,body[:300])
                    return json.loads(body)
                finally:conn.close()
            rows=[];failures=[];isolation_failures=[]
            try:
                for _ in range(100):
                    assert proc.poll() is None,(mode,proc.returncode)
                    try:first=get('alpha');break
                    except OSError:time.sleep(.1)
                else:raise AssertionError('Laravel fixture not ready')
                rows.append(first)
                for identity in [None,'beta',None,'gamma',None]:
                    rows.append(get(identity))
                for row,identity in zip(rows,['alpha',None,'beta',None,'gamma',None]):
                    for k in ['identity','scope','cookie','header']:
                        if row[k]!=identity:
                            isolation_failures.append((k,identity,row[k]))
                failures.extend(isolation_failures)
                boot_count=len({r['boot'] for r in rows})
                autoload_count=len({r['autoload'] for r in rows})
                if boot_count!=(1 if mode=='warm' else len(rows)):
                    failures.append(('application lifetime',1 if mode=='warm' else len(rows),boot_count))
                if autoload_count!=(len(rows) if mode=='classic' else 1):
                    failures.append(('autoload lifetime',len(rows) if mode=='classic' else 1,autoload_count))
            except (AssertionError,RuntimeError,OSError,ValueError,http.client.HTTPException) as exc:
                failures.append(('execution',str(exc)))
            finally:
                if proc.poll() is None:proc.send_signal(signal.SIGINT)
                try:proc.wait(timeout=20)
                except subprocess.TimeoutExpired:proc.kill();proc.wait()
            if proc.returncode!=0:failures.append(('server exit',proc.returncode))
            results[mode]={'passed':not failures,'isolation_failures':isolation_failures,'failures':failures,'rows':rows}
            print('TENSEKAI_LARAVEL_PROBE',mode,json.dumps(results[mode]),flush=True)
    (args.output/'results.json').write_text(json.dumps(results,indent=2))
    assert results['classic']['passed'],results['classic']['failures']
    # Probe mode tolerates unvalidated persistence or execution errors, but
    # an observed cross-request identity leak is always a failed checkpoint.
    assert not any(results[m]['isolation_failures'] for m in ('warm','local')),results
    if not any(results[m]['passed'] for m in ('warm','local')):
        print('TENSEKAI_LARAVEL_NATIVE_NOT_VALIDATED: no passing reusable lifecycle',flush=True)
        if not args.probe:raise SystemExit(1)
    else:
        print('TENSEKAI_LARAVEL_PROBE_PASS',','.join(m for m in ('warm','local') if results[m]['passed']),flush=True)
