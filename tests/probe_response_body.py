#!/usr/bin/env python3
"""Same-binary body ownership comparison and transport checks on a CI runner."""
import concurrent.futures
import http.client
import json
import os
from pathlib import Path
import re
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'experiments/isekai-memory'))
from service_metrics import delta, snapshot

binary, load, out = map(lambda value: Path(value).resolve(), sys.argv[1:4])
mode = sys.argv[4]
assert os.environ.get('GITHUB_ACTIONS') == 'true' and mode in ('serial', 'fixed32')
cpu = sorted(os.sched_getaffinity(0))
assert len(cpu) >= 4
service_cpu, load_cpu = ','.join(map(str, cpu[:2])), str(cpu[2])
out.mkdir(parents=True, exist_ok=True)
sizes = (256, 65536, 131072, 262144)
samples = []


def payload(size, character):
    return b'{"body":"' + character.encode() * (size - 11) + b'"}'


def open_response(port, path, method='GET', receive_buffer=None):
    conn = http.client.HTTPConnection('127.0.0.1', port, timeout=25)
    if receive_buffer:
        conn.connect()
        conn.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, receive_buffer)
    try:
        conn.request(method, path)
        reply = conn.getresponse()
        assert reply.getheader('X-Tensei-Owner') in ('0', '1', '2', '3')
        if mode == 'fixed32':
            assert reply.getheader('X-Tensei-World') is not None
        return conn, reply
    except BaseException:
        conn.close()
        raise


def check(port, path, expected, method='GET', status=200):
    conn, reply = open_response(port, path, method)
    try:
        assert (reply.status, reply.read()) == (status, b'' if method == 'HEAD' else expected)
        return reply.getheader('Content-Length')
    finally:
        conn.close()


def gates(port):
    check(port, '/empty', b'', status=204)
    check(port, '/error', b'fixture error', status=503)
    head_length=check(port, '/body/262144/a', payload(262144, 'a'), method='HEAD')

    # Keep a response open while other requests overwrite or borrow buffers.
    # Check its exact original contents, then abandon a second large reply.
    first, reply = open_response(port, '/body/262144/b', receive_buffer=16384)
    try:
        assert reply.status == 200
        prefix = reply.read(31)
        with concurrent.futures.ThreadPoolExecutor(max_workers=16) as group:
            cases = [(sizes[n % len(sizes)], chr(99 + n % 20)) for n in range(64)]
            futures = [group.submit(check, port, f'/body/{size}/{mark}', payload(size, mark)) for size,mark in cases]
            for future in futures:
                future.result()
        assert prefix + reply.read() == payload(262144, 'b')
    finally:
        first.close()
    dropped, reply = open_response(port, '/body/262144/z', receive_buffer=16384)
    reply.read(13)
    reply.close()
    dropped.close()
    check(port, '/body/256/a', payload(256, 'a'))
    return head_length


