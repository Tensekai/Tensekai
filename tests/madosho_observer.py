#!/usr/bin/env python3
"""Exercise background observation by checking the real HTTP worker bootstrap."""
import http.client
import json
import os
import pathlib
import signal
import socket
import subprocess
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parents[1]
OUT = ROOT / "benchmark-results/sapi-compat"
OUT.mkdir(parents=True, exist_ok=True)
with tempfile.TemporaryDirectory() as td:
    site = pathlib.Path(td)
    app = site / "project"
    public = app / "public"
    nested = app / "v2"
    descendant = nested / "deeper/api"
    other_public = site / "www/api"
    for d in (public, nested, descendant, other_public):
        d.mkdir(parents=True)
    (app / "Madosho").write_text('isekai=true\n[observer]\nextra_files=["www/api/index.php"]\n')
    (nested / "Madosho").write_text("isekai=false\n")
    (descendant / "Madosho").write_text("isekai=true\n")
    # Keep the already-supported legacy generation control in place.
    (app / ".tensekai-generation").write_text("one\n")
    extra = other_public / "index.php"
    extra.write_text("<?php // deliberately not a configured HTTP entrypoint\n")
    (public / "index.php").write_text(
        """<?php
$boot = tensekai_run_once(static fn() => bin2hex(random_bytes(8)));
tensekai_on_request(static fn(array $request): array => [
    'status' => 200, 'headers' => [], 'body' => $boot,
]);
"""
    )
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    cfg = site / "server.toml"
    cfg.write_text(
        f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=1\nmax_inflight=16\n'
        f'[application]\nroot={json.dumps(str(app))}\nobserver_root={json.dumps(str(site))}\n'
        f'[php]\nini={json.dumps(str(ROOT / "php.ini"))}\npersistent=true\n'
    )

    def boot():
        c = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
        try:
            c.request("GET", "/")
            result = c.getresponse()
            body = result.read().decode()
            assert result.status == 200 and len(body) == 16, (result.status, body)
            return body
        finally:
            c.close()

    env = dict(os.environ)
    env.pop("TENSEKAI_EXPERIMENTAL_PERSISTENT_BOOTSTRAP", None)
    with (OUT / "madosho-observer.log").open("wb") as log:
        child = subprocess.Popen(
            [str(ROOT / "target/release/tensekai-runtime"), "--config", str(cfg)],
            env=env, stdout=log, stderr=subprocess.STDOUT,
        )
        try:
            until = time.monotonic() + 12
            while True:
                assert child.poll() is None, child.returncode
                try:
                    first = boot()
                    break
                except OSError:
                    assert time.monotonic() < until, "server not ready"
                    time.sleep(0.05)
            (nested / "controller.php").write_text("<?php // Classic child\n")
            (descendant / "index.php").write_text("<?php // separate ISEKAI child, no parent restart\n")
            until = time.monotonic() + 5
            while "TENSEKAI_OBSERVER_NESTED_APPLICATIONS count=1" not in (OUT / "madosho-observer.log").read_text():
                assert time.monotonic() < until, "nested ISEKAI declaration was not discovered through Classic boundary"
                time.sleep(0.05)
            (other_public / "unrelated.html").write_text("unrelated")
            # Ordinary writes must not request a parent generation.
            for _ in range(24):
                time.sleep(0.1)
                assert boot() == first, "unrelated edit restarted the parent"
            dynamic = nested / "new/subapp"
            dynamic.mkdir(parents=True)
            (dynamic / "Madosho").write_text("isekai=true\n")
            until = time.monotonic() + 5
            while "TENSEKAI_OBSERVER_NESTED_APPLICATIONS count=2" not in (OUT / "madosho-observer.log").read_text():
                assert time.monotonic() < until, "new nested declaration not observed"
                time.sleep(0.05)
            assert boot() == first
            new = other_public / ".upload.tmp"
            new.write_text("<?php // replacement wrapper\n")
            new.replace(extra)
            until = time.monotonic() + 10
            while True:
                now = boot()
                if now != first:
                    assert boot() == now, "generation is not stable"
                    until_logs = time.monotonic() + 3
                    while "TENSEKAI_OBSERVER_FILE " not in (OUT / "madosho-observer.log").read_text():
                        assert time.monotonic() < until_logs, "missing change detail"
                        time.sleep(0.02)
                    logs = (OUT / "madosho-observer.log").read_text().splitlines()
                    summary = [json.loads(line.split("TENSEKAI_OBSERVER_CHANGE ", 1)[1]) for line in logs if "TENSEKAI_OBSERVER_CHANGE " in line]
                    details = [json.loads(line.split("TENSEKAI_OBSERVER_FILE ", 1)[1]) for line in logs if "TENSEKAI_OBSERVER_FILE " in line]
                    assert summary[-1]["changed_files"] == 1, summary
                    assert any(d["path"] == "www/api/index.php" and d["scope"] == "extra" and d["generation"] == summary[-1]["generation"] for d in details), details
                    break
                assert time.monotonic() < until, "extra-file replacement was not observed"
                time.sleep(0.05)
        finally:
            if child.poll() is None:
                child.send_signal(signal.SIGINT)
            try:
                child.wait(timeout=15)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
                raise
        assert child.returncode == 0, child.returncode
print("TENSEKAI_MADOSHO_OBSERVER_OK child_pruned extra_replace_reloaded", flush=True)
