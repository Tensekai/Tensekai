#!/usr/bin/env python3
"""Same handler/in-process owner: old four args vs public buffered adapter."""
import json
import os
import pathlib
import re
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import time

root=pathlib.Path(__file__).resolve().parents[1]
binary=pathlib.Path(sys.argv[1]).resolve()
out=pathlib.Path(sys.argv[2]).resolve();out.mkdir(parents=True,exist_ok=True)
cpus=sorted(os.sched_getaffinity(0));owners=','.join(map(str,cpus[:4]))
client=','.join(map(str,cpus[4:] or cpus[:4]))
shared=not bool(cpus[4:])
results=[]
def ticks(pid):
    fields=pathlib.Path(f'/proc/{pid}/stat').read_text().rsplit(')',1)[1].split()
    return int(fields[11])+int(fields[12]) # utime+stime, summed over all threads
for repeat in range(3):
    for arm in (('historic-api','public-api') if repeat%2==0 else ('public-api','historic-api')):
        with tempfile.TemporaryDirectory() as td:
            td=pathlib.Path(td);app=td/'app';(app/'public').mkdir(parents=True)
            runtime=root/'adapters/runtime/src/Runtime.php';handler=root/'tests/fixtures/probe-generic/handler.php'
            # Exact same business logic, response validator, engine, INI and
            # load. Only API/metadata/ownership gate differs.
            intro=f"<?php require {str(runtime)!r};require {str(handler)!r};"
            if arm=='public-api':
                code=intro+'Tensekai\\Runtime::run("generic_boot","generic_handler");'
            else:
                code=intro+'''$GLOBALS['legacy_runtime']=Tensekai\\Runtime::boot("generic_boot","generic_handler");
function tensei_http_dispatch($method,$uri,$body,$headers){return $GLOBALS['legacy_runtime']->dispatch($method,$uri,$body,$headers);}'''
            index=app/'public/index.php';index.write_text(code)
            (app/'.phrunner-generation').write_text('1\n')
            ini=td/'php.ini';ini.write_text('precision=14\nopcache.enable=1\nopcache.enable_cli=1\nopcache.validate_timestamps=0\nopcache.memory_consumption=128\nopcache.jit=tracing\nopcache.jit_buffer_size=128M\nrealpath_cache_size=4M\nrealpath_cache_ttl=120\nsession.auto_start=0\nvariables_order=GPCS\nrequest_order=GP\ndisplay_errors=0\nlog_errors=1\n')
            env=dict(os.environ,TENSEI_APP=str(app),TENSEI_BOOTSTRAP=str(index),
                     TENSEKAI_CI_PROBE_OWNER='1',TENSEI_RESET_MODE='tracked',TENSEI_TRACKED_EPOCH='128',
                     TENSEI_NATIVE_PREFIX='all',TENSEI_SCAN_VEC='128',TENSEI_MAP_COPY='block256',
                     TENSEI_PHASE_TELEMETRY='0',PHP_INI_SCAN_DIR='',USE_ZEND_ALLOC='1')
            env.pop('TENSEI_BUFFERED_ENTRYPOINT',None)
            if arm=='public-api':env['TENSEI_BUFFERED_ENTRYPOINT']='1'
            with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
            conf=td/'server.toml';conf.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=4\nmax_inflight=128\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\npersistent=true\n')
            log=out/f'{repeat}-{arm}.log'
            with log.open('w') as stream:
                p=subprocess.Popen(['taskset','-c',owners,str(binary),'--config',str(conf)],cwd=app,env=env,stdout=stream,stderr=subprocess.STDOUT)
                try:
                    deadline=time.monotonic()+100
                    while 'PHrunner listening on' not in log.read_text():
                        assert p.poll() is None and time.monotonic()<deadline,log.read_text()[-8000:]
                        time.sleep(.1)
                    for c in ((1,64) if repeat%2==0 else (64,1)):
                        def load(seconds):
                            return subprocess.check_output(['taskset','-c',client,'wrk','-t'+str(min(c,4)),'-c'+str(c),'-d'+str(seconds)+'s','--timeout','10s','--latency','-s',str(root/'benchmark-preflight/scripts/wrk.lua'),f'http://127.0.0.1:{port}/probe','--','GET','generic-ok'],text=True,timeout=seconds+30)
                        load(3)
                        before=ticks(p.pid);raw=load(8);elapsed=ticks(p.pid)-before
                        match=re.search(r'BENCH_METRIC requests=(\d+) checked=(\d+) bad=(\d+) duration_us=(\d+) p50_us=(\d+) p95_us=(\d+) p99_us=(\d+)',raw)
                        assert match and 'Socket errors:' not in raw and 'Non-2xx or 3xx responses:' not in raw,raw
                        n,checked,bad,d,p50,p95,p99=map(int,match.groups());assert n==checked and n>0 and bad==0
                        row=dict(arm=arm,clients=c,repeat=repeat,requests=n,rps=n*1e6/d,p50_us=p50,p95_us=p95,p99_us=p99,cpu_us_per_response=elapsed*1e6/os.sysconf('SC_CLK_TCK')/n,errors=0,shared_client_cpu=shared)
                        results.append(row);print('PRODUCT_GENERIC_BENCH',json.dumps(row),flush=True)
                finally:
                    if p.poll() is None:p.send_signal(signal.SIGTERM)
                    try:p.wait(timeout=60)
                    except subprocess.TimeoutExpired:p.kill();p.wait();raise
                    print(log.read_text()[-5000:],flush=True)
            assert p.returncode==0 and log.read_text().count('TENSEI_HTTP_OWNER_DRAINED')==4
summary=[]
for arm in ('historic-api','public-api'):
    for c in (1,64):
        rows=[r for r in results if r['arm']==arm and r['clients']==c]
        summary.append(dict(arm=arm,clients=c,**{k:statistics.median(r[k] for r in rows) for k in ('rps','p50_us','p95_us','p99_us','cpu_us_per_response')},rps_min=min(r['rps'] for r in rows),rps_max=max(r['rps'] for r in rows)))
(out/'generic-paired.json').write_text(json.dumps(dict(samples=results,summary=summary,owner_cpus=owners,client_cpus=client,shared_client_cpu=shared),indent=2))
print('PRODUCT_GENERIC_SUMMARY',json.dumps(summary),flush=True)
