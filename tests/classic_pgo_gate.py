#!/usr/bin/env python3
"""Exercise the real native HTTP SAPI. Not a throughput benchmark."""
import concurrent.futures
import http.client
import json
import os
import pathlib
import signal
import socket
import subprocess
import sys
import tempfile
import time

def reserve_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]

def request(port, value, method="POST", path="/api/work"):
    payload = json.dumps({"value": value}).encode() if method == "POST" else None
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        conn.request(method, path + "?q=" + str(value), payload,
                     {"Content-Type": "application/json", "Cookie": "pgo=" + str(value)})
        response = conn.getresponse()
        body = response.read()
        assert response.status == 200, (response.status, body[:300])
        data = json.loads(body)
        assert data["q"] == str(value) and data["cookie"] == str(value), data
        assert data["value"] == (value if payload else -1), data
        assert data["sum"] == 4950 + value and data["sapi"] == "tensekai", data
        assert data["script"] == "/api/index.php", data
        assert data["opcache"] and data["jit"]["on"] and data["jit"]["kind"] == 5, data
    finally:
        conn.close()

def run(binary, phase, log):
    with tempfile.TemporaryDirectory(prefix="tensekai-pgo-") as temp:
        root = pathlib.Path(temp)
        api = root / "site/public/api"
        api.mkdir(parents=True)
        (api / "index.php").write_text("""<?php
final class PgoArithmetic {
    public static function work(int $q): int {
        $sum = $q;
        for ($i = 0; $i < 100; ++$i) $sum += $i;
        return $sum;
    }
}
$input = json_decode(file_get_contents('php://input'), true);
$status = opcache_get_status(false);
header('Content-Type: application/json');
echo json_encode(['q'=>$_GET['q'],'cookie'=>$_COOKIE['pgo'],
'value'=>$input['value']??-1,'sum'=>PgoArithmetic::work((int)$_GET['q']),
'script'=>$_SERVER['SCRIPT_NAME'],'sapi'=>PHP_SAPI,
'opcache'=>$status['opcache_enabled']??false,'jit'=>$status['jit']??null], JSON_THROW_ON_ERROR);
""")
        (root / "site/Madosho").write_text("isekai=false\n")
        (root / "php.ini").write_text("""[PHP]
display_errors=Off
log_errors=On
date.timezone=UTC
memory_limit=128M
variables_order=EGPCS
[opcache]
opcache.enable=1
opcache.enable_cli=1
opcache.validate_timestamps=0
opcache.jit=tracing
opcache.jit_buffer_size=128M
opcache.memory_consumption=128
""")
        module=os.environ.get("TENSEKAI_PGO_OPCACHE_PATH")
        if module:
            module_path=pathlib.Path(module)
            assert module_path.is_absolute() and module_path.is_file()
            target=root / "php.ini"
            target.write_text("zend_extension="+json.dumps(str(module_path))+"\n"+target.read_text())
        port = reserve_port()
        config = root / "site.toml"
        config.write_text(f"""[server]
listen="127.0.0.1:{port}"
php_threads=2
[application]
root="site"
public="public"
[php]
entrypoints=["/api/index.php"]
ini="php.ini"
""")
        with open(log, "wb") as output:
            proc = subprocess.Popen([str(binary), "--config", str(config)], stdout=output,
                                    stderr=subprocess.STDOUT, cwd=root)
            try:
                for _ in range(100):
                    assert proc.poll() is None, proc.returncode
                    try:
                        request(port, 0)
                        break
                    except OSError:
                        time.sleep(.1)
                else:
                    raise RuntimeError("gateway did not start")
                # Separate training and holdout values and methods.
                start, count = (1, 1024) if phase == "train" else (20001, 128)
                with concurrent.futures.ThreadPoolExecutor(max_workers=2) as executor:
                    list(executor.map(lambda n: request(port, n, "GET" if n % 3 == 0 else "POST",
                                                        "/api/holdout" if phase == "holdout" else "/api/work"),
                                      range(start, start + count)))
            finally:
                if proc.poll() is None:
                    proc.send_signal(signal.SIGINT)
                try:
                    proc.wait(timeout=30)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
                    raise
                assert proc.returncode == 0, proc.returncode
    assert "TENSEKAI_CORE_DEFAULT_ACTIVE" not in pathlib.Path(log).read_text(errors="replace")
    print("TENSEKAI_CLASSIC_PGO_" + phase.upper() + "_OK", flush=True)

if __name__ == "__main__":
    assert len(sys.argv) == 4 and sys.argv[2] in {"train", "holdout"}
    run(pathlib.Path(sys.argv[1]).resolve(strict=True), sys.argv[2], sys.argv[3])
