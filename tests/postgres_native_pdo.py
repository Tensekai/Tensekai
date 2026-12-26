#!/usr/bin/env python3
"""Real PDO/pgsql pooling, exclusive leases, reset and failure tests."""
import concurrent.futures,http.client,json,os,pathlib,re,signal,subprocess,tempfile,time,statistics
ROOT=pathlib.Path(__file__).resolve().parents[1]
OUT=ROOT/'benchmark-results/postgres';OUT.mkdir(parents=True,exist_ok=True)
with tempfile.TemporaryDirectory() as td:
    app=pathlib.Path(td);(app/'public').mkdir()
    (app/'public/index.php').write_text(r'''<?php
header('Content-Type: application/json');
function db($extra='', $password='tensekai-runtime-ci-test-only'){
    return new PDO('pgsql:host=127.0.0.1;port=15432;dbname=tensekai_ci;sslmode=disable'.$extra,
        'tensekai_ci',$password,[PDO::ATTR_ERRMODE=>PDO::ERRMODE_EXCEPTION,PDO::ATTR_EMULATE_PREPARES=>false,PDO::ATTR_TIMEOUT=>5]);
}
function pid($db){return (int)$db->query('SELECT pg_backend_pid()')->fetchColumn();}
$path=parse_url($_SERVER['REQUEST_URI'],PHP_URL_PATH);
if($path==='/perf-pooled'||$path==='/perf-direct'){
    // Same native PDO operation; one exact profile versus one nonmatching DSN.
    $p=db($path==='/perf-direct'?';application_name=independent':'');
    $row=$p->query('SELECT pg_backend_pid(), 42')->fetch(PDO::FETCH_NUM);
    echo json_encode(['pid'=>(int)$row[0],'value'=>(int)$row[1]]);return;
}
if($path==='/bad'){
    try{db('', 'incorrect');echo '{"rejected":false}';}
    catch(PDOException){echo '{"rejected":true}';}return;
}
if($path==='/pgsql'){
    $c=pg_connect('host=127.0.0.1 port=15432 dbname=tensekai_ci user=tensekai_ci password=tensekai-runtime-ci-test-only sslmode=disable connect_timeout=5',PGSQL_CONNECT_FORCE_NEW);
    $r=pg_fetch_row(pg_query_params($c,'SELECT pg_backend_pid(), $1::int+1',[41]));
    pg_close($c);echo json_encode(['pid'=>(int)$r[0],'value'=>(int)$r[1]]);return;
}
if($path==='/idle-config'){
    $admin=db(';application_name=independent');
    $admin->exec(($_GET['reset']??'')==='1'
        ? "ALTER ROLE tensekai_ci IN DATABASE tensekai_ci RESET idle_session_timeout"
        : "ALTER ROLE tensekai_ci IN DATABASE tensekai_ci SET idle_session_timeout='4s'");
    echo '{"ok":true}';return;
}
if($path==='/idle-inspect'){
    $admin=db(';application_name=independent');
    $ids=$admin->query("SELECT pid FROM pg_stat_activity WHERE datname=current_database() AND usename=current_user AND application_name='' AND pid<>pg_backend_pid()")->fetchAll(PDO::FETCH_COLUMN);
    echo json_encode(array_map('intval',$ids));return;
}
if($path==='/kill'){
    $admin=db(';application_name=independent');
    $target=(int)($_GET['pid']??0);
    $q=$admin->prepare('SELECT pg_terminate_backend(?, 5000)');$q->execute([$target]);
    echo json_encode(['ok'=>$q->fetchColumn()]);return;
}
$p=db();
if($path==='/setup'){$p->exec('CREATE TABLE IF NOT EXISTS tensekai_native_pg_ci (id int PRIMARY KEY)');$p->exec('TRUNCATE tensekai_native_pg_ci');echo '{"ok":true}';return;}
if($path==='/dirty'){
    $id=pid($p);
    $p->exec("SET application_name='private_canary'; CREATE TEMP TABLE tensekai_native_temp (v int); PREPARE tensekai_native_probe AS SELECT 1; SELECT pg_advisory_lock(941338); LISTEN tensekai_native_channel");
    $p->beginTransaction();$p->exec('INSERT INTO tensekai_native_pg_ci VALUES (1)');
    echo json_encode(['pid'=>$id]);return;
}
if($path==='/failed'){
    $p->beginTransaction();
    try{$p->query('SELECT 1/0');}catch(PDOException){}
    echo '{"ok":true}';return;
}
if($path==='/nested'){
    $q=db();$ids=[pid($p),pid($q)];
    $start=microtime(true);$limited=false;
    try{$r=db();}catch(PDOException){$limited=true;}
    echo json_encode(['ids'=>$ids,'limited'=>$limited,'seconds'=>microtime(true)-$start]);return;
}
if($path==='/direct'){
    $q=db(';application_name=independent');
    echo json_encode(['pooled'=>pid($p),'direct'=>pid($q)]);return;
}
$row=$p->query("SELECT pg_backend_pid() AS pid, current_setting('application_name') <> 'private_canary' AS clean, to_regclass('pg_temp.tensekai_native_temp') IS NULL AS temp_clean, NOT EXISTS(SELECT 1 FROM pg_prepared_statements WHERE name='tensekai_native_probe') AS prepared_clean, NOT EXISTS(SELECT 1 FROM pg_locks WHERE locktype='advisory' AND pid=pg_backend_pid()) AS locks_clean, NOT EXISTS(SELECT 1 FROM pg_listening_channels()) AS listen_clean, (SELECT count(*) FROM tensekai_native_pg_ci) AS rows")->fetch(PDO::FETCH_ASSOC);
$q=$p->prepare('SELECT ?::int+1');$q->execute([41]);$row['value']=(int)$q->fetchColumn();
$row['pid']=(int)$row['pid'];echo json_encode($row);
''')
    env=dict(os.environ,TENSEKAI_PG_POOL_DSN='host=127.0.0.1 port=15432 dbname=tensekai_ci user=tensekai_ci password=tensekai-runtime-ci-test-only sslmode=disable connect_timeout=5',TENSEKAI_PG_POOL_SIZE='2',TENSEKAI_NATIVE_PG_KEEPALIVE_SECONDS='0')
    log=OUT/'native-pdo-server.log'
    with log.open('wb') as f:
        p=subprocess.Popen([str(ROOT/'target/release/tensekai-runtime'),str(app),'18125','4','32'],cwd=ROOT,env=env,stdout=f,stderr=subprocess.STDOUT)
        def request(path):
            c=http.client.HTTPConnection('127.0.0.1',18125,timeout=15)
            try:
                c.request('GET',path);r=c.getresponse();body=r.read()
                assert r.status==200,(path,r.status,body[:200]);return json.loads(body)
            finally:c.close()
        def clean(_=0):
            r=request('/clean')
            assert all(r[k] is True for k in ('clean','temp_clean','prepared_clean','locks_clean','listen_clean')),r
            assert int(r['rows'])==0 and r['value']==42,r
            return r['pid']
        try:
            for _ in range(100):
                assert p.poll() is None
                try:
                    if request('/setup')=={'ok':True}:break
                except OSError:time.sleep(.1)
            else:raise AssertionError('not ready')
            dirty=request('/dirty')['pid']
            assert clean()==dirty,'physical backend not reused'
            assert request('/failed')=={'ok':True}
            assert clean()==dirty
            assert request('/pgsql')=={'pid':dirty,'value':42}
            assert request('/bad')=={'rejected':True}
            direct=request('/direct');assert direct['pooled']!=direct['direct'],direct
            nested=request('/nested');assert len(set(nested['ids']))==2 and nested['limited'] and 2.5<=nested['seconds']<6,nested
            with concurrent.futures.ThreadPoolExecutor(max_workers=12) as executor:
                seen=set(executor.map(clean,range(200)))
            assert len(seen)<=2 and dirty in seen,seen
            old=clean();assert request('/kill?pid='+str(old))=={'ok':True}
            assert clean()!=old,'dead backend was reused'
            print('POSTGRES_LIBPQ_IDLE_RECOVERY_OK',flush=True)
            # Same runner, alternating order, explicitly verify physical reuse.
            # Relative floor, not an absolute RPS target dependent on CI hardware.
            timing={'pooled':[],'direct':[]}
            current=clean()
            for _ in range(8):
                assert request('/perf-pooled')['pid']==current
                assert request('/perf-direct')['pid']!=current
            for i in range(48):
                for arm in (('pooled','direct') if i%2==0 else ('direct','pooled')):
                    start=time.perf_counter_ns()
                    row=request('/perf-'+arm)
                    timing[arm].append(time.perf_counter_ns()-start)
                    assert row['value']==42 and (row['pid']==current)==(arm=='pooled'),row
            med={arm:statistics.median(values)/1e6 for arm,values in timing.items()}
            assert med['pooled'] <= 0.95*med['direct'],med
            print('POSTGRES_CLASSIC_PERF_FLOOR_OK '+json.dumps(med),flush=True)
        finally:
            if p.poll() is None:p.send_signal(signal.SIGINT)
            try:p.wait(timeout=25)
            except subprocess.TimeoutExpired:p.kill();p.wait()
            f.flush()
            print(log.read_text(errors='replace')[-3000:],flush=True)
        assert p.returncode==0,p.returncode
    data=log.read_text(errors='replace')
    m=re.search(r'POSTGRES_LIBPQ_POOL_STATS created=(\d+) reused=(\d+) reset=(\d+) discarded=(\d+) saturated=(\d+) drained=true',data)
    assert m and int(m[2])>=200 and int(m[4])>=1 and int(m[5])>=1,data[-2000:]
    print('POSTGRES_LIBPQ_NATIVE_PDO_OK exclusive reuse rollback discard prepared temp locks listen auth saturation recovery pgsql drain',flush=True)
    print(m[0],flush=True)

    # A separate process and explicit short policy test autonomous maintenance
    # against actual PostgreSQL idle-session timeout, not just HTTP checkout.
    kaenv=dict(env,TENSEKAI_PG_POOL_SIZE='1',TENSEKAI_NATIVE_PG_KEEPALIVE_SECONDS='1',
        TENSEKAI_NATIVE_PG_KEEPALIVE_TIMEOUT_MS='700',TENSEKAI_NATIVE_PG_KEEPALIVE_WARM='1')
    kalog=OUT/'native-pdo-keepalive.log'
    with kalog.open('wb') as f:
        p=subprocess.Popen([str(ROOT/'target/release/tensekai-runtime'),str(app),'18125','4','32'],cwd=ROOT,env=kaenv,stdout=f,stderr=subprocess.STDOUT)
        try:
            for _ in range(100):
                assert p.poll() is None
                try:
                    if request('/idle-config')=={'ok':True}:break
                except OSError:time.sleep(.1)
            else:raise AssertionError('keepalive fixture not ready')
            old=clean()
            # No HTTP traffic here; 4-second server-side idle timeout.
            time.sleep(6)
            assert request('/idle-inspect')==[old], 'scheduled SELECT 1 did not preserve physical session'
            assert clean()==old
            assert request('/kill?pid='+str(old))=={'ok':True}
            # Inspect from a nonmatching stock connection before pooled checkout.
            time.sleep(3)
            ids=request('/idle-inspect')
            assert len(ids)==1 and ids[0]!=old,ids
            assert clean()==ids[0]
            print('POSTGRES_LIBPQ_SCHEDULED_KEEPALIVE_OK timer, idle timeout, autonomous reconnect',flush=True)
        finally:
            if p.poll() is None:
                try:assert request('/idle-config?reset=1')=={'ok':True}
                finally:p.send_signal(signal.SIGINT)
            try:p.wait(timeout=25)
            except subprocess.TimeoutExpired:p.kill();p.wait()
            f.flush()
            print(kalog.read_text(errors='replace')[-3000:],flush=True)
        assert p.returncode==0,p.returncode
    data=kalog.read_text(errors='replace')
    assert re.search(r'POSTGRES_LIBPQ_KEEPALIVE index=1 ok=[1-9]\d* failed=[1-9]\d* reconnected=[1-9]\d*',data),data[-2000:]
    assert re.search(r'POSTGRES_LIBPQ_POOL_STATS .*drained=true',data),data[-2000:]
