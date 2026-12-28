#!/usr/bin/env python3
"""Exercise actual published PHP Maseki on the signed v0.3.0 runtime."""
import http.client,json,os,pathlib,shutil,socket,subprocess as sp,sys,time
assert os.environ.get("GITHUB_ACTIONS")=="true"
runtime,app,out=map(lambda x:pathlib.Path(x).resolve(),sys.argv[1:])
app.mkdir(parents=True,exist_ok=True);out.mkdir(parents=True,exist_ok=True)
(app/"composer.json").write_text(json.dumps({"name":"tensekai/fresh-php-fixture","require":{"tensekai/adapter-php":"0.3.0"}},indent=2))
env={k:v for k,v in os.environ.items() if not k.startswith(("TENSEI_","TENSEKAI_","OCTANE_","CAIRO_"))}
env.update(PHP_INI_SCAN_DIR="",USE_ZEND_ALLOC="1")
composer=shutil.which("composer");assert composer
sp.run([str(runtime/"php-cli"),"-n",composer,"--working-dir="+str(app),"install","--no-dev","--no-interaction","--no-plugins","--no-scripts","--prefer-dist"],check=True,env=env,timeout=180)
lock=json.loads((app/"composer.lock").read_text());p=next(x for x in lock["packages"] if x["name"]=="tensekai/adapter-php")
assert p["version"].lstrip("v")=="0.3.0"
shutil.copy2(app/"composer.lock",out/"composer.lock")
pub=app/"public";pub.mkdir()
(pub/"index.php").write_text(r"""<?php
declare(strict_types=1);
use Tensekai\Adapters\Php\Php;
use Tensekai\Adapters\Php\Request;
use Tensekai\Adapters\Php\Response;
require_once dirname(__DIR__).'/vendor/autoload.php';
$bootstrap = static fn () => (object)['count' => 0];
$handler = static function ($app, Request $request): Response {
    if (in_array($request->path(), ['/events','/undeclared'], true)) {
        return Response::streamed(static function () { echo "data: ready\n\n"; flush(); }, [['Content-Type','text/event-stream']]);
    }
    return Response::json(['count'=>++$app->count,'identity'=>$request->header('X-Fixture-Identity'),'cookie'=>$request->cookies['fixture']??null]);
};
if (Php::serve($bootstrap, $handler)) return;
""")
shutil.copy2(pub/"index.php",out/"index.php")
ini=out/"php.ini";ini.write_text("max_execution_time=0\nmax_input_time=-1\nvariables_order=GPCS\ndisplay_errors=0\nlog_errors=1\nopcache.enable=1\nopcache.enable_cli=1\nopcache.validate_timestamps=0\nopcache.file_update_protection=0\nopcache.force_restart_timeout=0\nopcache.memory_consumption=128\nopcache.protect_memory=0\nopcache.jit=tracing\nopcache.jit_buffer_size=128M\nrealpath_cache_size=4M\nrealpath_cache_ttl=120\nsession.auto_start=0\nmemory_limit=128M\n")
for mode in ("classic","isekai"):
    (app/"Madosho").write_text("isekai="+("true" if mode=="isekai" else "false")+'\nstreaming_routes=["/events"]\n')
    with socket.socket() as sock:sock.bind(("127.0.0.1",0));port=sock.getsockname()[1]
    cfg=out/(mode+".toml");cfg.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=1\nmax_inflight=32\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\npersistent=false\n')
    log=out/(mode+".log")
    with log.open("wb") as f:
        proc=sp.Popen([str(runtime/"tensekai-runtime"),"--config",str(cfg)],cwd=app,env=env,stdout=f,stderr=sp.STDOUT)
        def request(path,identity=None):
            conn=http.client.HTTPConnection("127.0.0.1",port,timeout=15)
            h={"X-Fixture-Identity":identity,"Cookie":"fixture="+identity} if identity else {}
            try:
                conn.request("GET",path,headers=h);r=conn.getresponse()
                return r.status,r.getheaders(),r.read()
            finally:conn.close()
        def check(i):
            identity=f"user-{i}" if i%2 else None
            status,headers,data=request("/",identity)
            assert status==200,(mode,status,data)
            assert json.loads(data)=={"count":1,"identity":identity,"cookie":identity},(mode,data)
            assert ("x-tensei-world" in {k.lower():v for k,v in headers})==(mode=="isekai"),headers
        try:
            until=time.monotonic()+120
            while True:
                assert proc.poll() is None and time.monotonic()<until
                try:check(0);break
                except OSError:time.sleep(.15)
            for i in range(1,65):check(i)
            status,headers,data=request("/events")
            assert status==200 and data==b"data: ready\n\n",(mode,status,data)
            status,headers,data=request("/undeclared")
            assert status==(501 if mode=="isekai" else 200),(mode,status,data)
            check(66)
        finally:
            if proc.poll() is None:proc.terminate()
            try:proc.wait(timeout=45)
            except sp.TimeoutExpired:proc.kill();proc.wait();raise
        evidence=log.read_text()
        assert proc.returncode==0 and "ISEKAI_MEMORY_FAIL" not in evidence and "zend_mm_heap corrupted" not in evidence,evidence[-3000:]
        assert ("TENSEKAI_CORE_DEFAULT_ACTIVE source=registered-snapshot" in evidence)==(mode=="isekai")
        print("FRESH_PHP_MASEKI_OK",mode,"66 identity/counter requests, declared stream, undeclared stream policy",flush=True)
