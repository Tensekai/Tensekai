#!/usr/bin/env python3
"""Classic embedded PHP freshness with a hot realpath cache and OPcache."""
import concurrent.futures
import http.client
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time

binary = Path(sys.argv[1]).resolve(strict=True)
logs = Path(sys.argv[2]).resolve()
logs.mkdir(parents=True, exist_ok=True)

def atomic(target, text, same_mtime):
    old = target.stat()
    pending = target.with_suffix(".next")
    pending.write_text(text)
    ns = old.st_mtime_ns if same_mtime else old.st_mtime_ns + 1_000_000_000
    os.utime(pending, ns=(old.st_atime_ns, ns))
    pending.replace(target)

def switch(target, destination):
    pending = target.with_suffix(".next")
    pending.symlink_to(destination, target_is_directory=True)
    pending.replace(target)

def test(timestamps):
    with tempfile.TemporaryDirectory(prefix="tensekai-classic-cache-") as tmp:
        top = Path(tmp).resolve()
        app, other, control = (top / x for x in ("app", "unrelated", "control"))
        other.mkdir()
        control.mkdir(mode=0o700)
        sock = control / "deploy.sock"
        public = app / "public"
        public.mkdir(parents=True)
        (app / "Madosho").write_text("isekai=false\n")
        include = app / "data.php"
        include.write_text("<?php return 'original';")
        for name in ("vendor-a", "vendor-b"):
            vendor = app / name
            vendor.mkdir()
            (vendor / "version.php").write_text(f"<?php return '{name}';")
        alias = app / "vendor-current"
        switch(alias, "vendor-a")
        (public / "index.php").write_text("""<?php
static $hits = 0;
$hits++;
// OPcache can avoid filesystem lookups entirely on warm includes. Force a
// lookup of the same private symlink so this test actually exercises its cache.
$realVendorPath = realpath(dirname(__DIR__) . '/vendor-current');
$include = require dirname(__DIR__) . '/data.php';
$vendor = require dirname(__DIR__) . '/vendor-current/version.php';
$status = opcache_get_status(false);
echo json_encode([
    'version' => $include, 'vendor' => $vendor, 'pid' => getmypid(),
    'zts' => (bool)PHP_ZTS, 'hits' => $hits,
    'realpath_bytes' => realpath_cache_size(),
    'realpath_vendor' => $realVendorPath === false ? null : basename($realVendorPath),
    'opcache' => (bool)($status['opcache_enabled'] ?? false),
    'cached' => opcache_is_script_cached(dirname(__DIR__) . '/data.php'),
]);
""")
        ini = top / "php.ini"
        ini.write_text(f"""[PHP]
display_errors=0
log_errors=1
realpath_cache_size=4M
realpath_cache_ttl=120
[opcache]
opcache.enable=1
opcache.enable_cli=1
opcache.validate_timestamps={int(timestamps)}
opcache.revalidate_freq=0
opcache.file_update_protection=0
""")
        with socket.socket() as listener:
            listener.bind(("127.0.0.1", 0))
            port = listener.getsockname()[1]
        cfg = top / "classic.toml"
        cfg.write_text(f'''[server]
listen="127.0.0.1:{port}"
php_threads=4
max_inflight=64
[application]
root="app"
public="public"
[php]
entrypoints=["/index.php"]
ini="php.ini"
''')
        def get():
            conn = http.client.HTTPConnection("127.0.0.1", port, timeout=8)
            try:
                conn.request("GET", "/index.php")
                reply = conn.getresponse()
                raw = reply.read()
                assert reply.status == 200, (reply.status, raw[:300])
                return json.loads(raw)
            finally:
                conn.close()
        def check(version, vendor, pid, count):
            # Check the very first new request, no retries or TTL polling.
            samples = [get()]
            if count > 1:
                with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                    samples += list(pool.map(lambda _: get(), range(count - 1)))
            for sample in samples:
                assert (sample["version"], sample["vendor"], sample["pid"]) == (version, vendor, pid), sample
                assert sample["zts"] and sample["hits"] == 1 and sample["opcache"] and sample["realpath_bytes"] > 0, sample
                assert sample["realpath_vendor"] == vendor, sample
            assert any(s["cached"] for s in samples), samples[:3]
        def refresh(directory):
            return subprocess.run([binary, "deploy", "refresh", "--root", directory, "--socket", sock],
                                  capture_output=True, text=True, timeout=8)
        log = logs / f"timestamp-{int(timestamps)}.log"
        env = {**os.environ, "TENSEKAI_DEPLOY_CONTROL_SOCKET": str(sock), "PHP_INI_SCAN_DIR": ""}
        with log.open("wb") as stream:
            proc = subprocess.Popen([binary, "--config", cfg], cwd=top, env=env, stdout=stream, stderr=subprocess.STDOUT)
            try:
                until = time.monotonic() + 15
                while not sock.is_socket():
                    assert proc.poll() is None and time.monotonic() < until, log.read_text()
                    time.sleep(.03)
                while True:
                    try:
                        get()
                        break
                    except OSError:
                        assert proc.poll() is None and time.monotonic() < until, log.read_text()
                        time.sleep(.03)
                check("original", "vendor-a", proc.pid, 32)
                atomic(include, "<?php return 'updated';", not timestamps)
                if timestamps:
                    check("updated", "vendor-a", proc.pid, 48)
                else:
                    # An immutable cache should still contain the original file
                    # before refresh. Switch a private, app-local symlink too.
                    check("original", "vendor-a", proc.pid, 12)
                    switch(alias, "vendor-b")
                    denied = refresh(other)
                    assert denied.returncode != 0, denied
                    result = refresh(app)
                    assert result.returncode == 0, result
                    assert json.loads(result.stdout)["status"] == "accepted", result.stdout
                    check("updated", "vendor-b", proc.pid, 48)
                    switch(alias, "vendor-a")
                    result = refresh(app)
                    assert result.returncode == 0, result
                    check("updated", "vendor-a", proc.pid, 48)
                assert proc.poll() is None
                assert "TENSEKAI_CORE_DEFAULT_ACTIVE" not in log.read_text()
            finally:
                if proc.poll() is None:
                    proc.send_signal(signal.SIGTERM)
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill(); proc.wait(); raise
        assert proc.returncode == 0, log.read_text()
    print(f"CLASSIC_DEPLOY_CACHE_OK timestamps={int(timestamps)}", flush=True)

test(True)
test(False)
