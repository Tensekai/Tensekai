#!/usr/bin/env python3
"""Real synchronous PDO/mysqlnd physical lease gate. No shared PHP handles."""
import base64, concurrent.futures, http.client, json, os, re, signal, socket, subprocess, sys, tempfile, time
from pathlib import Path
from core_default_test import default_environment, assert_default

binary=str(Path(sys.argv[1]).resolve()); owners=int(sys.argv[2])
assert owners in (1,4)
jit=sys.argv[3] if len(sys.argv)>3 else 'off'
assert jit in ('off','disable','function','tracing')
def work(seed):
    v=seed&65535
    for i in range(256):v=((v*33)^(i+17))&65535
    return v
# Use only the public key exported by the trusted disposable CI service.
raw=subprocess.check_output(['docker','exec',os.environ['ISEKAI_MYSQL_SERVICE'],'cat','/var/lib/mysql/public_key.pem'],timeout=10).decode('ascii').replace('\x00','').strip()
match=re.fullmatch(r'-----BEGIN PUBLIC KEY-----\s+([A-Za-z0-9+/=\s]+?)\s+-----END PUBLIC KEY-----',raw)
assert match,'invalid fixture public key'
der=base64.b64decode(''.join(match.group(1).split()),validate=True)
rsa=subprocess.run(['openssl','rsa','-pubin','-inform','DER','-pubout'],input=der,capture_output=True,check=True,timeout=10).stdout.decode('ascii')
with tempfile.TemporaryDirectory() as td:
    root=Path(td); app=root/'app'; (app/'public').mkdir(parents=True); (root/'signals').mkdir()
    (app/'public/index.php').write_text(Path(__file__).with_name('sync-mysql-fixture.php').read_text())
    # Required by the real persistent configuration and generation watcher.
    (app/'.phrunner-generation').write_text('one')
    (root/'php.ini').write_text('max_execution_time=0\nmax_input_time=-1\nopcache.enable=0\nopcache.enable_cli=0\nvariables_order=GPCS\ndisplay_errors=0\nlog_errors=1\n')
    if jit!='off':
        (app/'work.php').write_text(Path(__file__).with_name('accelerator-work.php').read_text())
        (app/'db-accel.php').write_text(Path(__file__).with_name('db-accel.php').read_text())
        ini=root/'php.ini'
        ini.write_text(ini.read_text().replace('opcache.enable=0','opcache.enable=1').replace('opcache.enable_cli=0','opcache.enable_cli=1')
            +'opcache.validate_timestamps=0\nopcache.file_update_protection=0\nopcache.force_restart_timeout=0\nopcache.memory_consumption=128\nopcache.protect_memory=0\nopcache.jit='+jit+'\nopcache.jit_buffer_size='+('0' if jit=='disable' else '64M')+'\nopcache.jit_hot_loop=8\nopcache.jit_hot_func=8\n')
    with socket.socket() as s:
        s.bind(('127.0.0.1',0)); port=s.getsockname()[1]
    cfg=root/'server.toml'
    cfg.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads={owners}\nmax_inflight={32*owners}\n[application]\nroot="app"\n[php]\nini="php.ini"\npersistent=true\n')
    env=dict(os.environ,SAKER_EXPERIMENTAL_FIXED32='1',SAKER_EXPERIMENTAL_FIXED32_MYSQL_POOL='1',USE_ZEND_ALLOC='1',
        PHRUNNER_DB_POOL_MAX_TOTAL='2',PHRUNNER_MYSQL_POOL_COUNT='1',
        PHRUNNER_MYSQL_POOL_1_NAME='isekai',PHRUNNER_MYSQL_POOL_1_UPSTREAM='127.0.0.1:3306',
        PHRUNNER_MYSQL_POOL_1_USER='isekai',PHRUNNER_MYSQL_POOL_1_DB='isekai',PHRUNNER_MYSQL_POOL_1_PASSWORD='isekai-ci-password',
        PHRUNNER_MYSQL_POOL_1_RSA_PUBLIC_KEY=rsa,PHRUNNER_MYSQL_POOL_1_MAX='2',PHRUNNER_MYSQL_POOL_1_KEEPALIVE_SECONDS='0',
        PHRUNNER_NATIVE_PHYSICAL='1',PHRUNNER_NATIVE_BATCH_RESET='1',PHRUNNER_NATIVE_MYSQL_SYNC_RESET='1',PHRUNNER_NATIVE_MYSQL_POLL_READ='1')
    if jit!='off':env['SAKER_EXPERIMENTAL_FIXED32_ACCELERATOR']='1'
    # In the enabled arm exercise the official core profile rather than
    # passing the scheduler/transport flags from an adapter.
    if os.environ.get('ISEKAI_MYSQL_FIBER_GATE')=='1':
        assert jit=='tracing'
        for key in ('SAKER_EXPERIMENTAL_FIXED32','SAKER_EXPERIMENTAL_FIXED32_ACCELERATOR',
                    'SAKER_EXPERIMENTAL_FIXED32_MYSQL_POOL','PHRUNNER_NATIVE_PHYSICAL',
                    'PHRUNNER_NATIVE_BATCH_RESET','PHRUNNER_NATIVE_MYSQL_SYNC_RESET',
                    'PHRUNNER_NATIVE_MYSQL_POLL_READ','PHRUNNER_NATIVE_MYSQL_FIBER_WAIT'):
            env.pop(key,None)
        env['TENSEKAI_CORE_PROFILE']='isekai-v1'
    default=default_environment(env)
    log=root/'server.log'
    subprocess.run([binary,'--check-config',str(cfg)],env=env,check=True,timeout=15)
    with log.open('w+') as out:
        p=subprocess.Popen([binary,'--config',str(cfg)],env=env,stdout=out,stderr=subprocess.STDOUT)
        def call(action,token=0):
            c=http.client.HTTPConnection('127.0.0.1',port,timeout=10)
            try:
                c.request('GET',f'/api?action={action}&token={token}')
                r=c.getresponse(); body=r.read()
                assert r.status==200,(action,token,r.status,body,log.read_text()[-6000:])
                value=json.loads(body)
                if action not in ('bad','saturated'):
                    assert value['token']==token,value
                    if jit!='off':
                        a=value['accel'];j=a['jit']
                        assert a['sum']==sum(work(token+i) for i in range(40)),value
                        assert a['scripts']>=3 and bool(j['on'])==(jit!='disable'),value
                        if jit!='disable':
                            assert j['enabled'] and j['kind']=={'function':0,'tracing':5}[jit] and j['buffer_size']>0,value
                    else:assert 'accel' not in value,value
                return value
            finally:c.close()
        def wait_for(check,seconds=5):
            deadline=time.monotonic()+seconds
            while time.monotonic()<deadline:
                assert p.poll() is None,log.read_text()
                if check():return
                time.sleep(.005)
            raise AssertionError(log.read_text()[-6000:])
        def marker(token,suffix):return root/'signals'/f'{token}.{suffix}'
        try:
            wait_for(lambda:'PHrunner listening on' in log.read_text(),30)
            first=call('setup')['pid']
            # Reuse the same physical session across distinct resident worlds.
            rows=[call('clean',i) for i in range(1,33)]
            assert all(r['pid']==first for r in rows),rows
            hot_default=os.environ.get('ISEKAI_HOT_DEFAULT_GATE')=='1'
            if hot_default:
                assert default and owners==1
                assert len({r['boot'] for r in rows})==1,rows
                assert "ISEKAI_ADAPTIVE_READY" in log.read_text()
            else:
                assert len({r['boot'] for r in rows})>=8,rows
            if jit!='off':
                if not hot_default:
                    assert max(r['accel']['hits'] for r in rows)>0,rows
                if jit!='disable':
                    assert any(r['accel']['jit']['buffer_free']<r['accel']['jit']['buffer_size'] for r in rows),rows
            assert call('bad')=={'rejected':True}
            wait_probe=os.environ.get('ISEKAI_MYSQL_FIBER_GATE')
            if wait_probe is not None:
                assert owners==1 and wait_probe in ('0','1')
                assert ((default or env.get('TENSEKAI_CORE_PROFILE')=='isekai-v1') if wait_probe=='1' else env.get('PHRUNNER_NATIVE_MYSQL_FIBER_WAIT')=='0')
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
                    slow=ex.submit(call,'sql-wait',801)
                    wait_for(lambda:marker(801,'query').exists(),1.0)
                    slow_id=int(marker(801,'query').read_text())
                    start=time.monotonic()
                    fast=call('clean',802)
                    elapsed=time.monotonic()-start
                    fast_first=not marker(801,'query-done').exists()
                    assert slow.result()['pid']==slow_id
                    if wait_probe=='1':
                        assert fast_first and fast['pid']!=slow_id and elapsed<0.65,(fast,slow_id,elapsed)
                        if hot_default and jit!='off':
                            # A resident world does not re-include bootstrap files.
                            # The concurrently admitted second world must hit shared OPcache.
                            assert fast['boot']!=rows[0]['boot'],fast
                            assert fast['accel']['hits']>0,fast
                    else:
                        assert not fast_first and elapsed>=0.60,(fast,slow_id,elapsed)
                    print(f'ISEKAI_MYSQL_WIRE_FIBER_PROOF enabled={wait_probe} fast_first={fast_first} fast_ms={elapsed*1000:.1f}',flush=True)

            # Two worlds retain distinct leases through suspension. A third
            # must fail fast rather than block the owner that can release it.
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
                a=ex.submit(call,'hold',101); b=ex.submit(call,'hold',102)
                wait_for(lambda:all(marker(t,'ready').exists() for t in (101,102)),1.5)
                ids={int(marker(t,'ready').read_text()) for t in (101,102)}
                assert len(ids)==2 and first in ids,ids
                start=time.monotonic()
                assert call('saturated')=={'rejected':True}
                assert time.monotonic()-start<1.2,'checkout blocked the owner'
                assert not a.done() and not b.done(),'leases already released'
                assert {a.result()['pid'],b.result()['pid']}==ids
            assert all(call('clean',i)['pid'] in ids for i in range(40,72))
            # Paired performance windows; the preceding correctness checks and
            # subsequent cancellation/drain checks are unchanged.
            if os.environ.get('ISEKAI_OWNER_RESET_BENCH')=='1':
                import statistics
                def cpu_seconds():
                    fields=Path(f'/proc/{p.pid}/stat').read_text().rsplit(')',1)[1].split()
                    return (int(fields[11])+int(fields[12]))/os.sysconf('SC_CLK_TCK')
                def sample(action, clients, seconds):
                    def worker(deadline):
                        conn=http.client.HTTPConnection('127.0.0.1',port,timeout=10)
                        times=[]
                        try:
                            while time.monotonic()<deadline:
                                t=time.perf_counter_ns()
                                conn.request('GET',f'/api?action={action}&token=999')
                                response=conn.getresponse()
                                value=json.loads(response.read())
                                assert response.status==200 and value['token']==999 and value['ok'] is True,value
                                times.append((time.perf_counter_ns()-t)/1e6)
                        finally:conn.close()
                        return times
                    start=time.monotonic();cpu=cpu_seconds()
                    with concurrent.futures.ThreadPoolExecutor(max_workers=clients) as ex:
                        futures=[ex.submit(worker,start+seconds) for _ in range(clients)]
                        values=sorted(t for f in futures for t in f.result())
                    elapsed=time.monotonic()-start
                    assert values
                    def pct(q):return values[min(len(values)-1,int(len(values)*q))]
                    return dict(action=action,clients=clients,n=len(values),rps=len(values)/elapsed,cpu_us_per_response=(cpu_seconds()-cpu)*1e6/len(values),p50_ms=pct(.5),p95_ms=pct(.95),p99_ms=pct(.99),errors=0)
                for action in ('bench-zero','bench-pdo','bench-select'):
                    for clients in (1,2):
                        sample(action,clients,1)
                        print('MYSQL_OWNER_RESET_BENCH',json.dumps(sample(action,clients,5)),flush=True)
            # Drop an actual HTTP connection while its PDO transaction is live.
            with socket.create_connection(('127.0.0.1',port),timeout=3) as s:
                s.sendall(b'GET /api?action=hold&token=201 HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n')
                wait_for(lambda:marker(201,'ready').exists())
                s.shutdown(socket.SHUT_RDWR)
            wait_for(lambda:marker(201,'done').exists(),1.2)
            fd_cancel=os.environ.get('ISEKAI_NATIVE_FD_CANCEL_GATE')=='1'
            if fd_cancel:
                assert wait_probe=='1' and owners==1
                with socket.create_connection(('127.0.0.1',port),timeout=3) as sock:
                    sock.sendall(b'GET /api?action=sql-cancel&token=901 HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n')
                    wait_for(lambda:marker(901,'query').exists())
                    lost=int(marker(901,'query').read_text())
                    sock.shutdown(socket.SHUT_RDWR)
                wait_for(lambda:marker(901,'cancelled').exists(),1.5)
                assert not marker(901,'query-done').exists()
                assert lost in ids
                ids.remove(lost)
            # Hold both physical sessions again: cancelled lease must be
            # available and reset, not merely replaced by a direct connection.
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
                a=ex.submit(call,'hold',301);b=ex.submit(call,'hold',302)
                wait_for(lambda:all(marker(t,'ready').exists() for t in (301,302)),1.5)
                final_ids={int(marker(t,'ready').read_text()) for t in (301,302)}
                if fd_cancel:
                    assert len(final_ids)==2 and ids<final_ids and lost not in final_ids
                    ids=final_ids
                else:assert final_ids==ids
                p.send_signal(signal.SIGTERM)
                assert {a.result()['pid'],b.result()['pid']}==ids
        finally:
            if p.poll() is None:p.send_signal(signal.SIGTERM)
            try:p.wait(timeout=20)
            except subprocess.TimeoutExpired:p.kill();p.wait();raise
            out.flush();print(log.read_text()[-14000:],flush=True)
        assert p.returncode==0,p.returncode
    data=log.read_text()
    if default:assert_default(data)
    m=re.search(r'MYSQL_NATIVE_STATS created=(\d+) reused=(\d+) reset=(\d+) discarded=(\d+) drained=true',data)
    assert m and int(m[1])==2+int(fd_cancel) and int(m[2])>=64 and int(m[4])==int(fd_cancel),data[-6000:]
    auth=re.search(r'MYSQL_NATIVE_DIRECT_AUTH authenticated=(\d+)',data)
    physical=re.search(r'MYSQL_NATIVE_PHYSICAL leases=(\d+)',data)
    assert auth and physical and int(auth[1])==int(physical[1])==int(m[3])+int(fd_cancel),data[-6000:]
    assert 'MYSQL_NATIVE_RESET_PATH sync=true' in data,data[-6000:]
    drains=re.findall(r'ISEKAI_WARM_FIXED32_DRAINED admitted=(\d+) completed=(\d+) abandoned=(\d+) peak=(\d+) owner=(\d+)',data)
    assert len(drains)==owners and sum(int(d[2]) for d in drains)==1+int(fd_cancel) and all(int(d[0])==int(d[1])+int(d[2]) for d in drains),drains
    if os.environ.get('ISEKAI_MYSQL_FIBER_GATE')=='1':
        assert 'TENSEKAI_CORE_PROFILE isekai-v1 fixed32=true contexts_per_owner=32 mysql_fiber_wait=true' in data,data[-6000:]
    if fd_cancel:
        matches=re.findall(r'ISEKAI_NATIVE_FD_WAITS owner=\d+ count=(\d+)',data)
        assert matches and sum(map(int,matches))>=2,data[-6000:]
        print('TENSEKAI_NATIVE_FD_CANCEL_GATE_OK',flush=True)
    print(f'ISEKAI_SYNC_MYSQL_GATE_OK owners={owners} jit={jit} physical=2 exclusive rollback reset saturation cancellation drain',flush=True)

