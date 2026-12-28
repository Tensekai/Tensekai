#!/usr/bin/env python3
"""Verify a fresh Composer-installed application against the signed v0.3.0 runtime.
Uses local synthetic requests only; no production service or user data."""
import http.client, json, os, pathlib, shutil, socket, subprocess as sp, sys, time

runtime, app, out = [pathlib.Path(p).resolve() for p in sys.argv[1:4]]
framework, series = sys.argv[4:6]
variant = sys.argv[6] if len(sys.argv)>6 else "original"
assert os.environ.get("GITHUB_ACTIONS") == "true"
out.mkdir(parents=True, exist_ok=True)
php = str(runtime / "php-cli")
env = dict(os.environ)
for k in list(env):
    if k.startswith(("TENSEI_", "TENSEKAI_", "OCTANE_", "CAIRO_")):
        del env[k]
env.update(APP_ENV="prod" if framework == "symfony" else "testing",
           APP_DEBUG="0", APP_KEY="base64:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=",
           SESSION_DRIVER="array", CACHE_STORE="array", LOG_CHANNEL="stderr",
           PHP_INI_SCAN_DIR="", USE_ZEND_ALLOC="1")
composer = shutil.which("composer")
assert composer
def run(*args, cwd=None):
    sp.run(args, cwd=cwd, env=env, check=True, timeout=240)
package = {"laravel":"laravel/laravel","symfony":"symfony/skeleton"}[framework]
run(php, "-n", composer, "create-project", "--prefer-dist", "--no-interaction", "--no-dev",
    package, str(app), series + ".*")
run(php, "-n", composer, "--working-dir="+str(app), "require",
    "tensekai/adapter-"+framework+":0.3.0", "--no-interaction", "--prefer-dist", "--update-no-dev")
