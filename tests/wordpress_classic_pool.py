"""One-run paired Classic pool qualification and short profiling screen.
Uses the existing disposable stock WordPress fixture; no production DB or cache.
"""
import contextlib
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import statistics
import subprocess as sp
import sys
import time
import uuid

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/"benchmarks"))
from wordpress_metrics import docker_cgroup, run_http_sample

POLICY="""opcache.enable=1
opcache.enable_cli=1
opcache.validate_timestamps=0
opcache.file_update_protection=0
opcache.memory_consumption=128
opcache.jit=tracing
opcache.jit_buffer_size=128M
memory_limit=128M
max_execution_time=0
max_input_time=-1
display_errors=0
log_errors=1
variables_order=GPCS
realpath_cache_size=0
session.auto_start=0
date.timezone=UTC
mysqli.allow_persistent=0
"""
# Both arms use the same immutable application fixture and policy. Never
# substitute query-only callbacks for WordPress rendering.
POOL={
    "TENSEKAI_NATIVE_MYSQL":"1",
    "TENSEKAI_NATIVE_MYSQLI_SCOPED":"1",
    "TENSEKAI_NATIVE_PHYSICAL":"1",
    "TENSEKAI_NATIVE_BATCH_RESET":"1",
    "TENSEKAI_NATIVE_MYSQL_SYNC_RESET":"1",
    "TENSEKAI_NATIVE_MYSQL_POLL_READ":"1",
    "TENSEKAI_NATIVE_MYSQL_KEEPALIVE_SECONDS":"0",
    "TENSEKAI_PROXY_UPSTREAM":"127.0.0.1:13306",
    "TENSEKAI_PROXY_USER":"wordpress",
    "TENSEKAI_PROXY_DB":"wordpress",
    "TENSEKAI_PROXY_PASSWORD":"tensekai-ci-fixture-only",
    "TENSEKAI_PROXY_UPSTREAM_PASSWORD":"tensekai-ci-fixture-only",
    "TENSEKAI_PROXY_MAX":"8",
    "TENSEKAI_PROXY_PROFILE":"1",
}
PLUGIN=r"""<?php
add_action('wp_loaded',static function(){
    if(isset($GLOBALS['tk_wp_profile_start'])) $GLOBALS['tk_wp_boot_done']=hrtime(true);
});
add_action('template_redirect',static function(){
    if(isset($GLOBALS['tk_wp_profile_start'])) $GLOBALS['tk_wp_render_start']=hrtime(true);
    if(isset($_GET['tk_pool_probe'])){
        $accel=function_exists('opcache_get_status') ? opcache_get_status(false) : false;
        $jit=is_array($accel) ? ($accel['jit']??[]) : [];
        global $wpdb;
        $mode=$_GET['tk_pool_probe'];
        if($mode==='dirty'){
            if($wpdb->query('START TRANSACTION')===false ||
               $wpdb->query("INSERT INTO tensekai_wp_probe(token) VALUES ('classic-pool-canary')")!==1 ||
               $wpdb->query("SET @tk_classic_pool_marker='dirty'")===false) {
                status_header(500); exit('dirty probe failed');
            }
            wp_send_json(['dirty'=>true,'connection'=>(int)$wpdb->get_var('SELECT CONNECTION_ID()')]);
        }
        if($mode==='pdo_persistent'){
            $accepted=false;
            try {
                $p=new PDO('mysql:host=127.0.0.1;port=13306','wordpress','tensekai-ci-fixture-only',[PDO::ATTR_PERSISTENT=>true]);
                $accepted=true; unset($p);
            } catch(PDOException $e) {}
            wp_send_json(['accepted'=>$accepted]);
        }
        if($mode==='auth'){
            mysqli_report(MYSQLI_REPORT_OFF);
            $bad=mysqli_init();
            $foreign=mysqli_init();
            $wrong=@mysqli_real_connect($bad,'127.0.0.1','wordpress','incorrect-ci-password',null,13306);
            $other=@mysqli_real_connect($foreign,'127.0.0.1','wordpress','tensekai-ci-fixture-only','foreign_schema',13306);
            if($wrong)$bad->close();
            if($other)$foreign->close();
            wp_send_json(['wrong_password'=>(bool)$wrong,'foreign_schema'=>(bool)$other]);
        }
        $links=mysqli_get_links_stats();
        wp_send_json(['connection'=>(int)$wpdb->get_var('SELECT CONNECTION_ID()'),
            'active_plinks'=>(int)$links['active_plinks'],'cached_plinks'=>(int)$links['cached_plinks'],
            'marker'=>$wpdb->get_var('SELECT @tk_classic_pool_marker'),
            'rows'=>(int)$wpdb->get_var("SELECT COUNT(*) FROM tensekai_wp_probe WHERE token='classic-pool-canary'"),
            'schema'=>$wpdb->get_var('SELECT DATABASE()'),
            'opcache'=>(bool)($accel['opcache_enabled']??false),
            'jit'=>(bool)($jit['on']??false),'kind'=>(int)($jit['kind']??-1)]);
    }
},-100);
add_action('shutdown',static function(){
    if(!isset($GLOBALS['tk_wp_profile_start'],$GLOBALS['tk_wp_boot_done'],$GLOBALS['tk_wp_render_start'])) return;
    global $wpdb;
    $now=hrtime(true);
    $queries=$wpdb->queries??[];
    $db=0.0;
    foreach($queries as $row) $db+=(float)$row[1];
    error_log('TENSEKAI_WP_PHASE '.json_encode([
        'bootstrap_ms'=>($GLOBALS['tk_wp_boot_done']-$GLOBALS['tk_wp_profile_start'])/1e6,
        'render_to_shutdown_ms'=>($now-$GLOBALS['tk_wp_render_start'])/1e6,
        'total_to_shutdown_ms'=>($now-$GLOBALS['tk_wp_profile_start'])/1e6,
        'query_ms'=>$db*1000,'queries'=>count($queries),
    ]));
},PHP_INT_MAX);
"""

