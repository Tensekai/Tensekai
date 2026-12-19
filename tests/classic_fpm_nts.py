"""Integration smoke test against an actual unprivileged local PHP-FPM NTS pool."""
import contextlib
import http.client
import json
import os
import pathlib
import socket
import subprocess
import sys
import tempfile
import time

binary, fpm = map(lambda p: pathlib.Path(p).resolve(), sys.argv[1:])
if os.geteuid() == 0:
    raise SystemExit("Test requires non-root user")
info = subprocess.check_output([str(fpm), "-n", "-i"], text=True)
assert "Thread Safety => disabled" in info

def await_ready(fn, proc):
    for _ in range(120):
        if proc.poll() is not None:
            raise RuntimeError(f"service exited: {proc.returncode}")
        try:
            fn()
            return
        except (OSError, http.client.HTTPException):
            time.sleep(.05)
    raise RuntimeError("service did not become ready")

def call(port, path, method="GET", data=None, headers=None):
    with contextlib.closing(http.client.HTTPConnection("127.0.0.1", port, timeout=8)) as c:
        c.request(method, path, body=data, headers=headers or {})
        r=c.getresponse()
        return r.status, r.getheaders(), r.read()

with tempfile.TemporaryDirectory(prefix="tf-") as scratch:
    base=pathlib.Path(scratch).resolve()
    root=base/"app"
    public=root/"public"
    (public/"api").mkdir(parents=True)
    (public/"asset.txt").write_text("static")
    (public/"unlisted.php").write_text('<?php echo "not allowed";')
    (public/"index.php").write_text(r'''<?php
header("Content-Type: application/json");
header("Set-Cookie: a=1", false);
header("Set-Cookie: b=2", false);
http_response_code(201);
echo json_encode(array(
    "nts" => !PHP_ZTS, "sapi" => PHP_SAPI, "method" => $_SERVER["REQUEST_METHOD"],
    "uri"=>$_SERVER["REQUEST_URI"], "query"=>$_GET, "type"=>$_SERVER["CONTENT_TYPE"] ?? "",
    "auth"=>$_SERVER["HTTP_AUTHORIZATION"] ?? "", "extraneous"=>isset($_SERVER["HTTP_X_TEST_UNKNOWN"]),
    "cookie"=>$_COOKIE, "body"=>file_get_contents("php://input")
));
''')
    (public/"api"/"index.php").write_text('<?php echo "nested";')
    (root/"private.php").write_text('<?php echo "private";')
    (public/"private.php").symlink_to(root/"private.php")
    sock=base/"fpm.sock"
    pool=base/"fpm.conf"
    pool.write_text(f"""[global]
error_log = /proc/self/fd/2
pid = {base}/fpm.pid
[www]
listen = {sock}
pm = static
pm.max_children = 2
clear_env = yes
security.limit_extensions = .php
""")
    with socket.socket() as probe:
        probe.bind(("127.0.0.1",0))
        port=probe.getsockname()[1]
    cfg=base/"site.toml"
    def site(socket_path, extra=""):
        return (f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=2\nmax_inflight=8\n'
                f'[application]\nroot={json.dumps(str(root))}\npublic="public"\n'
                f'[php]\nclassic_fpm_socket={json.dumps(str(socket_path))}\n'
                'entrypoints=["/index.php","/api/index.php"]\n'+extra)
    cfg.write_text(site(sock))
    fpm_log=base/"fpm.log"
    server_log=base/"tensekai.log"
    def check_socket():
        with socket.socket(socket.AF_UNIX) as client:
            client.connect(str(sock))
    with fpm_log.open("wb") as f,server_log.open("wb") as s:
        pool_proc=subprocess.Popen([str(fpm),"-n","-F","-y",str(pool)],stdout=f,stderr=f)
        http_proc=None
        try:
            await_ready(check_socket,pool_proc)
            http_proc=subprocess.Popen([str(binary),"--config",str(cfg)],stdout=s,stderr=s,cwd=base)
            await_ready(lambda:call(port,"/asset.txt"),http_proc)
            assert call(port,"/asset.txt")[2]==b"static"
            assert call(port,"/unlisted.php")[0]==404
            assert call(port,"/private.php")[0]==404
            assert call(port,"/api/probe")[2]==b"nested"
            assert call(port,"/created","HEAD")[2]==b""
            for i in range(8):
                data=json.dumps({"index":i}).encode()
                status,headers,body=call(port,"/created?q=abc","POST",data,{
                    "Content-Type":"application/json","Cookie":"session=sample",
                    "Authorization":"Bearer synthetic","X-Test-Unknown":"not-forwarded"})
                assert status==201,(status,body)
                assert [v for k,v in headers if k.lower()=="set-cookie"]==["a=1","b=2"],headers
                assert json.loads(body)=={
                    "nts":True,"sapi":"fpm-fcgi","method":"POST","uri":"/created?q=abc","query":{"q":"abc"},
                    "type":"application/json","auth":"Bearer synthetic","extraneous":False,
                    "cookie":{"session":"sample"},"body":data.decode()
                },body
            rejected=base/"rejected.toml"
            for raw in (site(sock,"persistent=true\n"),site(public/"asset.txt")):
                rejected.write_text(raw)
                out=subprocess.run([str(binary),"--config",str(rejected)],capture_output=True,timeout=8)
                assert out.returncode!=0 and b"classic_fpm_socket" in out.stderr,out.stderr
            pool_proc.terminate()
            pool_proc.wait(timeout=5)
            assert call(port,"/created")[0]==502
        except Exception:
            for file in (fpm_log,server_log):
                print(file.name,file.read_text(errors="replace"))
            raise
        finally:
            for proc in (http_proc,pool_proc):
                if proc is not None and proc.poll() is None:
                    proc.terminate()
                    try:proc.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=5)
print("TENSEKAI_CLASSIC_FPM_NTS_OK sapi=fpm-fcgi abi=NTS")
