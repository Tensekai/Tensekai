#!/usr/bin/env python3
"""One real HTTP/Zend owner, concurrent native SQL readiness, K128 and cancellation."""
import concurrent.futures, http.client, json, os, pathlib, re, signal, socket, subprocess, sys, tempfile, threading, time
root=pathlib.Path(__file__).resolve().parents[1]
binary=pathlib.Path(sys.argv[1]).resolve()
out=pathlib.Path(sys.argv[2]).resolve();out.mkdir(parents=True,exist_ok=True)
driver=sys.argv[3] if len(sys.argv)>3 else 'pgsql'
assert driver in ('mysql','pgsql')
owners=int(sys.argv[4]) if len(sys.argv)>4 else 1
assert owners in (1,4,6,8)
width=int(os.environ.get("TENSEKAI_CI_TEST_WORLD_WIDTH", "2" if owners==1 else "4"))
demand=os.environ.get("TENSEKAI_CI_DEMAND_IO_US") is not None
pool_limit=1 if os.environ.get("TENSEKAI_CI_TEST_SMALL_POOL")=="1" else (64 if owners in (4,6,8) and width==32 else max(width,8 if owners==1 else 32))
native_suspend=os.environ.get('TENSEKAI_CI_ZEND_FIBER_SUSPEND')=='1'
native_edges=native_suspend and owners==1 and width==2 and not demand and pool_limit>1
historic=os.environ.get("TENSEKAI_PROBE_HISTORIC_SCHEDULER")=="1"
env=dict(os.environ,TENSEKAI_CI_PROBE_OWNER='1',TENSEKAI_PROBE_FIBER_SLOTS=str(width),
         TENSEKAI_PROBE_SCHEDULER_TRACE='1',PROBE_SCHEDULER_DB=driver,
         TENSEI_RESET_MODE='tracked' if historic else 'tracked-verified',TENSEI_TRACKED_EPOCH='128',TENSEI_PHASE_TELEMETRY='0',
         TENSEI_NATIVE_PREFIX='all',TENSEI_SCAN_VEC='128',TENSEI_MAP_COPY='block256',
         TENSEI_MM_SPLIT='0',TENSEI_MM_EXACT='0',TENSEI_MM_CENSUS='0',
         PHP_INI_SCAN_DIR='',USE_ZEND_ALLOC='1',PHRUNNER_DB_POOL_MAX_TOTAL=str(pool_limit),
         )
env.pop('TENSEKAI_CI_MULTI_OWNER_SCHEDULER',None)
if owners in (4,6,8):env['TENSEKAI_CI_MULTI_OWNER_SCHEDULER']='1'
# Exercise configured production-shaped width, without a conflicting env override.
config_width=owners in (4,6,8) and width==32
if config_width:
    env.pop('TENSEKAI_PROBE_FIBER_SLOTS',None)
    env['TENSEKAI_CI_HTTP_ADMISSION_HEADROOM']='2'
engine='MYSQL' if driver=='mysql' else 'PG'
prefix=f'PHRUNNER_{engine}_POOL_1_'
env.update({f'PHRUNNER_{engine}_POOL_COUNT':'1',prefix+'NAME':'scheduler',
            prefix+'MAX':str(pool_limit),prefix+'KEEPALIVE_SECONDS':'0'})
if driver=='mysql':
    key=subprocess.check_output(['docker','exec','tensekai-plain-db','cat','/var/lib/mysql/public_key.pem'],text=True).replace('\x00','').strip()
    assert re.fullmatch(r'-----BEGIN PUBLIC KEY-----\s+[A-Za-z0-9+/=\s]+?\s+-----END PUBLIC KEY-----',key),'invalid MySQL fixture public key'
    env.update({prefix+'UPSTREAM':'127.0.0.1:13306',prefix+'USER':'tensekai',
                prefix+'DB':'tensekai',prefix+'PASSWORD':'tensekai-ci-only',prefix+'RSA_PUBLIC_KEY':key})
else:
    env[prefix+'DSN']='host=127.0.0.1 port=15432 dbname=tensekai sslmode=disable client_encoding=UTF8 connect_timeout=3 user=tensekai password=tensekai-ci-only'

