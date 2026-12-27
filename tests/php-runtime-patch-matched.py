#!/usr/bin/env python3
"""Matched patch gate: exact same registered Maseki, HTTP payload and SQL.
Do not publish if any case is unqualified or a measured regression exceeds the gate.
"""
import http.client,json,os,pathlib,re,signal,socket,statistics,subprocess as sp,sys,tempfile,time,shutil
from php_patch_legacy_ini import locked_ini
baseline,candidate,template,load,out=map(lambda x:pathlib.Path(x).resolve(),sys.argv[1:6])
out.mkdir(exist_ok=True,parents=True)
assert os.environ.get("GITHUB_ACTIONS")=="true"
def version(runtime):
    return sp.check_output([str(runtime/"php-cli"),"-n","-r","echo PHP_VERSION;"],text=True).strip()
assert version(baseline).split(".")[:2]==version(candidate).split(".")[:2]
assert tuple(map(int,version(baseline).split(".")))<tuple(map(int,version(candidate).split(".")))
front=r"""<?php
declare(strict_types=1);
require dirname(__DIR__).'/vendor/autoload.php';
if(\Tensekai\Adapters\Php\Php::serve(static fn()=>['ready'=>true],static function($state,$request){
    if($request->path()==='/probe')return \Tensekai\Adapters\Php\Response::json(['ok'=>$state['ready']]);
    if($request->path()==='/lookup'){
        $pdo=new PDO('pgsql:host=127.0.0.1;port=15432;dbname=tensekai_ci;sslmode=disable','tensekai_ci','tensekai-runtime-ci-test-only',
            [PDO::ATTR_ERRMODE=>PDO::ERRMODE_EXCEPTION,PDO::ATTR_EMULATE_PREPARES=>false,PDO::ATTR_TIMEOUT=>5]);
        $pdo->query('SELECT pg_sleep(0.001)')->fetchColumn();
        $q=$pdo->prepare('SELECT n FROM patch_gate_items WHERE id=?');$q->execute([42]);
        return \Tensekai\Adapters\Php\Response::json(['n'=>(int)$q->fetchColumn()]);
    }
    return \Tensekai\Adapters\Php\Response::text('not found',404);
}))return;
"""
env={k:v for k,v in os.environ.items() if not k.startswith(("TENSEI_","TENSEKAI_"))}
env.update(PHP_INI_SCAN_DIR="",USE_ZEND_ALLOC="1")
# All runtime-specific pool controls are canonical, configured identically.
pool=dict(TENSEKAI_DB_POOL_MAX_TOTAL="64",TENSEKAI_PG_POOL_COUNT="1",TENSEKAI_PG_POOL_1_NAME="patchgate",
 TENSEKAI_PG_POOL_1_MAX="64",TENSEKAI_PG_POOL_1_KEEPALIVE_SECONDS="0",
 TENSEKAI_PG_POOL_1_DSN="host=127.0.0.1 port=15432 dbname=tensekai_ci sslmode=disable connect_timeout=5 user=tensekai_ci password=tensekai-runtime-ci-test-only")
skip_classic_probe=os.getenv("TENSEKAI_PATCH_GATE_CANARY_SKIP_CLASSIC_PROBE")=="1"
if skip_classic_probe: assert os.environ.get("GITHUB_REF")!="refs/heads/main","Publication gate may not omit any case"
cases=[]
for mode in ("classic","isekai"):
    for path,expected,sql in (("/probe",'{"ok":true}',False),("/lookup",'{"n":24}',True)):
        if skip_classic_probe and mode=="classic" and path=="/probe": continue
        row={"mode":mode,"route":path,"baseline":[],"candidate":[]}
        for repetition in range(4):
            for name,runtime in ([("baseline",baseline),("candidate",candidate)] if repetition%2==0 else [("candidate",candidate),("baseline",baseline)]):
                with tempfile.TemporaryDirectory(prefix="php-patch-pair-",dir=os.environ["RUNNER_TEMP"]) as temp:
                    work=pathlib.Path(temp);app=work/"app";shutil.copytree(template,app)
                    (app/"public").mkdir(exist_ok=True)
                    (app/"public/index.php").write_text(front)
                    (app/"Madosho").write_text("isekai="+("true" if mode=="isekai" else "false")+"\n")
                    ini=work/"php.ini"
                    ini.write_text(locked_ini(runtime,version(runtime),"display_errors=0\nlog_errors=1\nvariables_order=GPCS\nrequest_order=GP\nopcache.enable=1\nopcache.enable_cli=1\nopcache.jit=tracing\nopcache.jit_buffer_size=128M\n"))
                    with socket.socket() as sock:sock.bind(("127.0.0.1",0));port=sock.getsockname()[1]
                    cfg=work/"server.toml"
                    cfg.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=4\nmax_inflight=128\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\npersistent=false\n')
                    logpath=out/f"{mode}-{path[1:]}-{name}-{repetition}.log"
                    with logpath.open("w") as log:
                        proc=sp.Popen([str(runtime/"tensekai-runtime"),"--config",str(cfg)],cwd=app,env={**env,**(pool if sql else {})},stdout=log,stderr=sp.STDOUT)
                        try:
                            until=time.monotonic()+180
                            while True:
                                assert proc.poll() is None and time.monotonic()<until,(name,mode,logpath)
                                try:
                                    con=http.client.HTTPConnection("127.0.0.1",port,timeout=5)
                                    con.request("GET",path);res=con.getresponse();data=res.read()
                                    assert res.status==200 and data.decode()==expected,(name,mode,res.status,data)
                                    assert (res.getheader("x-tensei-world") is not None)==(mode=="isekai")
                                    con.close();break
                                except OSError: time.sleep(.15)
                            url=f"http://127.0.0.1:{port}{path}"
                            # warmup and fully drained measured run; no cache or request replay.
                            warm=sp.check_output([str(load),url,"GET",expected,"64","2"],text=True,timeout=30)
                            assert re.search(r"bad=0\b",warm),warm
                            result=sp.check_output([str(load),url,"GET",expected,"64","6"],text=True,timeout=40)
                            values={k:int(v) for k,v in re.findall(r"(\w+)=(\d+)",result)}
                            assert values["bad"]==0 and values["requests"]==values["checked"] and values["requests"]>0,result
                            values["rps"]=values["requests"]*1e6/values["duration_us"]
                            row[name].append(values)
                        finally:
                            if proc.poll() is None:proc.terminate()
                            try:proc.wait(timeout=40)
                            except sp.TimeoutExpired:proc.kill();proc.wait();raise
                    if proc.returncode!=0:print(logpath.read_text()[-8000:],flush=True)
                    assert proc.returncode==0 and "zend_mm_heap corrupted" not in logpath.read_text(),logpath
        ratios=[new["rps"]/old["rps"] for old,new in zip(row["baseline"],row["candidate"])]
        tails=[new["p99_us"]/max(1,old["p99_us"]) for old,new in zip(row["baseline"],row["candidate"])]
        row.update(rps_ratio=statistics.median(ratios),p99_ratio=statistics.median(tails))
        row["passed"]=row["rps_ratio"]>=.99 and row["p99_ratio"]<=1.10
        print(json.dumps(row),flush=True);cases.append(row)
(out/"patch-matched.json").write_text(json.dumps({"baseline":version(baseline),"candidate":version(candidate),"cases":cases},indent=2))
assert all(x["passed"] for x in cases),"PHP patch performance gate failed"
