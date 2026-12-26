#!/usr/bin/env python3
"""Real synchronous PDO/libpq lease gate. No synthetic SQL or async DB shim."""
import concurrent.futures, http.client, json, os, re, signal, socket, subprocess, sys, tempfile, time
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
with tempfile.TemporaryDirectory() as td:
    root=Path(td); app=root/'app'; (app/'public').mkdir(parents=True); (root/'signals').mkdir()
    (app/'public/index.php').write_text(Path(__file__).with_name('sync-pg-fixture.php').read_text())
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
    env=dict(os.environ,SAKER_EXPERIMENTAL_FIXED32='1',SAKER_EXPERIMENTAL_FIXED32_PG_POOL='1',USE_ZEND_ALLOC='1',
        PHRUNNER_PG_POOL_DSN='host=127.0.0.1 port=5432 dbname=isekai user=isekai password=isekai-ci-password sslmode=disable connect_timeout=5',
        PHRUNNER_PG_POOL_SIZE='2',PHRUNNER_NATIVE_PG_KEEPALIVE_SECONDS='0')
    if jit!='off':env['SAKER_EXPERIMENTAL_FIXED32_ACCELERATOR']='1'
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
                if action not in ('bad','saturated','ping'):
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
            assert len({r['boot'] for r in rows})>=8,rows
            if jit!='off':
                assert max(r['accel']['hits'] for r in rows)>0,rows
                if jit!='disable':
                    assert any(r['accel']['jit']['buffer_free']<r['accel']['jit']['buffer_size'] for r in rows),rows
            assert call('bad')=={'rejected':True}
            # Reactor suspends a capacity waiter; the old non-Reactor path rejects it.
            reactor='ISEKAI_PRODUCTION_REACTOR owner=0' in log.read_text()
            with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
                a=ex.submit(call,'hold',101); b=ex.submit(call,'hold',102)
                wait_for(lambda:all(marker(t,'ready').exists() for t in (101,102)),1.5)
                ids={int(marker(t,'ready').read_text()) for t in (101,102)}
                assert len(ids)==2 and first in ids,ids
                if reactor:
                    start=time.monotonic()
                    queued=ex.submit(call,'queue',103)
                    wait_for(lambda:marker(103,'checkout').exists(),0.8)
                    assert not queued.done() and not a.done() and not b.done()
                    ping_start=time.monotonic()
                    assert call('ping')=={'ping':True}
                    assert time.monotonic()-ping_start<0.8 and not a.done() and not b.done() and not queued.done()
                    assert {a.result()['pid'],b.result()['pid']}==ids
                    assert queued.result(timeout=5)['pid'] in ids
                    assert time.monotonic()-start<5
                    print('ISEKAI_POSTGRES_COOPERATIVE_CAPACITY_OK',flush=True)
                else:
                    start=time.monotonic()
                    assert call('saturated')=={'rejected':True}
                    assert time.monotonic()-start<1.2,'checkout blocked the owner'
                    assert not a.done() and not b.done(),'leases already released'
                    assert {a.result()['pid'],b.result()['pid']}==ids
            assert all(call('clean',i)['pid'] in ids for i in range(40,72))
            # The caller does not explicitly suspend. On a single owner the
            # fast request must finish while PostgreSQL delays a prepared query.
            if owners == 1:
                with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
                    slow=ex.submit(call,'wire_wait',401)
                    wait_for(lambda:marker(401,'wire').exists())
                    slow_pid=int(marker(401,'wire').read_text())
                    fast=call('clean',402)
                    assert fast['pid']!=slow_pid and not slow.done(), 'PostgreSQL wait blocked the owner'
                    assert slow.result()['pid']==slow_pid
                    print('ISEKAI_POSTGRES_WIRE_FIBER_PROOF fast_first=True',flush=True)
            # Drop an actual HTTP connection while its PDO transaction is live.
            with socket.create_connection(('127.0.0.1',port),timeout=3) as s:
                s.sendall(b'GET /api?action=hold&token=201 HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n')
                wait_for(lambda:marker(201,'ready').exists())
                s.shutdown(socket.SHUT_RDWR)
            wait_for(lambda:marker(201,'done').exists(),1.2)
            # Hold both physical sessions again: cancelled lease must be
            # available and reset, not merely replaced by a direct connection.
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
                a=ex.submit(call,'hold',301);b=ex.submit(call,'hold',302)
                wait_for(lambda:all(marker(t,'ready').exists() for t in (301,302)),1.5)
                assert {int(marker(t,'ready').read_text()) for t in (301,302)}==ids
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
    m=re.search(r'POSTGRES_LIBPQ_POOL_STATS created=(\d+) reused=(\d+) reset=(\d+) discarded=(\d+) saturated=(\d+) drained=true',data)
    assert m and int(m[1])==2 and int(m[2])>=64 and int(m[3])>=int(m[2]) and int(m[4])==0 and (reactor or int(m[5])>=1),data[-6000:]
    if reactor:
        fifo=re.search(r'POSTGRES_FIFO_WAITERS peak=(\d+) grants=(\d+) cancelled=(\d+) remaining=0',data)
        reset=re.search(r'POSTGRES_ASYNC_RESET submitted=(\d+) completed=(\d+)',data)
        assert fifo and int(fifo[1])>=1 and int(fifo[2])>=1,data[-6000:]
        assert reset and int(reset[1])>0 and reset[1]==reset[2],data[-6000:]
    drains=re.findall(r'ISEKAI_WARM_FIXED32_DRAINED admitted=(\d+) completed=(\d+) abandoned=(\d+) peak=(\d+) owner=(\d+)',data)
    assert len(drains)==owners and sum(int(d[2]) for d in drains)==1 and all(int(d[0])==int(d[1])+int(d[2]) for d in drains),drains
    print(f'ISEKAI_SYNC_PG_GATE_OK owners={owners} jit={jit} physical=2 exclusive rollback reset saturation cancellation drain',flush=True)