def checked(*args,timeout=30):
    return sp.check_output(args,text=True,timeout=timeout).strip()

def get(path,cookie=None):
    with contextlib.closing(http.client.HTTPConnection("127.0.0.1",18080,timeout=15)) as conn:
        conn.request("GET",path,headers={"Cookie":cookie} if cookie else {})
        r=conn.getresponse()
        return r.status,r.read()

def probe(mode):
    status,body=get("/?tk_pool_probe="+mode)
    assert status==200,(mode,status,body[:200])
    return json.loads(body)

def validate(identities,pool):
    dirty_ids,clean_ids=set(),set()
    for _ in range(16):
        d=probe("dirty")
        dirty_ids.add(d.pop("connection"))
        assert d=={"dirty":True}
        clean=probe("clean")
        clean_ids.add(clean.pop("connection"))
        assert clean=={"marker":None,"rows":0,"schema":"wordpress","active_plinks":0,"cached_plinks":0,
                       "opcache":True,"jit":True,"kind":5},clean
    if pool:
        assert dirty_ids & clean_ids,"no physically reused connection observed by canary"
        assert probe("pdo_persistent")=={"accepted":False},"persistent PDO must not enter scoped mysqli pool"
    assert probe("auth")=={"wrong_password":False,"foreign_schema":False}
    for who in (0,1,None,1,0,None):
        profile=identities[who] if who is not None else {"id":0,"cookie":None}
        status,body=get("/?tensekai_ci_identity=1",profile["cookie"])
        assert status==200 and json.loads(body)=={"user":profile["id"],"can_edit":who==0,"request_count":1}

def fingerprint(path):
    status,body=get(path)
    assert status==200 and b"TensekaiFixture" in body
    return hashlib.sha256(body).hexdigest()

