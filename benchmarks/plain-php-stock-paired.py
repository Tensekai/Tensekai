#!/usr/bin/env python3
"""Official Maseki paired stock PHP and Isekai on disposable loopback fixture."""
import http.client,json,os,pathlib,re,shutil,statistics,subprocess as sp,sys,tempfile,time
assert os.environ.get("GITHUB_ACTIONS")=="true"
runtime,adapter,out=map(lambda x:pathlib.Path(x).resolve(),sys.argv[1:4])
workload=sys.argv[4];assert workload in ("nosql","mysql5")
sql=workload=="mysql5";out.mkdir(exist_ok=True,parents=True)
cpus=sorted(os.sched_getaffinity(0));assert len(cpus)>=4
service=",".join(map(str,cpus[:-2])); loadcpu=str(cpus[-2]);db_cpu=str(cpus[-1])
workers=4
env={k:v for k,v in os.environ.items() if not k.startswith(("TENSEKAI_","TENSEI_"))}
env.update(PHP_INI_SCAN_DIR="",USE_ZEND_ALLOC="1")
if sql:
    sp.run(["docker","update","--cpuset-cpus="+db_cpu,"tensekai-fixture-db"],check=True)
    key=sp.check_output(["docker","exec","tensekai-fixture-db","cat","/var/lib/mysql/public_key.pem"],text=True).replace("\x00","").strip()
    assert key.startswith("-----BEGIN PUBLIC KEY-----") and key.endswith("-----END PUBLIC KEY-----")
    env.update(TENSEKAI_DB_POOL_MAX_TOTAL="64",TENSEKAI_MYSQL_POOL_COUNT="1",TENSEKAI_MYSQL_POOL_1_NAME="plainmysql",TENSEKAI_MYSQL_POOL_1_MAX="64",TENSEKAI_MYSQL_POOL_1_UPSTREAM="127.0.0.1:13306",TENSEKAI_MYSQL_POOL_1_KEEPALIVE_SECONDS="0",TENSEKAI_MYSQL_POOL_1_USER="tensekai_ci",TENSEKAI_MYSQL_POOL_1_DB="tensekai_ci",TENSEKAI_MYSQL_POOL_1_PASSWORD="tensekai-runtime-ci-test-only",TENSEKAI_MYSQL_POOL_1_RSA_PUBLIC_KEY=key)
assert sp.check_output([str(runtime/"php-cli"),"-n","-r","echo PHP_VERSION;"],text=True)=="8.5.14"
ini=pathlib.Path("benchmarks/comparators/performance.ini").resolve()
tmp=pathlib.Path(os.environ["RUNNER_TEMP"])/"plain-paired";tmp.mkdir()
template=tmp/"template";template.mkdir();(template/"public").mkdir()
(template/"composer.json").write_text(json.dumps({"name":"tensekai/plain-paired","require":{"tensekai/adapter-php":"dev-candidate"},"repositories":[{"type":"path","url":str(adapter),"options":{"symlink":False,"versions":{"tensekai/adapter-php":"dev-candidate"}}}]}))
sp.run([str(runtime/"php-cli"),"-n",shutil.which("composer"),"--working-dir="+str(template),"install","--no-dev","--no-scripts","--prefer-dist","--no-interaction"],check=True)
assert (template/"vendor/tensekai/adapter-php/src/Php.php").read_bytes()==(adapter/"src/Php.php").read_bytes()
shutil.copy2(template/"composer.lock",out/"composer.lock")
common=r"""<?php
declare(strict_types=1);
// Exact same application logic in both arms, without an adapter dependency.
function bootFixture():array {
    $routes=[];for($i=0;$i<256;$i++){$routes['route-'.$i]=['id'=>$i,'label'=>'route-'.$i];}
    return $routes;
}
function runFixture(array $app,string $path):array {
    if($path==='/probe') return [200,'ready'];
    if($path==='/ping') return [200,'plain-'.$app['route-127']['id']];
    if($path==='/sql') {
        $pdo=new PDO('mysql:host=127.0.0.1;port=13306;dbname=tensekai_ci;charset=utf8mb4','tensekai_ci','tensekai-runtime-ci-test-only',[PDO::ATTR_ERRMODE=>PDO::ERRMODE_EXCEPTION,PDO::ATTR_EMULATE_PREPARES=>false,PDO::ATTR_TIMEOUT=>5]);
        try {
            $stmt=$pdo->prepare('SELECT n FROM plain_items WHERE id=?');
            $stmt->execute([42]);$value=(int)$stmt->fetchColumn();$stmt->closeCursor();unset($stmt);
            return [200,'sql-'.$value];
        } finally {unset($pdo);}
    }
    return [404,'not found'];
}
"""
(template/"fixture.php").write_text(common)
classic=r"""<?php
declare(strict_types=1);
require_once dirname(__DIR__)."/fixture.php";
[$status,$body]=runFixture(bootFixture(),parse_url($_SERVER['REQUEST_URI']??'/',PHP_URL_PATH)?:'/');
http_response_code($status);header('Content-Type: text/plain; charset=utf-8');echo $body;
"""
isekai=r"""<?php
declare(strict_types=1);
use Tensekai\Adapters\Php\Php;
use Tensekai\Adapters\Php\Request;
use Tensekai\Adapters\Php\Response;
require_once dirname(__DIR__).'/vendor/autoload.php';
$bootstrap=static function(){require_once dirname(__DIR__)."/fixture.php";return bootFixture();};
$handler=static function($state,Request $request):Response {
    [$status,$body]=runFixture($state,$request->path());
    return Response::text($body,$status);
};
if(Php::serve($bootstrap,$handler))return;
"""
(template/"public/index.php").write_text(isekai)
inspector=r'require "adapters/runtime/tools/EntrypointInspector.php"; echo \Tensekai\Tooling\EntrypointInspector::inspectSnapshot(file_get_contents($argv[1]))??"not-admitted";'
admission=sp.check_output([str(runtime/"php-cli"),"-n","-r",inspector,"--",str(template/"public/index.php")],text=True)
assert admission=="php",("official Maseki static admission",admission)
def request(path):
    c=http.client.HTTPConnection("127.0.0.1",18080,timeout=10)
    try:
        c.request("GET",path);r=c.getresponse();return r.status,r.read(),r.getheader("x-tensei-world")
    finally:c.close()
