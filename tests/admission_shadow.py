#!/usr/bin/env python3
"""Real satellite observer; never send an HTTP request during discovery."""
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "target/release/tensekai-runtime"
PHP = (ROOT / ".build/php/bin/php").resolve()
OUT = ROOT / "benchmark-results/auto-registration"
OUT.mkdir(parents=True, exist_ok=True)

with tempfile.TemporaryDirectory(prefix="tensekai-shadow-") as temp:
    app = Path(temp).resolve()
    public = app / "public"
    public.mkdir()
    entry = public / "index.php"
    marker = app / "never-run"
    mode = app / "Madosho"
    cfg = Path(temp) / "standalone.toml"
    subprocess.run(
        [PHP, "-n", "-r", 'exit(function_exists("token_get_all") ? 0 : 1);'],
        check=True,
    )
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        port = listener.getsockname()[1]
    cfg.write_text(
        f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=1\n'
        f'[application]\nroot={json.dumps(str(app))}\n'
        f'[php]\nini={json.dumps(str(ROOT / "php.ini"))}\nentrypoints=["/index.php"]\n'
    )

    def replace(path, body):
        temporary = path.with_suffix(".pending")
        temporary.write_text(body)
        temporary.replace(path)

    candidate = (
        "<?php \\Tensekai\\Runtime::run(static function() {"
        f'file_put_contents({json.dumps(str(marker))}, "must not run");'
        "}, static function() {});"
    )
    replace(entry, candidate)
    log_path = OUT / "admission-shadow.log"
    env = dict(os.environ, TENSEKAI_EXPERIMENTAL_INSPECTOR_PHP=str(PHP))
    with log_path.open("wb") as log:
        proc = subprocess.Popen([BIN, "--config", cfg], env=env, stdout=log, stderr=subprocess.STDOUT)

        def current():
            return re.findall(r"TENSEKAI_ADMISSION_SHADOW epoch=(\d+) candidates=(\d+) routes=(\d+)", log_path.read_text())

        def wait(want, after=0):
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline:
                assert proc.poll() is None, log_path.read_text()
                rows = current()
                if rows:
                    e, n, routes = map(int, rows[-1])
                    if n == want and e > after and routes == 1:
                        assert not marker.exists()
                        return e
                time.sleep(.04)
            raise AssertionError(log_path.read_text())

        try:
            epoch = wait(0)
            replace(mode, "mode=isekai")
            epoch = wait(1, epoch)
            replace(public / "unrelated.php", "<?php echo 'not a configured route';")
            end = time.monotonic() + .65
            while time.monotonic() < end:
                assert int(current()[-1][0]) == epoch
                time.sleep(.04)
            replace(entry, "<?php echo 'ordinary classic';")
            epoch = wait(0, epoch)
            replace(entry, candidate)
            epoch = wait(1, epoch)
            mode.unlink()
            wait(0, epoch)
            assert not marker.exists()
            print("TENSEKAI_LIVE_ADMISSION_SHADOW_OK")
        finally:
            if proc.poll() is None:
                proc.send_signal(signal.SIGTERM)
                try:
                    proc.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
