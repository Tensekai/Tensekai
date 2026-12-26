#!/usr/bin/env python3
"""Disposable CI MySQL only: kill an active physical connection inside a transaction."""
import concurrent.futures
import json
import os
import pathlib
import re
import signal
import subprocess
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[1]
OUT = ROOT / 'benchmark-results/mysql/native-recovery'
OUT.mkdir(parents=True, exist_ok=True)
# Explicitly restrict the destructive test to the CI container and database.
assert os.environ.get('TENSEKAI_BENCH_DSN') == 'mysql:host=127.0.0.1;port=13306;dbname=tensekai_ci;charset=utf8mb4'
assert os.environ.get('TENSEKAI_PROXY_UPSTREAM') == '127.0.0.1:13306'
assert os.environ.get('TENSEKAI_PROXY_DB') == 'tensekai_ci'

def sql(statement):
    result = subprocess.run(
        ['docker', 'exec', 'tensekai-runtime-ci-mysql', 'sh', '-c',
         'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot -N -B tensekai_ci -e "$1"',
         'mysql-control', statement],
        capture_output=True, text=True, check=True, timeout=10)
    return result.stdout.strip()

def get(path):
    with urllib.request.urlopen('http://127.0.0.1:18087' + path, timeout=25) as response:
        assert response.status == 200
        return json.load(response)

def exercise(physical):
    transport = 'physical' if physical else 'actor'
    env = dict(os.environ, TENSEKAI_NATIVE_MYSQL='1', TENSEKAI_NATIVE_BATCH_RESET='1',
               TENSEKAI_NATIVE_PHYSICAL=str(int(physical)), TENSEKAI_PROXY_MAX='1')
    path = OUT / f'{transport}.log'
    with path.open('wb') as log:
        proc = subprocess.Popen([str(ROOT/'target/release/tensekai-runtime'),
                                 str(ROOT/'applications/native-mysql-test'),
                                 '18087', '1', '128'], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            for _ in range(100):
                if proc.poll() is not None:
                    raise RuntimeError('recovery server exited')
                if 'Tensekai listening' in path.read_text(errors='replace'):
                    break
                time.sleep(.1)
            else:
                raise RuntimeError('recovery server not ready')
            original = int(get('/fault-prepare')['id'])
            assert original > 0
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(get, '/fault-transaction')
                deadline = time.monotonic() + 10
                while time.monotonic() < deadline:
                    # Observe the exact active query on the known backend before killing it.
                    active = sql(f"SELECT COUNT(*) FROM information_schema.PROCESSLIST WHERE ID={original} AND INFO='SELECT SLEEP(15)'")
                    if active == '1':
                        break
                    if future.done():
                        raise RuntimeError('transaction ended before fault injection')
                    time.sleep(.05)
                else:
                    raise RuntimeError('transaction did not reach fault injection point')
                sql(f'KILL CONNECTION {original}')
                failed = future.result(timeout=25)
                assert failed == {'id': original, 'failed': True}, failed
            # Independent real MySQL connection verifies no uncertain write was committed.
            assert sql('SELECT COUNT(*) FROM tensekai_native_fault') == '0'
            recovered = get('/fault-recover')
            fresh = int(recovered['id'])
            assert fresh != original and recovered['ok'] is True, recovered
            verified = get('/fault-verify')
            assert verified == {'id': fresh, 'ok': True}, verified
            assert proc.poll() is None
        finally:
            if proc.poll() is None:
                proc.send_signal(signal.SIGINT)
            try:
                proc.wait(timeout=30)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            log.flush()
    assert proc.returncode == 0
    contents = path.read_text(errors='replace')
    stats = re.search(r'MYSQL_NATIVE_STATS created=(\d+) reused=(\d+) reset=(\d+) discarded=(\d+) drained=true', contents)
    assert stats, 'missing graceful pool drain'
    created, reused, reset, discarded = map(int, stats.groups())
    assert created == 2 and discarded == 1 and reused > 0, stats.groups()
    assert reset + discarded == created + reused, stats.groups()
    print(f'MYSQL_NATIVE_RECOVERY_OK transport={transport} killed={original} recovered={fresh} '
          f'created={created} reused={reused} reset={reset} discarded={discarded} drained=true', flush=True)

try:
    for physical in (True, False):
        exercise(physical)
finally:
    sql('DROP TABLE IF EXISTS tensekai_native_fault')