def parse_profile(log,pool):
    rows=[{k:int(v) for k,v in re.findall(r"(\w+)=(\d+)",line)}
          for line in log.splitlines() if line.startswith("TENSEKAI_SAPI_PROFILE ")]
    assert len(rows)==4 and len({r["worker"] for r in rows})==4, "missing worker profiles"
    n=sum(r["samples"] for r in rows)
    assert n>0 and not sum(r["failed"] for r in rows)
    out={"requests":sum(r["requests"] for r in rows),"samples":n}
    for k in ("queue","marshal","startup","execute","shutdown","bridge_total","response"):
        out[k+"_mean_us"]=sum(r[k+"_ns"] for r in rows)/n/1000
    phases=[json.loads(x) for x in re.findall(r"TENSEKAI_WP_PHASE (\{[^\n]+\})",log)]
    assert len(phases)>=4 and all(x["queries"]>0 for x in phases), "missing query/phase profile"
    out["wp_diagnostic_mean"]={k:statistics.mean(x[k] for x in phases) for k in phases[0]}
    matches=re.findall(r"MYSQL_NATIVE_STATS created=(\d+) reused=(\d+) reset=(\d+) discarded=(\d+) drained=(true|false)",log)
    if pool:
        assert len(matches)==1,matches
        a=matches[0]
        created,reused,reset,discarded=map(int,a[:4])
        assert 0<created<=8 and reused>0 and reset>=reused and discarded==0 and a[4]=="true",a
        assert re.search(r"MYSQL_NATIVE_DIRECT_AUTH authenticated=[1-9]\d*",log)
        assert re.search(r"MYSQL_NATIVE_PHYSICAL leases=[1-9]\d*",log)
        out["pool"]={"created":created,"reused":reused,"reset":reset,"discarded":discarded,"drained":True}
    else:
        assert not matches,"pool unexpectedly active in direct arm"
    return out

