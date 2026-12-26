#!/usr/bin/env python3
"""Exercise the standalone CLI against the release binary in Classic mode."""
import http.client
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "target/release/tensekai-runtime"
OUT = ROOT / "benchmark-results/auto-registration"
OUT.mkdir(parents=True, exist_ok=True)

with tempfile.TemporaryDirectory(prefix="tensekai-deploy-") as temp:
    top = Path(temp).resolve()
    app = top / "app"
    unrelated = top / "unrelated"
    private = top / "control"
    unrelated.mkdir()
    private.mkdir(mode=0o700)
    public = app / "public"
    public.mkdir(parents=True)
    sock = private / "deploy.sock"
    (public / "index.php").write_text("<?php echo 'old-'; require dirname(__DIR__) . '/included.php';")
    included = app / "included.php"
    included.write_text("<?php echo 'include-old';")
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    cfg = top / "classic.toml"
    cfg.write_text(
        f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=1\n'
        f'[application]\nroot={json.dumps(str(app))}\n'
        f'[php]\nini={json.dumps(str(ROOT / "php.ini"))}\nentrypoints=["/index.php"]\n'
    )
    log_path = OUT / "deploy-refresh.log"
    env = dict(os.environ, TENSEKAI_DEPLOY_CONTROL_SOCKET=str(sock))

    def get():
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        try:
            conn.request("GET", "/index.php")
            res = conn.getresponse()
            return res.status, res.read()
        finally:
            conn.close()

    def refresh(directory):
        return subprocess.run(
            [BIN, "deploy", "refresh", "--root", directory, "--socket", sock],
            text=True, capture_output=True, timeout=5, check=False,
        )

    with log_path.open("wb") as log:
        proc = subprocess.Popen([BIN, "--config", cfg], env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                assert proc.poll() is None, log_path.read_text()
                try:
                    if sock.is_socket() and get() == (200, b"old-include-old"):
                        break
                except OSError:
                    pass
                time.sleep(.05)
            else:
                raise AssertionError(log_path.read_text())

            assert refresh(unrelated).returncode != 0
            for target, content in (
                (public / "index.php", "<?php echo 'new-'; require dirname(__DIR__) . '/included.php';"),
                (included, "<?php echo 'include-new';"),
            ):
                replacement = target.with_suffix(".next")
                replacement.write_text(content)
                previous = target.stat()
                os.utime(replacement, ns=(previous.st_atime_ns, previous.st_mtime_ns))
                replacement.replace(target)
            result = refresh(app)
            assert result.returncode == 0, result.stderr
            assert json.loads(result.stdout) == {"status": "accepted", "ticket": 1}
            observed = get()
            assert observed == (200, b"new-include-new"), (observed, log_path.read_text())
            deadline = time.monotonic() + 5
            while "TENSEKAI_PERSISTENT_GENERATION epoch=" not in log_path.read_text():
                assert time.monotonic() < deadline, log_path.read_text()
                time.sleep(.03)
            print("TENSEKAI_STANDALONE_DEPLOY_REFRESH_OK")
        finally:
            if proc.poll() is None:
                proc.send_signal(signal.SIGTERM)
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
