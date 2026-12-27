#!/usr/bin/env python3
"""Train PHP's GCC PGO with stock WordPress frontend HTTP and actual MySQL."""
from pathlib import Path
import http.client,os,signal,subprocess as sp,sys,tempfile,time

ROOT=Path(__file__).resolve().parents[1]
php,profile=map(lambda p:Path(p).resolve(strict=True),sys.argv[1:])
assert os.environ.get("GITHUB_ACTIONS")=="true" and os.getuid()!=0
env=dict(os.environ,PHP_INI_SCAN_DIR="")
policy=["-d","opcache.enable=1","-d","opcache.enable_cli=1","-d","opcache.validate_timestamps=0",
        "-d","opcache.jit=tracing","-d","opcache.jit_buffer_size=128M","-d","realpath_cache_size=4M"]
def get(path):
    c=http.client.HTTPConnection("127.0.0.1",18080,timeout=20)
    try:
        c.request("GET",path,headers={"Connection":"close"})
        r=c.getresponse();body=r.read()
        assert r.status==200 and b"TensekaiFixture" in body,(path,r.status,body[:200])
    finally:c.close()

with tempfile.TemporaryDirectory(prefix="tensekai-pgo-training-") as tmp:
    root=Path(tmp);app=root/"public";out=root/"fixture"
    try:
        # Train on a separate fresh fixture; the measured run recreates it.
        sp.run([sys.executable,str(ROOT/"engine/isekai-memory/wordpress-fixture.py"),str(app),str(ROOT/".build/php/bin/php"),str(out)],check=True,timeout=250)
        log=root/"server.log"
        with log.open("w") as f:
            server=sp.Popen([str(php),"-n",*policy,"-S","127.0.0.1:18080","-t",str(app)],env=env,stdout=f,stderr=sp.STDOUT)
            try:
                for _ in range(100):
                    assert server.poll() is None
                    try:get("/");break
                    except OSError:time.sleep(.1)
                else:raise RuntimeError("training HTTP server not ready")
                for i in range(240):get("/" if i%2==0 else "/?s=TensekaiFixture")
            finally:
                if server.poll() is None:server.send_signal(signal.SIGINT)
                try:server.wait(timeout=20)
                except sp.TimeoutExpired:server.kill();server.wait()
        # Some SAPIs terminate on SIGINT before GCC flushes counters.
        # Independently exit real frontend CLI requests normally to ensure
        # the interpreter/allocator profile is available even then.
        if not any("zend_execute" in p.name for p in profile.rglob("*.gcda")):
            print("PGO HTTP process did not flush; collect stock frontend CLI profiles",flush=True)
            wrapper=root/"request.php"
            wrapper.write_text("""<?php
$uri=$argv[2];$q=parse_url($uri,PHP_URL_QUERY)??'';
$_SERVER['HTTP_HOST']='127.0.0.1:18080';$_SERVER['SERVER_NAME']='127.0.0.1';$_SERVER['SERVER_PORT']='18080';
$_SERVER['REQUEST_METHOD']='GET';$_SERVER['REQUEST_URI']=$uri;$_SERVER['QUERY_STRING']=$q;
$_SERVER['SCRIPT_NAME']='/index.php';$_SERVER['PHP_SELF']='/index.php';$_SERVER['DOCUMENT_ROOT']=$argv[1];
$_SERVER['SCRIPT_FILENAME']=$argv[1].'/index.php';$_SERVER['SERVER_PROTOCOL']='HTTP/1.1';$_SERVER['REMOTE_ADDR']='127.0.0.1';
parse_str($q,$_GET);$_REQUEST=$_GET;require $argv[1].'/index.php';
""")
            for i in range(32):
                run=sp.run([str(php),"-n",*policy,str(wrapper),str(app),"/" if i%2==0 else "/?s=TensekaiFixture"],env=env,capture_output=True,timeout=20,check=True)
                assert b"TensekaiFixture" in run.stdout,run.stdout[:200]
        assert any("zend_execute" in p.name for p in profile.rglob("*.gcda"))
        print("TENSEKAI_WP_PGO_TRAIN_OK",flush=True)
    finally:sp.run(["docker","rm","-f","tensekai-wp-ci-db"],check=False,capture_output=True,timeout=20)