with tempfile.TemporaryDirectory() as tmp:
    tmp=pathlib.Path(tmp);app=tmp/'app';(app/'public').mkdir(parents=True)
    (app/'public/index.php').write_text('<?php throw new RuntimeException("unexpected Classic dispatch");')
    (app/'.phrunner-generation').write_text('1\n')
    env.update(TENSEI_APP=str(app),TENSEI_BOOTSTRAP=str(root/'tests/probe_scheduler_fixture.php'))
    ini=tmp/'php.ini';ini.write_text('max_execution_time=0\nmax_input_time=-1\nopcache.enable=1\nopcache.enable_cli=1\nopcache.validate_timestamps=0\nopcache.file_update_protection=0\nopcache.memory_consumption=128\nopcache.jit=tracing\nopcache.jit_buffer_size=128M\nrealpath_cache_size=4M\nrealpath_cache_ttl=120\nsession.auto_start=0\nvariables_order=GPCS\ndisplay_errors=0\nlog_errors=1\n')
    with socket.socket() as s:s.bind(('127.0.0.1',0));port=s.getsockname()[1]
    conf=tmp/'server.toml';conf.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads={owners}\nmax_inflight={owners*32 if config_width else 128}\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\npersistent=true\n')
    if config_width:
        with conf.open('a') as f:f.write('[php.isekai]\nprewarm=32\n')
    log=out/'server.log'
    with log.open('w') as stream:
        p=subprocess.Popen([str(binary),'--config',str(conf)],cwd=app,env=env,stdout=stream,stderr=subprocess.STDOUT)
        def wait(pred,timeout=6):
            until=time.monotonic()+timeout
            while not pred(log.read_text()):
                assert p.poll() is None and time.monotonic()<until,log.read_text()[-8000:]
                time.sleep(.01)
        def call(path,timeout=10):
            c=http.client.HTTPConnection('127.0.0.1',port,timeout=timeout)
            try:
                c.request('GET',path);r=c.getresponse();data=json.loads(r.read())
                assert r.status==200,(path,r.status,data)
                owner=int(r.getheader('X-Tensei-Owner'))
                assert 0<=owner<owners,r.getheaders()
                data['owner']=owner
                assert data['previous'] is None,data
                if path in ('/slow','/short','/db'):
                    assert data['marker'] is None and data['value']==1,data
                return int(r.getheader('X-Tensei-World')),data
            finally:c.close()
        try:
            wait(lambda s:'PHrunner listening on' in s,240 if config_width else 100)
            prewarm=re.findall(r'TENSEKAI_PROBE_PREWARMED owner=(\d+) worlds=(\d+) preborn=(\d+)',log.read_text())
            assert len(prewarm)==owners and {(int(o),int(w)) for o,w,_ in prewarm}=={(o,width) for o in range(owners)},prewarm
            def dirty_wait(path, after):
                marker=f'PROBE_SCHEDULER_FIXTURE_DIRTY {path}'
                def fresh_ticket(s):
                    fresh=s[after:]
                    return marker in fresh and 'TENSEKAI_PROBE_SCHEDULER_WAIT' in fresh.rsplit(marker,1)[1]
                wait(fresh_ticket)
            if demand:
                assert owners==1 and width==2
                for _ in range(140):assert call('/ready')[0]==0
                assert log.read_text().count('TENSEKAI_PROBE_DIRECT owner=0 wait_ns=0')>=140
                assert call('/slow')[1]['done']
                assert call('/short')[1]['done']
                # Unlearned SQL path: direct cancellation must still discard
                # its lease and restore the world, without waiting 5 seconds.
                conn=socket.create_connection(('127.0.0.1',port))
                conn.sendall(b'GET /cancel HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n')
                wait(lambda s:'PROBE_SCHEDULER_FIXTURE_DIRTY /cancel' in s)
                time.sleep(.1);conn.shutdown(socket.SHUT_RDWR);conn.close()
                start=time.monotonic();assert call('/db')[1]['marker'] is None
                assert time.monotonic()-start<2
            if owners==1 and width==2:
                assert call('/db')[0]==0
                # Synchronize on an actual native readiness ticket, not a sleep.
                with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                    after_slow=len(log.read_text())
                    slow=pool.submit(call,'/slow')
                    dirty_wait('/slow',after_slow)
                    start=time.monotonic();fast=call('/ready');elapsed=time.monotonic()-start
                    assert fast[0]==1 and not slow.done() and elapsed<1.0,(fast,elapsed)
                    first=slow.result()
                    assert first[0]==0 and first[1]['done'] and first[1]['boot']!=fast[1]['boot']
                    print('PROBE_SCHEDULER_READY_BEFORE_IO',elapsed,flush=True)
                    # Touch both worlds repeatedly, cross K128 separately.
                    worlds={0:0,1:0}
                    for _ in range(140):
                        a=pool.submit(call,'/short');b=pool.submit(call,'/short')
                        for f in (a,b):
                            slot,data=f.result()
                            worlds[slot]+=1
                            assert data['boot']==(first[1]['boot'] if slot==0 else fast[1]['boot'])
                    assert all(v>=128 for v in worlds.values()),worlds
            else:
                boots={}
                worlds={(o,s):0 for o in range(owners) for s in range(width)}
                clients=owners*width if config_width else max(48,width*2)
                if config_width and owners>=6:
                    # Slot zero/low indices are intentionally preferred on the hot path.
                    # A closed wave of 256 clients drains before the next wave and
                    # under-exercises high slots with only 64 physical connections.
                    # Keep a bounded backlog below the existing 512 admission limit.
                    # This is a coverage workload, not a throughput benchmark.
                    clients=owners*width+owners*width//2
                    assert clients<2*owners*width
                    barrier=threading.Barrier(clients,timeout=60)
                    lock=threading.Lock()
                    complete=threading.Event()
                    def exercise(_):
                        barrier.wait()
                        for _ in range(256):
                            if complete.is_set():break
                            slot,data=call('/short')
                            key=(data['owner'],slot)
                            with lock:
                                assert key in worlds and data['boot']==boots.setdefault(key,data['boot']),data
                                worlds[key]+=1
                                if min(worlds.values())>=128:complete.set()
                    print('PROBE_WIDE_COVERAGE_CONTINUOUS clients=',clients,flush=True)
                    with concurrent.futures.ThreadPoolExecutor(max_workers=clients) as pool:
                        list(pool.map(exercise,range(clients)))
                else:
                    with concurrent.futures.ThreadPoolExecutor(max_workers=clients) as pool:
                        for _ in range(384 if config_width else (240 if width==32 else 120)):
                            for slot,data in pool.map(call,['/short']*clients):
                                key=(data['owner'],slot)
                                assert key in worlds and data['boot']==boots.setdefault(key,data['boot']),data
                                worlds[key]+=1
                            if min(worlds.values())>=128:break
                assert min(worlds.values())>=128 and len(set(boots.values()))==owners*width,worlds
                elapsed=None
                print('PROBE_MULTI_OWNER_WORLD_COUNTS',worlds,flush=True)
            # Disconnect with an outstanding actual SQL lease. Its driver
            # must unwind and discard the session; no reuse after cancellation.
            after_cancel=len(log.read_text())
            c=socket.create_connection(('127.0.0.1',port));c.sendall(b'GET /cancel HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n')
            dirty_wait('/cancel',after_cancel)
            c.shutdown(socket.SHUT_RDWR);c.close()
            wait(lambda s:'TENSEKAI_PROBE_SCHEDULER_CANCELLED' in s,3)
            assert call('/db')[1]['marker'] is None
            if native_edges:
                after_nested=len(log.read_text())
                assert call('/nested')[1]['nested']==1
                nested_log=log.read_text()[after_nested:]
                nested=re.search(r'PROBE_SCHEDULER_FIXTURE_NESTED\b(.*?)PROBE_SCHEDULER_FIXTURE_NESTED_FINISHED',nested_log,re.S)
                assert nested and 'TENSEKAI_PROBE_SCHEDULER_WAIT' not in nested[1],nested_log
                after_timeout=len(log.read_text())
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
                    start=time.monotonic()
                    timed=pool.submit(call,'/native-timeout',45)
                    dirty_wait('/native-timeout',after_timeout)
                    assert timed.result()[1]['timed_out'] is True
                    assert 28<=time.monotonic()-start<40
                assert call('/db')[1]['marker'] is None
            print('PROBE_SCHEDULER_CANCELLATION_AND_REUSE',worlds,flush=True)
        finally:
            if p.poll() is None:p.send_signal(signal.SIGTERM)
            try:p.wait(timeout=60)
            except subprocess.TimeoutExpired:p.kill();p.wait();raise
            print(log.read_text()[-8000:],flush=True)
    assert p.returncode==0
    data=log.read_text()
    assert f'TENSEKAI_PRODUCT_PROBE_DRAINED owners={owners}' in data
    assert data.count('TENSEI_TRACKED_PROFILE mode='+('tracked ' if historic else 'tracked-verified '))==owners,data[-8000:]
    restores=[tuple(map(int,row)) for row in re.findall(r'TENSEKAI_PROBE_SCHEDULER_WORLD owner=(\d+) slot=(\d+) restores=(\d+) rearmed=(\d+)',data)]
    assert {(o,s) for o,s,n,k in restores if n>=128 and k==n//128}=={(o,s) for o in range(owners) for s in range(width)},restores
    drains=[tuple(map(int,row)) for row in re.findall(r'TENSEKAI_PROBE_SCHEDULER_DRAINED owner=(\d+) width=(\d+) admitted=(\d+) completed=(\d+) abandoned=(\d+) waits=(\d+) cancelled=(\d+) peak=(\d+)',data)]
    assert len(drains)==owners and {o for o,w,a,c,b,t,k,p in drains if w==width and a==c+b and t>0 and p==width}==set(range(owners)),drains
    assert sum(k for o,w,a,c,b,t,k,p in drains)>=1,drains
    stats=re.search((r'MYSQL_NATIVE_STATS' if driver=='mysql' else r'POSTGRES_LIBPQ_POOL_STATS')+r' created=(\d+) reused=(\d+) reset=(\d+) discarded=(\d+).*?drained=true',data)
    assert stats and int(stats[2])>0 and int(stats[4])>=1,data[-8000:]
    if native_suspend:
        suspends=re.findall(r'TENSEKAI_PROBE_ZEND_SUSPEND owner=(\d+) waits=([1-9]\d*)',data)
        assert {int(owner) for owner,_ in suspends}==set(range(owners)),suspends
        if native_edges:assert int(stats[4])>=2,stats.groups()
    if os.environ.get('TENSEKAI_CI_ASYNC_SQL_RESET')=='1':
        marker='MYSQL_NATIVE_ASYNC_RESET' if driver=='mysql' else 'POSTGRES_ASYNC_RESET'
        async_reset=re.search(marker+r' submitted=(\d+) completed=(\d+)',data)
        assert async_reset and int(async_reset[1])>0 and async_reset[1]==async_reset[2],data[-8000:]
    if os.environ.get('TENSEKAI_CI_REUSE_FRAMES')=='1':
        frame_reuse=re.findall(r'TENSEKAI_PROBE_FRAME_REUSE owner=(\d+) slots=(\d+) requests=(\d+)',data)
        assert len(frame_reuse)==owners and all(int(n)>0 and int(w)==width for _,w,n in frame_reuse),frame_reuse
    if os.environ.get('TENSEKAI_CI_REUSE_FIBER_STACK')=='1':
        prewarm_stacks=re.findall(r'TENSEKAI_PROBE_STACK_PREWARMED owner=(\d+) slots=(\d+)',data)
        assert len(prewarm_stacks)==owners and {(int(o),int(w)) for o,w in prewarm_stacks}=={(o,width) for o in range(owners)},prewarm_stacks
        stack_reuse=re.findall(r'TENSEKAI_PROBE_STACK_REUSE owner=(\d+) slots=(\d+) hits=(\d+)',data)
        assert len(stack_reuse)==owners and all(int(n)>0 and int(w)==width for _,w,n in stack_reuse),stack_reuse
    if os.environ.get('TENSEKAI_CI_TEST_SMALL_POOL')=='1':
        if driver=='mysql':
            acq=re.search(r'MYSQL_NATIVE_COOPERATIVE_ACQUIRE submitted=(\d+) finished=(\d+) active=(\d+) drained=true',data)
            assert acq and int(acq[1])>0 and acq[1]==acq[2] and int(acq[3])==0,data[-8000:]
        else:
            acq=re.search(r'POSTGRES_COOPERATIVE_ACQUIRE attempts=(\d+) capacity_ticks=(\d+)',data)
            assert acq and int(acq[2])>0,data[-8000:]
    (out/'summary.json').write_text(json.dumps({'driver':driver,'owners':owners,'width':width,'configured_width':config_width,'prewarm':prewarm,'ready_before_io_seconds':elapsed,'drains':drains,'worlds':restores,'db':list(map(int,stats.groups()))},indent=2))
