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
    (app/'public/index.php').write_text(Path(__file__).with_name('sync-dual-fixture.php').read_text())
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
    env=dict(os.environ,SAKER_EXPERIMENTAL_FIXED32='1',SAKER_EXPERIMENTAL_FIXED32_MYSQL_POOL='1',SAKER_EXPERIMENTAL_FIXED32_PG_POOL='1',USE_ZEND_ALLOC='1',
        PHRUNNER_DB_POOL_MAX_TOTAL='4',PHRUNNER_MYSQL_POOL_COUNT='1',
        PHRUNNER_PG_POOL_COUNT='1',PHRUNNER_PG_POOL_1_NAME='isekai-pg',PHRUNNER_PG_POOL_1_MAX='2',
        PHRUNNER_PG_POOL_1_KEEPALIVE_SECONDS='0',
        PHRUNNER_PG_POOL_1_DSN='host=127.0.0.1 port=5432 dbname=isekai user=isekai password=isekai-ci-password sslmode=disable connect_timeout=5',
        PHRUNNER_MYSQL_POOL_1_NAME='isekai',PHRUNNER_MYSQL_POOL_1_UPSTREAM='127.0.0.1:3306',
        PHRUNNER_MYSQL_POOL_1_USER='isekai',PHRUNNER_MYSQL_POOL_1_DB='isekai',PHRUNNER_MYSQL_POOL_1_PASSWORD='isekai-ci-password',
        PHRUNNER_MYSQL_POOL_1_RSA_PUBLIC_KEY=rsa,PHRUNNER_MYSQL_POOL_1_MAX='2',PHRUNNER_MYSQL_POOL_1_KEEPALIVE_SECONDS='0',
        PHRUNNER_NATIVE_PHYSICAL='1',PHRUNNER_NATIVE_BATCH_RESET='1',PHRUNNER_NATIVE_MYSQL_SYNC_RESET='1',PHRUNNER_NATIVE_MYSQL_POLL_READ='1')
    if jit!='off':env['SAKER_EXPERIMENTAL_FIXED32_ACCELERATOR']='1'
    default=default_environment(env)
    log=root/'server.log'
    subprocess.run([binary,'--check-config',str(cfg)],env=env,check=True,timeout=15)
    # The aggregate cap must reject startup before serving requests.
    invalid=dict(env,PHRUNNER_DB_POOL_MAX_TOTAL='3')
    rejected=subprocess.run([binary,'--config',str(cfg)],env=invalid,capture_output=True,timeout=10)
    assert rejected.returncode!=0 and b'invalid native database pool configuration' in rejected.stderr,rejected.stderr
    with log.open('w+') as out:
        p=subprocess.Popen([binary,'--config',str(cfg)],env=env,stdout=out,stderr=subprocess.STDOUT)
        def call(action,token=0):
            c=http.client.HTTPConnection('127.0.0.1',port,timeout=10)
            try:
                c.request('GET',f'/api?action={action}&token={token}')
                r=c.getresponse(); body=r.read()
                assert r.status==200,(action,token,r.status,body,log.read_text()[-6000:])
                value=json.loads(body)
                if action not in ('bad','saturated','bad-pg','saturated-pg','ping'):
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
            def pair(r):return (r['pid'],r['mid'])
            def ready(t):return tuple(json.loads(marker(t,'ready').read_text()))
            first=pair(call('setup'))
            rows=[call('clean',i) for i in range(1,33)]
            assert all(pair(r)==first for r in rows),rows
            assert len({r['boot'] for r in rows})>=8,rows
            if jit!='off':
                assert max(r['accel']['hits'] for r in rows)>0,rows
                if jit!='disable':assert any(r['accel']['jit']['buffer_free']<r['accel']['jit']['buffer_size'] for r in rows),rows
            assert call('bad')==call('bad-pg')=={'rejected':True}
            reactor='ISEKAI_PRODUCTION_REACTOR owner=0' in log.read_text()
            with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
                a=ex.submit(call,'hold',101);b=ex.submit(call,'hold',102)
                wait_for(lambda:all(marker(t,'ready').exists() for t in (101,102)),1.5)
                ids={ready(t) for t in (101,102)}
                pgids={x[0] for x in ids};myids={x[1] for x in ids}
                assert len(pgids)==len(myids)==2 and first[0] in pgids and first[1] in myids,ids
                if reactor:
                    start=time.monotonic()
                    qmysql=ex.submit(call,'queue-mysql',103)
                    qpg=ex.submit(call,'queue-pg',104)
                    wait_for(lambda:all(marker(t,'checkout').exists() for t in (103,104)),0.8)
                    assert not any(x.done() for x in (a,b,qmysql,qpg))
                    ping_start=time.monotonic()
                    assert call('ping')=={'ping':True}
                    assert time.monotonic()-ping_start<0.8 and not any(x.done() for x in (a,b,qmysql,qpg))
                    assert {pair(a.result()),pair(b.result())}==ids
                    mq=qmysql.result(timeout=5);pq=qpg.result(timeout=5)
                    assert mq['mid'] in myids and mq['pid']==0 and pq['pid'] in pgids and pq['mid']==0
                    assert time.monotonic()-start<5
                else:
                    start=time.monotonic()
                    assert call('saturated')==call('saturated-pg')=={'rejected':True}
                    assert time.monotonic()-start<1.2 and not a.done() and not b.done()
                    assert {pair(a.result()),pair(b.result())}==ids
            assert all((r:=call('clean',i))['pid'] in pgids and r['mid'] in myids for i in range(40,72))
            # Each engine has its own capacity: saturation cannot consume
            # the other engine's partition of the aggregate physical budget.
            for single,blocked,other in [('pg-only','saturated-pg','mysql-only'),('mysql-only','saturated','pg-only')]:
                for t in (401,402,403,404):
                    for suffix in ('ready','done','checkout'):marker(t,suffix).unlink(missing_ok=True)
                with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
                    a=ex.submit(call,single,401);b=ex.submit(call,single,402)
                    wait_for(lambda:all(marker(t,'ready').exists() for t in (401,402)),1.5)
                    if reactor:
                        q=ex.submit(call,'queue-pg' if single=='pg-only' else 'queue-mysql',404)
                        wait_for(lambda:marker(404,'checkout').exists(),0.8)
                        assert not q.done() and not a.done() and not b.done()
                    else:
                        assert call(blocked)=={'rejected':True}
                    c=ex.submit(call,other,403)
                    wait_for(lambda:marker(403,'ready').exists(),1)
                    assert not a.done() and not b.done()
                    if reactor:assert not q.done()
                    a.result();b.result();c.result()
                    if reactor:
                        qr=q.result(timeout=5)
                        assert (qr['pid'] in pgids and qr['mid']==0) if single=='pg-only' else (qr['mid'] in myids and qr['pid']==0)
            if reactor:print('ISEKAI_DUAL_COOPERATIVE_CAPACITY_OK',flush=True)
            with socket.create_connection(('127.0.0.1',port),timeout=3) as s:
                s.sendall(b'GET /api?action=hold&token=201 HTTP/1.1\r\nHost: 127.0.0.1\r\nConnection: close\r\n\r\n')
                wait_for(lambda:marker(201,'ready').exists())
                s.shutdown(socket.SHUT_RDWR)
            wait_for(lambda:marker(201,'done').exists(),1.2)
            with concurrent.futures.ThreadPoolExecutor(max_workers=2) as ex:
                a=ex.submit(call,'hold',301);b=ex.submit(call,'hold',302)
                wait_for(lambda:all(marker(t,'ready').exists() for t in (301,302)),1.5)
                assert {ready(t)[0] for t in (301,302)}==pgids
                assert {ready(t)[1] for t in (301,302)}==myids
                p.send_signal(signal.SIGTERM)
                a.result();b.result()
        finally:
            if p.poll() is None:p.send_signal(signal.SIGTERM)
            try:p.wait(timeout=20)
            except subprocess.TimeoutExpired:p.kill();p.wait();raise
            out.flush();print(log.read_text()[-14000:],flush=True)
        assert p.returncode==0,p.returncode
    data=log.read_text()
    if default:assert_default(data)
    m=re.search(r'MYSQL_NATIVE_STATS created=(\d+) reused=(\d+) reset=(\d+) discarded=(\d+) drained=true',data)
    assert m and int(m[1])==2 and int(m[2])>=64 and int(m[4])==0,data[-6000:]
    pg=re.search(r'POSTGRES_LIBPQ_POOL_STATS created=(\d+) reused=(\d+) reset=(\d+) discarded=(\d+) saturated=(\d+) drained=true',data)
    assert pg and int(pg[1])==2 and int(pg[2])>=64 and int(pg[3])==int(pg[1])+int(pg[2]) and int(pg[4])==0 and (reactor or int(pg[5])>=2),data[-6000:]
    if reactor:
        fifo=re.search(r'POSTGRES_FIFO_WAITERS peak=(\d+) grants=(\d+) cancelled=(\d+) remaining=0',data)
        reset=re.search(r'POSTGRES_ASYNC_RESET submitted=(\d+) completed=(\d+)',data)
        pending=re.search(r'MYSQL_NATIVE_COOPERATIVE_ACQUIRE submitted=(\d+) finished=(\d+) active=0 drained=true',data)
        mysql_reset=re.search(r'MYSQL_NATIVE_ASYNC_RESET submitted=(\d+) completed=(\d+)',data)
        assert fifo and int(fifo[1])>=1 and int(fifo[2])>=2,data[-6000:]
        assert reset and int(reset[1])>0 and reset[1]==reset[2],data[-6000:]
        assert pending and int(pending[1])>=2 and pending[1]==pending[2],data[-6000:]
        assert mysql_reset and int(mysql_reset[1])>0 and mysql_reset[1]==mysql_reset[2],data[-6000:]
    assert int(m[3])==int(m[1])+int(m[2]),data[-6000:]
    auth=re.search(r'MYSQL_NATIVE_DIRECT_AUTH authenticated=(\d+)',data)
    physical=re.search(r'MYSQL_NATIVE_PHYSICAL leases=(\d+)',data)
    assert auth and physical and int(auth[1])==int(physical[1])==int(m[3]),data[-6000:]
    assert 'MYSQL_NATIVE_RESET_PATH sync=true' in data,data[-6000:]
    drains=re.findall(r'ISEKAI_WARM_FIXED32_DRAINED admitted=(\d+) completed=(\d+) abandoned=(\d+) peak=(\d+) owner=(\d+)',data)
    assert len(drains)==owners and sum(int(d[2]) for d in drains)==1 and all(int(d[0])==int(d[1])+int(d[2]) for d in drains),drains
    print(f'ISEKAI_SYNC_DUAL_GATE_OK owners={owners} jit={jit} physical=4 exclusive rollback reset saturation cancellation drain',flush=True)
