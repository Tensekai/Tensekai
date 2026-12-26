#!/usr/bin/env python3
"""One live satellite, independent local Madosho control, no discovery HTTP."""
import json, os, re, signal, socket, subprocess, tempfile, time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BIN = ROOT / "target/release/tensekai-runtime"
PHP = (ROOT / ".build/php/bin/php").resolve()
OUT = ROOT / "benchmark-results/auto-registration"
OUT.mkdir(parents=True, exist_ok=True)
with tempfile.TemporaryDirectory(prefix="tensekai-mounts-") as temp:
    site = Path(temp)
    paths = ["public/api", "public/api2", "public/api/admin", "app1", "app2"]
    for name in paths:
        (site / name).mkdir(parents=True, exist_ok=True)
    marker = site / "unexpected-side-effect"
    code = (
        "<?php \\Tensekai\\Runtime::run(static function() {"
        f'file_put_contents({json.dumps(str(marker))},"unexpected");'
        "}, static function() {});"
    )
    for folder in paths[:3]:
        (site / folder / "index.php").write_text(code)
    (site / "Madosho").write_text("isekai=true\n")
    (site / "app1/Madosho").write_text("isekai=false\n")
    (site / "app2/Madosho").write_text("isekai=true\n")
    # No Madosho for nested admin: must not inherit app1 or root.
    with socket.socket() as guard:
        guard.bind(("127.0.0.1", 0))
        port = guard.getsockname()[1]
    config = site / "site.toml"
    config.write_text(
        f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=1\n'
        f'[application]\nroot={json.dumps(str(site))}\n'
        f'[php]\nini={json.dumps(str(ROOT / "php.ini"))}\n'
        'entrypoints=["/api/index.php","/api2/index.php","/api/admin/index.php"]\n'
        'application_roots={"/api"="app1","/api2"="app2"}\n'
    )
    log_path = OUT / "multi-mount-admission.log"
    env = dict(os.environ, TENSEKAI_EXPERIMENTAL_INSPECTOR_PHP=str(PHP))
    with log_path.open("wb") as log:
        proc = subprocess.Popen([BIN, "--config", config], env=env, stdout=log, stderr=subprocess.STDOUT)
        def rows():
            result = {}
            for match in re.finditer(
                r'TENSEKAI_ADMISSION_SHADOW epoch=(\d+) candidates=(\d+) routes=(\d+) .*? scope="([^"]+)"',
                log_path.read_text()
            ):
                epoch, candidates, count, scope = match.groups()
                result[scope] = (int(epoch), int(candidates), int(count))
            return result
        def wait(scope, candidates, after=0):
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                assert proc.poll() is None, log_path.read_text()
                got = rows().get(scope)
                if got and got[0] > after and got[1:] == (candidates, 1):
                    assert not marker.exists()
                    return got
                time.sleep(.05)
            raise AssertionError(log_path.read_text())
        def replace(relative, text):
            p = site / relative
            tmp = p.with_name("Madosho.pending")
            tmp.write_text(text)
            tmp.replace(p)
        try:
            a = wait("app1/Madosho", 0)
            b = wait("app2/Madosho", 1)
            admin = wait("public/api/admin/Madosho", 0)
            replace("app1/Madosho", "isekai=true\n")
            a = wait("app1/Madosho", 1, a[0])
            assert rows()["app2/Madosho"] == b
            assert rows()["public/api/admin/Madosho"] == admin
            (site / "app1/Madosho").unlink()
            wait("app1/Madosho", 0, a[0])
            assert rows()["app2/Madosho"] == b
            replace("app2/Madosho", "isekai=false\n")
            wait("app2/Madosho", 0, b[0])
            assert not marker.exists()
        finally:
            if proc.poll() is None:
                proc.send_signal(signal.SIGTERM)
                try:
                    proc.wait(timeout=15)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
        assert proc.returncode == 0, log_path.read_text()
    # Reject exposing private roots under the static document root or aliases.
    good = config.read_text()
    for bad in ['{"/api"="public/api"}', '{"/api"="../escape"}',
                '{"/unknown"="app1"}', '{"/api"="app1","/api2"="app1"}']:
        config.write_text(good.replace('{"/api"="app1","/api2"="app2"}', bad))
        assert subprocess.run([BIN,"--check-config",config], capture_output=True, timeout=10).returncode != 0, bad
print("TENSEKAI_INDEPENDENT_MOUNT_ADMISSION_OK", flush=True)