with tempfile.TemporaryDirectory() as directory:
    work = Path(directory)
    app = work / 'app'
    (app / 'public').mkdir(parents=True)
    (app / 'public/index.php').write_text('<?php throw new RuntimeException("Unexpected Classic dispatch");')
    (app / '.phrunner-generation').write_text('1\n')
    ini = work / 'php.ini'
    ini.write_text('max_execution_time=0\nmax_input_time=-1\nopcache.enable=1\nopcache.enable_cli=1\n'
                   'opcache.validate_timestamps=0\nopcache.file_update_protection=0\n'
                   'opcache.jit=tracing\nopcache.jit_buffer_size=128M\nrealpath_cache_size=4M\n'
                   'session.auto_start=0\nvariables_order=GPCS\ndisplay_errors=0\nlog_errors=1\n')
    env = dict(os.environ, TENSEI_APP=str(app), TENSEI_BOOTSTRAP=str(ROOT / 'tests/probe_response_body_fixture.php'),
               TENSEKAI_CI_PROBE_OWNER='1', TENSEKAI_CI_BODY_BENCH='1', TENSEI_RESET_MODE='tracked',
               TENSEI_TRACKED_EPOCH='128', TENSEI_PHASE_TELEMETRY='0', TENSEI_NATIVE_PREFIX='all',
               TENSEI_SCAN_VEC='128', TENSEI_MAP_COPY='block256', TENSEI_NEUTRAL_BOOT='1',
               TENSEI_MM_SPLIT='0', TENSEI_MM_EXACT='0', TENSEI_MM_CENSUS='0',
               PHP_INI_SCAN_DIR='', USE_ZEND_ALLOC='1')
    if mode == 'fixed32':
        env.update(TENSEKAI_PROBE_HISTORIC_SCHEDULER='1', TENSEKAI_CI_REUSE_FRAMES='1',
                   TENSEKAI_CI_REUSE_FIBER_STACK='1', TENSEKAI_CI_PREBORN_FIBER='1',
                   TENSEKAI_CI_HTTP_ADMISSION_HEADROOM='2', PHRUNNER_PG_POOL_COUNT='1',
                   PHRUNNER_PG_POOL_1_NAME='scheduler', PHRUNNER_PG_POOL_1_MAX='16',
                   PHRUNNER_PG_POOL_1_KEEPALIVE_SECONDS='0', PHRUNNER_DB_POOL_MAX_TOTAL='16',
                   PHRUNNER_PG_POOL_1_DSN='host=127.0.0.1 port=15432 dbname=tensekai sslmode=disable '
                                          'client_encoding=UTF8 connect_timeout=3 user=tensekai password=tensekai-ci-only')
    for size in sizes:
        (work / str(size)).write_bytes(payload(size, 'a'))
    for rep in range(3):
        head_lengths=[]
        for owned in ((False, True) if rep % 2 == 0 else (True, False)):
            arm = 'owned' if owned else 'copy'
            with socket.socket() as sock:
                sock.bind(('127.0.0.1', 0))
                port = sock.getsockname()[1]
            config = work / 'server.toml'
            config.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=4\nmax_inflight=128\n'
                              f'[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\n'
                              'persistent=true\n' + ('[php.isekai]\ncount=32\nprewarm=32\n' if mode == 'fixed32' else ''))
            log = out / f'{rep}-{arm}.log'
            with log.open('w') as stream:
                proc = subprocess.Popen(['taskset','-c',service_cpu,str(binary),'--config',str(config)],
                                        cwd=app, env=dict(env,TENSEKAI_CI_OWNED_RESPONSE_BODY=str(int(owned))),
                                        stdout=stream, stderr=subprocess.STDOUT)
                try:
                    deadline = time.monotonic() + 180
                    while 'PHrunner listening on' not in log.read_text():
                        assert proc.poll() is None and time.monotonic() < deadline, log.read_text()[-6000:]
                        time.sleep(.1)
                    head_lengths.append(gates(port))
                    for size in sizes if rep % 2 == 0 else reversed(sizes):
                        args = ['taskset','-c',load_cpu,str(load),'--expected-file',
                                f'http://127.0.0.1:{port}/body/{size}/a','GET',str(work / str(size)),'64']
                        subprocess.run(args + ['2'],check=True,capture_output=True,timeout=30)
                        before = snapshot(proc.pid)
                        raw = subprocess.check_output(args + ['5'],text=True,timeout=35)
                        after = snapshot(proc.pid)
                        match=re.search(r'requests=(\d+) checked=(\d+) bad=(\d+) duration_us=(\d+) '
                                        r'p50_us=(\d+) p95_us=(\d+) p99_us=(\d+)',raw)
                        assert match, raw
                        n, checked, errors, duration, p50, p95, p99 = map(int,match.groups())
                        assert n == checked and n > 0 and errors == 0, raw
                        row=dict(repeat=rep,arm=arm,size=size,c=64,rps=n*1e6/duration,requests=n,
                                 p50_ms=p50/1000,p95_ms=p95/1000,p99_ms=p99/1000,errors=errors,
                                 **delta(before,after,n))
                        samples.append(row)
                        print('ISEKAI_BODY_SAMPLE',json.dumps(row),flush=True)
                    head_lengths.append(gates(port))
                finally:
                    if proc.poll() is None:proc.send_signal(signal.SIGTERM)
                    try:proc.wait(timeout=60)
                    except subprocess.TimeoutExpired:proc.kill();proc.wait();raise
            report=log.read_text()
            assert proc.returncode == 0 and report.count('TENSEI_HTTP_OWNER_DRAINED') == 4, report[-8000:]
            pools=re.findall(r'TENSEKAI_PROBE_BODY_POOL owner=\d+ reused=(\d+) allocated=(\d+)',report)
            if owned:assert len(pools)==4 and sum(int(reuse) for reuse,_ in pools)>0,pools
            else:assert not pools,pools
        assert head_lengths.count(head_lengths[0])==4,head_lengths

metrics=('rps','p95_ms','p99_ms','cpu_us_per_response','rss_kib','pss_kib','errors')
summary=[dict(arm=arm,size=size,**{key:statistics.median(row[key] for row in samples
                  if row['arm']==arm and row['size']==size) for key in metrics})
         for arm in ('copy','owned') for size in sizes]
(out / 'summary.json').write_text(json.dumps(dict(mode=mode,service_cpu=service_cpu,load_cpu=load_cpu,
                                                samples=samples,summary=summary),indent=2))