def run_pool_screen(root,public,identities,out):
    assert os.environ.get("GITHUB_ACTIONS")=="true" and os.getuid()!=0
    dest=out/"pool-screen"
    dest.mkdir()
    (public/"wp-content/mu-plugins/tensekai-ci-pool.php").write_text(PLUGIN)
    config_php=public/"wp-config.php"
    original=config_php.read_text()
    # SAVEQUERIES adds overhead; enable only in separate diagnostic requests.
    before="require_once ABSPATH.'wp-settings.php';"
    assert original.count(before)==1
    config_php.write_text(original.replace(before,"if(isset($_GET['tk_wp_profile'])) { $GLOBALS['tk_wp_profile_start']=hrtime(true); define('SAVEQUERIES',true); }\n"+before))
    # The normal gateway rejects PHP INI files inside the application root.
    ini=(dest/"pool-screen.ini").resolve()
    assert not ini.is_relative_to(root.resolve())
    ini.write_text(POLICY)
    ini.chmod(0o600)
    config=root/"pool-screen.toml"
    config.write_text('[server]\nlisten="127.0.0.1:18080"\nphp_threads=4\n'
                       f'[application]\nroot={json.dumps(str(root))}\npublic="public"\n'
                       f'[php]\nini={json.dumps(str(ini))}\npersistent=false\npersistent_auto=false\nentrypoints=["/index.php","/wp-login.php"]\n')
    cpus=sorted(os.sched_getaffinity(0))[:4]
    assert len(cpus)==4
    cpuarg=",".join(map(str,cpus))
    db="tensekai-wp-ci-db"
    checked("docker","update","--cpuset-cpus",cpuarg,"--memory","2147483648","--memory-swap","2147483648",db)
    dbgroup=docker_cgroup(db)
    baseline={}
    report={"scope":"short paired stock WordPress Classic screen; four PHP threads, pool capacity 8, JIT tracing, 5 s per sample; sampled SAPI profile and separate SAVEQUERIES probes",
            "cpus":cpus,"samples":[],"profiles":[]}
    def save():
        (dest/"comparison.json").write_text(json.dumps(report,indent=2))
    for idx,pool in enumerate((False,True,True,False)):
        arm=dest/f"{idx}-{'pool' if pool else 'direct'}";arm.mkdir()
        unit="tensekai-wp-pool-"+uuid.uuid4().hex[:12]+".service"
        env={"GITHUB_ACTIONS":"true","PHP_INI_SCAN_DIR":"","TENSEKAI_SAPI_PROFILE":"1"}
        if pool:env.update(POOL)
        args=["sudo","systemd-run","--quiet","--wait","--collect","--pipe","--unit",unit,
              "--uid",str(os.getuid()),"--gid",str(os.getgid()),"--working-directory",str(ROOT),
              "-p",f"AllowedCPUs={cpuarg}","-p","MemoryMax=2147483648","-p","MemorySwapMax=0","-p","KillMode=control-group"]
        args += [f"--setenv={k}={v}" for k,v in env.items()]
        args += [str(ROOT/"target/release/tensekai-runtime"),"--config",str(config)]
        logfile=arm/"server.log"
        with logfile.open("w") as log:
            server=sp.Popen(args,stdout=log,stderr=sp.STDOUT)
            try:
                for _ in range(150):
                    if server.poll() is not None:raise RuntimeError(logfile.read_text())
                    try:
                        fingerprint("/");break
                    except OSError:time.sleep(.1)
                else:raise RuntimeError("Classic pool screen did not start")
                validate(identities,pool)
                scope=checked("systemctl","show","-p","ControlGroup","--value",unit)
                assert scope.startswith("/system.slice/") and scope.count("/")==2,scope
                runtime=Path("/sys/fs/cgroup")/scope.lstrip("/")
                for label,path in (("home","/"),("search","/?s=TensekaiFixture")):
                    digest=fingerprint(path)
                    assert baseline.setdefault(label,digest)==digest,"WordPress response parity failed"
                    for j in range(4):
                        target=path+("&" if "?" in path else "?")+"tk_wp_profile=1"
                        assert fingerprint(target)
                    for clients in (1,64):
                        name=f"{label}-c{clients}"
                        row=run_http_sample(url="http://127.0.0.1:18080"+path,host="127.0.0.1:18080",
                            marker="TensekaiFixture",status=200,clients=clients,seconds=5,
                            load_cpus=cpuarg,runtime_groups=(runtime,),db_group=dbgroup,raw_log=arm/(name+".txt"),
                            expected_route="classic")
                        assert fingerprint(path)==digest
                        report["samples"].append({"arm":idx,"pool":pool,"load":label,"concurrency":clients,**row})
                        save()
                validate(identities,pool)
            finally:
                if server.poll() is None:
                    sp.run(["sudo","systemctl","kill","--signal=SIGTERM",unit],check=False,timeout=10)
                    try:server.wait(timeout=30)
                    except sp.TimeoutExpired:
                        sp.run(["sudo","systemctl","stop",unit],check=False,timeout=15)
                        server.kill();server.wait();raise
                if server.returncode:print(logfile.read_text(errors="replace")[-10000:],flush=True)
        assert server.returncode==0,logfile.read_text()
        profile=parse_profile(logfile.read_text(),pool)
        report["profiles"].append({"arm":idx,"pool_enabled":pool,**profile});save()
    for load in ("home","search"):
        for c in (1,64):
            direct=[r["rps"] for r in report["samples"] if r["load"]==load and r["concurrency"]==c and not r["pool"]]
            pool=[r["rps"] for r in report["samples"] if r["load"]==load and r["concurrency"]==c and r["pool"]]
            assert len(direct)==len(pool)==2
            print(f"TENSEKAI_WP_CLASSIC_POOL {load} C{c} direct={statistics.median(direct):.2f} pooled={statistics.median(pool):.2f}",flush=True)
    print("TENSEKAI_WP_CLASSIC_POOL_SCREEN_OK",flush=True)
