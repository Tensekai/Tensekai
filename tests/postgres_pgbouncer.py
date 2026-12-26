#!/usr/bin/env python3
"""Exercise stock PDO and pgsql through a real bounded PgBouncer session pool."""
import pathlib,tempfile,subprocess,time,http.client,json,os,signal,concurrent.futures,shutil
ROOT=pathlib.Path(__file__).resolve().parents[1];BIN=ROOT/'target/release/tensekai-runtime'
with tempfile.TemporaryDirectory() as td:
    base=pathlib.Path(td);app=base/'app';(app/'public').mkdir(parents=True)
    auth=base/'users.txt';auth.write_text('"tensekai_ci" "tensekai-runtime-ci-test-only"\n');auth.chmod(0o600)
    conf=base/'pgbouncer.ini'
    conf.write_text(f'''[databases]
tensekai_ci = host=127.0.0.1 port=15432 dbname=tensekai_ci
[pgbouncer]
listen_addr = 127.0.0.1
listen_port = 16432
unix_socket_dir =
auth_type = scram-sha-256
auth_file = {auth}
pool_mode = session
default_pool_size = 2
max_db_connections = 2
max_client_conn = 32
reserve_pool_size = 0
server_reset_query = DISCARD ALL
server_idle_timeout = 60
query_wait_timeout = 10
server_connect_timeout = 5
log_connections = 0
log_disconnections = 0
''')
    (app/'public/index.php').write_text(r'''<?php
header('Content-Type: application/json');
$pdo=new PDO('pgsql:host=127.0.0.1;port=16432;dbname=tensekai_ci;sslmode=disable','tensekai_ci','tensekai-runtime-ci-test-only',[PDO::ATTR_ERRMODE=>PDO::ERRMODE_EXCEPTION,PDO::ATTR_EMULATE_PREPARES=>false]);
$path=parse_url($_SERVER['REQUEST_URI'],PHP_URL_PATH);
if($path==='/setup'){$pdo->exec('CREATE TABLE IF NOT EXISTS tensekai_pool_ci (id int PRIMARY KEY)');echo '{"ok":true}';return;}
if($path==='/dirty'){
    $pdo->exec("SET application_name='private_canary'; CREATE TEMP TABLE tensekai_pool_temp (v int); PREPARE tensekai_pool_probe AS SELECT 1; SELECT pg_advisory_lock(941337)");
    $pdo->beginTransaction();$pdo->exec('INSERT INTO tensekai_pool_ci VALUES (1)');
    echo json_encode(['pid'=>(int)$pdo->query('SELECT pg_backend_pid()')->fetchColumn()]);return;
}
if($path==='/pgsql'){
    $c=pg_connect('host=127.0.0.1 port=16432 dbname=tensekai_ci user=tensekai_ci password=tensekai-runtime-ci-test-only sslmode=disable',PGSQL_CONNECT_FORCE_NEW);
    $v=pg_fetch_row(pg_query_params($c,'SELECT $1::int+1',[41]));pg_close($c);echo json_encode(['ok'=>(int)$v[0]===42]);return;
}
if($path==='/bad'){
    try {new PDO('pgsql:host=127.0.0.1;port=16432;dbname=tensekai_ci;sslmode=disable','tensekai_ci','incorrect');}
    catch(PDOException $e){echo '{"rejected":true}';return;}
    echo '{"rejected":false}';return;
}
$row=$pdo->query("SELECT pg_backend_pid() AS pid, current_setting('application_name') <> 'private_canary' AS clean, to_regclass('pg_temp.tensekai_pool_temp') IS NULL AS temp_clean, NOT EXISTS(SELECT 1 FROM pg_prepared_statements WHERE name='tensekai_pool_probe') AS prepared_clean, NOT EXISTS(SELECT 1 FROM pg_locks WHERE locktype='advisory' AND pid=pg_backend_pid()) AS locks_clean, (SELECT count(*) FROM tensekai_pool_ci) AS rows")->fetch(PDO::FETCH_ASSOC);
$q=$pdo->prepare('SELECT ?::int + 1');$q->execute([41]);$row['prepared_value']=(int)$q->fetchColumn();
echo json_encode($row);
''')
    logs=[];procs=[]
    def spawn(args,name):
        log=(base/(name+'.log')).open('wb');logs.append(log)
        p=subprocess.Popen(args,cwd=ROOT,stdout=log,stderr=subprocess.STDOUT);procs.append(p);return p
    def request(path):
        c=http.client.HTTPConnection('127.0.0.1',18123,timeout=15)
        try:
            c.request('GET',path);r=c.getresponse();body=r.read();assert r.status==200,(r.status,body[:200]);return json.loads(body)
        finally:c.close()
    try:
        pooler=spawn([shutil.which('pgbouncer'),str(conf)],'pooler')
        # Wait for the listener before starting the embedded PHP server.
        import socket
        for _ in range(100):
            assert pooler.poll() is None
            try:
                with socket.create_connection(('127.0.0.1',16432),timeout=.2):break
            except OSError:time.sleep(.1)
        else:raise AssertionError('pooler not ready')
        p=spawn([str(BIN),str(app),'18123','4','32'],'tensekai-runtime')
        for _ in range(100):
            assert p.poll() is None
            try:
                assert request('/setup')=={'ok':True};break
            except OSError:time.sleep(.1)
        else:raise AssertionError('PHP not ready')
        assert request('/pgsql')=={'ok':True}
        pid=request('/dirty')['pid']
        def clean(_):
            r=request('/clean')
            assert all(r[k] is True for k in ('clean','temp_clean','prepared_clean','locks_clean')),r
            assert int(r['rows'])==0 and r['prepared_value']==42,r
            return int(r['pid'])
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
            seen=set(pool.map(clean,range(80)))
        assert pid in seen and len(seen)<=2,seen
        assert request('/bad')=={'rejected':True}
        assert clean(0) in seen
        print('POSTGRES_PGBOUNCER_PDO_OK pooled backend reuse rollback temp prepared locks authentication pgsql concurrency')
    finally:
        for p in reversed(procs):
            if p.poll() is None:p.send_signal(signal.SIGTERM)
            try:p.wait(timeout=25)
            except subprocess.TimeoutExpired:p.kill();p.wait()
        for log in logs:log.close()
        for path in base.glob('*.log'):print(path.name,path.read_text()[-2000:])
        assert all(p.returncode==0 for p in procs),[p.returncode for p in procs]