lock=json.loads((app/"composer.lock").read_text())
adapter=next(x for x in lock["packages"] if x["name"]=="tensekai/adapter-"+framework)
assert adapter["version"].lstrip("v")=="0.3.0"
shutil.copy2(app/"composer.lock", out/"composer.lock")
front=app/"public/index.php"
shutil.copy2(front, out/"stock-index.php")
if framework=="laravel":
    # Guard first, then retain the ordinary Classic maintenance and HTTP entrypoint.
    # The warm behavior of Laravel maintenance is independently tested, not assumed.
    front.write_text(r"""<?php
declare(strict_types=1);
require_once dirname(__DIR__).'/vendor/autoload.php';
$factory = static fn () => require dirname(__DIR__).'/bootstrap/app.php';
if (\Tensekai\Adapters\Laravel\Laravel::serve($factory)) return;
define('LARAVEL_START', microtime(true));
if (file_exists($maintenance = dirname(__DIR__).'/storage/framework/maintenance.php')) {
    require $maintenance;
}
$factory()->handleRequest(\Illuminate\Http\Request::capture());
""")
    with (app/"routes/web.php").open("a") as file:
        file.write(r"""
\Illuminate\Support\Facades\Route::get('/tensekai-probe', static function (\Illuminate\Http\Request $request) {
    return response()->json(['identity'=>$request->header('X-Fixture-Identity'), 'cookie'=>$request->cookie('fixture')]);
});
""")
else:
    # Symfony Runtime autoload cannot be required after vendor/autoload.php has already been loaded.
    # Preserve the original front controller as evidence; this explicit kernel recipe is tested separately.
    front.write_text(r"""<?php
declare(strict_types=1);
require_once dirname(__DIR__).'/vendor/autoload.php';
$factory = static function () {
    (new \Symfony\Component\Dotenv\Dotenv())->bootEnv(dirname(__DIR__).'/.env');
    $environment = $_SERVER['APP_ENV'] ?? $_ENV['APP_ENV'] ?? 'prod';
    $debug = filter_var($_SERVER['APP_DEBUG'] ?? $_ENV['APP_DEBUG'] ?? false, FILTER_VALIDATE_BOOL);
    return new \App\Kernel($environment, $debug);
};
if (\Tensekai\Adapters\Symfony\Symfony::serve($factory)) return;
$kernel=$factory();
$request=\Symfony\Component\HttpFoundation\Request::createFromGlobals();
error_log('FRESH_SYMFONY_CLASSIC_CONTEXT '.json_encode([
    'environment'=>$kernel->getEnvironment(), 'debug'=>$kernel->isDebug(),
    'requestUri'=>$request->getRequestUri(), 'pathInfo'=>$request->getPathInfo(),
    'baseUrl'=>$request->getBaseUrl(), 'scriptName'=>$_SERVER['SCRIPT_NAME']??null,
    'scriptFilename'=>basename($_SERVER['SCRIPT_FILENAME']??''), 'appEnv'=>getenv('APP_ENV'),
    'method'=>$request->getMethod(), 'scheme'=>$request->getScheme(), 'host'=>$request->getHost(),
    'projectDir'=>$kernel->getProjectDir(),'cacheDir'=>$kernel->getCacheDir(),'buildDir'=>$kernel->getBuildDir(),
    'routeCache'=>array_map(static fn($p)=>[basename($p),hash_file('sha256',$p),str_contains(file_get_contents($p),'tensekai-probe')],glob($kernel->getCacheDir().'/*url_matching_routes.php')?:[])
]));
// Diagnostic only: surface the actual exception without dispatching twice.
$response=$kernel->handle($request, \Symfony\Component\HttpKernel\HttpKernelInterface::MAIN_REQUEST, false);
$response->send();
$kernel->terminate($request,$response);
""")
    ctrl=app/"src/Controller/ProbeController.php";ctrl.parent.mkdir(parents=True,exist_ok=True)
    ctrl.write_text(r"""<?php
namespace App\Controller;
use Symfony\Component\HttpFoundation\JsonResponse;
use Symfony\Component\HttpFoundation\Request;
final class ProbeController {
    public function probe(Request $request): JsonResponse {
        return new JsonResponse(['identity'=>$request->headers->get('X-Fixture-Identity'), 'cookie'=>$request->cookies->get('fixture')]);
    }
}
""")
    route=app/"config/routes/tensekai_probe.yaml"
    route.parent.mkdir(parents=True,exist_ok=True)
    route.write_text("tensekai_probe:\n  path: /tensekai-probe\n  controller: App\\Controller\\ProbeController::probe\n  methods: [GET]\n")
    run(php,"-n","bin/console","cache:clear","--no-warmup","--env=prod","--no-debug",cwd=app)
    run(php,"-n","bin/console","cache:warmup","--env=prod","--no-debug",cwd=app)
    run(php,"-n","bin/console","debug:router","--env=prod","--no-debug",cwd=app)
    # Separate synthetic CLI reference: same warmed application and kernel, no HTTP replay.
    check=app/"fixture-cli-reference.php"
    check.write_text(r"""<?php
require __DIR__.'/vendor/autoload.php';
(new \Symfony\Component\Dotenv\Dotenv())->bootEnv(__DIR__.'/.env');
$kernel=new \App\Kernel('prod',false);
$request=\Symfony\Component\HttpFoundation\Request::create('http://127.0.0.1/tensekai-probe','GET',[],[],[],['HTTP_X_FIXTURE_IDENTITY'=>'cli-reference']);
$response=$kernel->handle($request,\Symfony\Component\HttpKernel\HttpKernelInterface::MAIN_REQUEST,false);
echo 'FRESH_SYMFONY_CLI_REFERENCE '.json_encode([
  'status'=>$response->getStatusCode(),'payload'=>json_decode($response->getContent(),true),
  'projectDir'=>$kernel->getProjectDir(),'cacheDir'=>$kernel->getCacheDir(),'buildDir'=>$kernel->getBuildDir(),
  'routeCache'=>array_map(static fn($p)=>[basename($p),hash_file('sha256',$p),str_contains(file_get_contents($p),'tensekai-probe')],glob($kernel->getCacheDir().'/*url_matching_routes.php')?:[])
]).PHP_EOL;
if($response->getStatusCode()!==200 || json_decode($response->getContent(),true)['identity']!=='cli-reference') exit(1);
$kernel->terminate($request,$response);
""")
    run(php,"-n",str(check),cwd=app)
    check.unlink()
