#!/usr/bin/env python3
"""Pool isolation qualification through the complete server's original owner."""
import concurrent.futures, collections, http.client, json, os, pathlib, re, signal, socket, subprocess, sys, tempfile, time, uuid

root=pathlib.Path(__file__).resolve().parents[1]
binary=pathlib.Path(sys.argv[1]).resolve()
opcache=binary.parent/'extensions/opcache.so'
driver=sys.argv[2]
out=pathlib.Path(sys.argv[3]).resolve()
out.mkdir(parents=True,exist_ok=True)
assert driver in ('mysql','pgsql')
env=dict(os.environ,PLAIN_DB=driver,TENSEKAI_CI_PROBE_OWNER='1',
         TENSEI_RESET_MODE='tracked-verified',TENSEI_TRACKED_EPOCH='128',
         TENSEI_NATIVE_PREFIX='all',TENSEI_SCAN_VEC='128',TENSEI_MAP_COPY='block256',
         PHP_INI_SCAN_DIR='',USE_ZEND_ALLOC='1',TENSEKAI_DB_POOL_MAX_TOTAL='8')
engine='MYSQL' if driver=='mysql' else 'PG'
prefix=f'TENSEKAI_{engine}_POOL_1_'
env[f'TENSEKAI_{engine}_POOL_COUNT']='1'
env.update({prefix+'NAME':'plain',prefix+'MAX':'8',prefix+'KEEPALIVE_SECONDS':'0'})
if driver=='mysql':
    key=subprocess.check_output(['docker','exec','tensekai-plain-db','cat','/var/lib/mysql/public_key.pem'],text=True).replace('\x00','').strip()
    assert re.fullmatch(r'-----BEGIN PUBLIC KEY-----\s+[A-Za-z0-9+/=\s]+?\s+-----END PUBLIC KEY-----',key), 'invalid MySQL fixture public key'
    env.update({prefix+'UPSTREAM':'127.0.0.1:13306',prefix+'USER':'tensekai',prefix+'DB':'tensekai',
                prefix+'PASSWORD':'tensekai-ci-only',prefix+'RSA_PUBLIC_KEY':key})
else:
    env[prefix+'DSN']='host=127.0.0.1 port=15432 dbname=tensekai sslmode=disable client_encoding=UTF8 connect_timeout=3 user=tensekai password=tensekai-ci-only'
with tempfile.TemporaryDirectory() as td:
    td=pathlib.Path(td)
    app=td/'app';(app/'public').mkdir(parents=True)
    (app/'public/index.php').write_text('<?php throw new RuntimeException("unexpected stock entrypoint");')
    (app/'.tensekai-generation').write_text('1\n')
    env.update(TENSEI_APP=str(app),TENSEI_BOOTSTRAP=str(root/'engine/isekai-memory/plain-php.php'))
    ini=td/'php.ini'
    ini.write_text('precision=14\nmax_execution_time=0\nmax_input_time=-1\nopcache.enable=1\nopcache.enable_cli=1\nopcache.validate_timestamps=0\nopcache.file_update_protection=0\nopcache.memory_consumption=128\nopcache.jit=tracing\nopcache.jit_buffer_size=128M\nrealpath_cache_size=4M\nrealpath_cache_ttl=120\nsession.auto_start=0\nvariables_order=GPCS\ndisplay_errors=0\nlog_errors=1\n')
    if opcache.is_file():ini.write_text('zend_extension='+json.dumps(str(opcache))+'\n'+ini.read_text())
    with socket.socket() as s:s.bind(('127.0.0.1',0));port=s.getsockname()[1]
    conf=td/'server.toml'
    conf.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=4\nmax_inflight=128\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\npersistent=true\n')
    def call(path,method='GET',payload=None,headers=None):
        c=http.client.HTTPConnection('127.0.0.1',port,timeout=20)
        try:
            h=dict(headers or {})
            if payload is not None:h['Content-Type']='application/json'
            c.request(method,path,json.dumps(payload) if payload is not None else None,h)
            r=c.getresponse();raw=r.read()
            assert r.status==200,(path,r.status,raw[:300])
            return r.getheader('X-Tensei-Owner'),json.loads(raw)
        finally:c.close()
    log=out/'server.log'
    with log.open('w') as stream:
        p=subprocess.Popen([str(binary),'--config',str(conf)],cwd=app,env=env,stdout=stream,stderr=subprocess.STDOUT)
        try:
            until=time.monotonic()+100
            while 'Tensekai listening on' not in log.read_text():
                assert p.poll() is None and time.monotonic()<until,log.read_text()[-8000:]
                time.sleep(.1)
            def canary(i):
                token=f'identity-{i}' if i%2==0 else None
                owner,data=call('/__sandbox/canary'+('?dirty='+token if token else ''),headers={'X-Fixture-Identity':token,'Cookie':'fixture='+token} if token else {})
                assert all(data[k] is None for k in ('previous','static','local','global')),data
                assert data['identity']==token and data['cookie']==('fixture='+token if token else None) and data['precision']=='14',data
                _,db=call('/__sandbox/db-isolation'+('?dirty=1' if token else ''))
                assert db==dict(previous=None,temporary_table=False),db
                return owner,data['boot']
            owners=collections.defaultdict(set);counts=collections.Counter()
            with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
                for batch in range(8):
                    for owner,boot in pool.map(canary,range(batch*512,(batch+1)*512)):
                        owners[owner].add(boot);counts[owner]+=1
                    if len(counts)==4 and min(counts.values())>=386:break
                assert set(counts)=={'0','1','2','3'} and min(counts.values())>=386,counts
                assert all(len(v)==1 for v in owners.values()) and len(set.union(*owners.values()))==4,owners
                def write(i):
                    rollback=i%2==0
                    assert call('/__sandbox/crud','POST',dict(token=uuid.uuid4().hex,rollback=rollback))[1]==dict(ok=True,rolled_back=rollback)
                before=call('/__sandbox/count')[1]
                list(pool.map(write,range(32)))
                after=call('/__sandbox/count')[1]
                assert before['writes']==after['writes']==0 and after['audit']-before['audit']==16,(before,after)
            assert call('/__sandbox/user?id=123')[1]==dict(id=123,name='user00123',email='user00123@example.test')
            assert len(call('/__sandbox/search?search=user01')[1]['users'])==10
            print('PRODUCT_DB_ISOLATION',driver,dict(counts),flush=True)
        finally:
            if p.poll() is None:p.send_signal(signal.SIGTERM)
            try:p.wait(timeout=60)
            except subprocess.TimeoutExpired:p.kill();p.wait();raise
            print(log.read_text()[-8000:],flush=True)
    assert p.returncode==0 and log.read_text().count('TENSEI_HTTP_OWNER_DRAINED')==4
    marker='MYSQL_NATIVE_STATS' if driver=='mysql' else 'POSTGRES_LIBPQ_POOL_STATS'
    match=re.search(marker+r' created=(\d+) reused=(\d+) reset=(\d+) discarded=(\d+).*? drained=true',log.read_text())
    assert match,log.read_text()[-8000:]
    created,reused,reset,discarded=map(int,match.groups())
    assert created>0 and reused>0 and reset>=reused and discarded==0,match.group()
    if driver=='mysql':
        owner_resets=re.search(r'MYSQL_NATIVE_OWNER_RESETS count=(\d+)',log.read_text())
        assert owner_resets and int(owner_resets[1])>0
    (out/'pool.json').write_text(json.dumps(dict(driver=driver,created=created,reused=reused,reset=reset,discarded=discarded,owners=dict(counts)),indent=2))