def mem(pid):
    s=pathlib.Path(f"/proc/{pid}/smaps_rollup").read_text()
    return {k:int(re.search(r"^"+label+r":\s+(\d+)",s,re.M)[1]) for k,label in [("rss_kib","Rss"),("pss_kib","Pss")]}
def ticks(pid):
    x=pathlib.Path(f"/proc/{pid}/stat").read_text().rsplit(")",1)[1].split()
    return int(x[11])+int(x[12])
def bench(path,expected,secs):
    raw=sp.check_output(["taskset","-c",loadcpu,os.environ["DRAINED_HTTP"],"http://127.0.0.1:18080"+path,"GET",expected,"64",str(secs)],text=True,timeout=40)
    row={k:int(v) for k,v in re.findall(r"(\w+)=(\d+)",raw)}
    assert row["requests"]==row["checked"]>0 and row["bad"]==0,raw
    return row
rows=[]
for rep in range(4):
    for mode in (("classic","isekai") if rep%2==0 else ("isekai","classic")):
        folder=tmp/f"{mode}-{rep}";folder.mkdir();app=folder/"app";shutil.copytree(template,app)
        (app/"public/index.php").write_text(isekai if mode=="isekai" else classic)
        (app/"Madosho").write_text("isekai="+("true" if mode=="isekai" else "false")+"\nkage=true\n")
        cfg=folder/"server.toml"
        cfg.write_text(f'[server]\nlisten="127.0.0.1:18080"\nphp_threads={workers}\nmax_inflight=128\n[application]\nroot={json.dumps(str(app))}\npublic="public"\n[php]\nini={json.dumps(str(ini))}\nentrypoints=["/index.php"]\n')
        log=out/f"{mode}-{rep}.log"
        with log.open("w") as f:
            proc=sp.Popen(["taskset","-c",service,str(runtime/"tensekai-runtime"),"--config",str(cfg)],cwd=app,env=env,stdout=f,stderr=sp.STDOUT)
            try:
                for _ in range(150):
                    assert proc.poll() is None
                    try:
                        ready=request("/probe")
                        if ready[:2]==(200,b"ready"):break
                    except (OSError,http.client.HTTPException):pass
                    time.sleep(.2)
                else:raise RuntimeError("fixture did not become ready")
                if (ready[2] is not None)!=(mode=="isekai"):
                    print(log.read_text(errors="replace")[-9000:],flush=True)
                    raise AssertionError((mode,ready))
                path,expected=("/sql","sql-42") if sql else ("/ping","plain-127")
                assert request(path)[:2]==(200,expected.encode())
                bench(path,expected,2);before=ticks(proc.pid);r=bench(path,expected,10);after=ticks(proc.pid)
                r.update(mem(proc.pid));r.update(mode=mode,rep=rep,rps=r["requests"]*1e6/r["duration_us"],cpu_us_per_response=(after-before)*1e6/os.sysconf("SC_CLK_TCK")/r["requests"])
                rows.append(r);print("PHP_STOCK_PAIRED_SAMPLE "+json.dumps(r),flush=True)
                (out/"rows.json").write_text(json.dumps(rows,indent=2))
            finally:
                if proc.poll() is None:proc.terminate()
                try:proc.wait(timeout=45)
                except sp.TimeoutExpired:proc.kill();proc.wait()
        if proc.returncode!=0:
            print(log.read_text(errors="replace")[-6000:])
            raise RuntimeError("runtime failed")
        if sql and mode=="isekai":
            lines=[l for l in log.read_text(errors="replace").splitlines() if "MYSQL" in l and "POOL" in l]
            print("\n".join(lines[-8:]),flush=True)
        time.sleep(.2)
summary={m:{k:statistics.median(r[k] for r in rows if r["mode"]==m) for k in ("rps","pss_kib","p95_us","p99_us","cpu_us_per_response")} for m in ("classic","isekai")}
result={"workload":workload,"service_cpus":service,"load_cpu":loadcpu,"db_cpu":db_cpu,"php_threads":workers,"concurrency":64,"repetitions":4,"core":json.loads((runtime/"release-manifest.json").read_text())["release"],"summary":summary}
print("PHP_STOCK_PAIRED_REPORT "+json.dumps(result),flush=True);(out/"summary.json").write_text(json.dumps(result,indent=2))