shutil.copy2(front,out/"candidate-index.php")
ini=out/"php.ini";ini.write_text("max_execution_time=0\nmax_input_time=-1\nvariables_order=GPCS\ndisplay_errors=0\nlog_errors=1\nopcache.enable=1\nopcache.enable_cli=1\nopcache.validate_timestamps=0\nopcache.file_update_protection=0\nopcache.force_restart_timeout=0\nopcache.memory_consumption=128\nopcache.protect_memory=0\nopcache.jit=tracing\nopcache.jit_buffer_size=128M\nrealpath_cache_size=4M\nrealpath_cache_ttl=120\nsession.auto_start=0\nmemory_limit=128M\n")
def exercise(mode, maintenance=False):
    (app/"Madosho").write_text("isekai="+("true" if mode=="isekai" else "false")+"\n")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0));port=sock.getsockname()[1]
    cfg=out/(mode+("-maintenance" if maintenance else "")+".toml")
    cfg.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=1\nmax_inflight=32\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\npersistent=false\n')
    logfile=out/(cfg.stem+".log")
    with logfile.open("wb") as log:
        proc=sp.Popen([str(runtime/"tensekai-runtime"),"--config",str(cfg)],cwd=app,env=env,stdout=log,stderr=sp.STDOUT)
        def call(i):
            identity=f"fixture-{i}" if i%2 else None
            headers={"X-Fixture-Identity":identity} if identity else {}
            if identity and variant!="header-only":headers["Cookie"]="fixture="+identity
            print("FRESH_REQUEST",mode,variant,i,"maintenance",maintenance,flush=True)
            conn=http.client.HTTPConnection("127.0.0.1",port,timeout=15)
            try:
                conn.request("GET","/tensekai-probe",headers=headers)
                res=conn.getresponse();payload=res.read()
                if maintenance:
                    assert res.status==503,(mode,res.status,payload[:300])
                else:
                    assert res.status==200,(mode,res.status,payload[:500])
                    assert res.getheader("Content-Type","").startswith("application/json"),(mode,res.getheaders(),payload[:500])
                    assert json.loads(payload)["identity"]==identity,(mode,payload)
                    if framework=="symfony":assert json.loads(payload)["cookie"]==identity,(mode,payload)
                    assert (res.getheader("x-tensei-world") is not None)==(mode=="isekai"),(mode,res.getheaders())
            finally:conn.close()
        try:
            deadline=time.monotonic()+180
            while True:
                assert proc.poll() is None and time.monotonic()<deadline,logfile.read_text()
                try:call(0);break
                except OSError:time.sleep(.15)
            for i in range(1,65):call(i)
        finally:
            if proc.poll() is None:proc.terminate()
            try:proc.wait(timeout=60)
            except sp.TimeoutExpired:proc.kill();proc.wait();print("FRESH_DRAIN_TIMEOUT",mode,variant,flush=True)
            print(logfile.read_text()[-16000:],flush=True)
        evidence=logfile.read_text()
        assert proc.returncode==0
        assert ("TENSEKAI_CORE_DEFAULT_ACTIVE source=registered-snapshot" in evidence)==(mode=="isekai"),(mode,evidence[-3000:])
        assert "ISEKAI_MEMORY_FAIL" not in evidence
for mode in ("classic","isekai"):
    exercise(mode)
if framework=="laravel":
    run(php,"-n","artisan","down",cwd=app)
    try:
        for mode in ("classic","isekai"):exercise(mode,maintenance=True)
    finally:
        run(php,"-n","artisan","up",cwd=app)
print("FRESH_PROJECT_ADMISSION_OK",framework,series,variant,adapter["version"],flush=True)
