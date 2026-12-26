#!/usr/bin/env python3
"""Real embedded PDO_PGSQL and pgsql extension integration; no Rust pool claim."""
import concurrent.futures,http.client,json,os,pathlib,re,signal,subprocess,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
OUT=ROOT/'benchmark-results/postgres'
OUT.mkdir(parents=True,exist_ok=True)
with tempfile.TemporaryDirectory() as td:
    app=pathlib.Path(td);(app/'public').mkdir()
    (app/'public/index.php').write_text(r'''<?php
header('Content-Type: application/json');
if (!extension_loaded('pdo_pgsql') || !extension_loaded('pgsql')) throw new RuntimeException('Missing embedded extension');
$pdo = new PDO('pgsql:host=127.0.0.1;port=15432;dbname=tensekai_ci', 'tensekai_ci', 'tensekai-runtime-ci-test-only', [PDO::ATTR_ERRMODE=>PDO::ERRMODE_EXCEPTION,PDO::ATTR_EMULATE_PREPARES=>false]);
$path=parse_url($_SERVER['REQUEST_URI'], PHP_URL_PATH);
if ($path==='/setup') {
    $pdo->exec('CREATE TABLE IF NOT EXISTS tensekai_pg_ci (id INTEGER PRIMARY KEY, value TEXT NOT NULL)');
    echo '{"ok":true}';return;
}
if ($path==='/dirty') {
    $pdo->beginTransaction();
    $pdo->exec("INSERT INTO tensekai_pg_ci VALUES (1,'abandoned')");
    $pdo->exec("SET LOCAL application_name='private_canary'");
    echo '{"ok":true}';return; // request shutdown must roll back
}
if ($path==='/clean') {
    echo json_encode(['count'=>(int)$pdo->query('SELECT count(*) FROM tensekai_pg_ci')->fetchColumn(), 'name'=>$pdo->query("SHOW application_name")->fetchColumn()]);return;
}
if ($path==='/pgsql') {
    $conn=pg_connect('host=127.0.0.1 port=15432 dbname=tensekai_ci user=tensekai_ci password=tensekai-runtime-ci-test-only', PGSQL_CONNECT_FORCE_NEW);
    $row=pg_fetch_row(pg_query_params($conn,'SELECT $1::int + 1',[41]));
    echo json_encode(['ok'=>(int)$row[0]===42]);pg_close($conn);return;
}
$id=(int)($_GET['id']??0);
$pdo->beginTransaction();
$q=$pdo->prepare('INSERT INTO tensekai_pg_ci VALUES (?,?)');$q->execute([$id,'initial']);
$q=$pdo->prepare('UPDATE tensekai_pg_ci SET value=? WHERE id=?');$q->execute(['updated',$id]);
$q=$pdo->prepare('SELECT value FROM tensekai_pg_ci WHERE id=?');$q->execute([$id]);
if($q->fetchColumn()!=='updated') throw new RuntimeException('read mismatch');
$q=$pdo->prepare('DELETE FROM tensekai_pg_ci WHERE id=?');$q->execute([$id]);
$pdo->commit();echo '{"ok":true}';
''')
    env=dict(os.environ)
    env['TENSEKAI_LIBPQ_TRACE']='1'
    env.pop('TENSEKAI_EXPERIMENTAL_PERSISTENT_BOOTSTRAP',None)
    with (OUT/'server.log').open('wb') as log:
        p=subprocess.Popen([str(ROOT/'target/release/tensekai-runtime'),str(app),'18097','4','32'],cwd=ROOT,env=env,stdout=log,stderr=subprocess.STDOUT)
        def request(path):
            c=http.client.HTTPConnection('127.0.0.1',18097,timeout=10)
            try:
                c.request('GET',path);r=c.getresponse();body=r.read()
                assert r.status==200,(path,r.status,body[:300])
                return json.loads(body)
            finally:c.close()
        try:
            for _ in range(100):
                assert p.poll() is None
                try:
                    assert request('/setup')=={'ok':True};break
                except OSError:time.sleep(.1)
            else:raise RuntimeError('server not ready')
            assert request('/pgsql')=={'ok':True}
            assert request('/dirty')=={'ok':True}
            baseline=request('/clean')
            assert baseline['count']==0 and baseline['name']!='private_canary',baseline
            with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
                assert all(v=={'ok':True} for v in pool.map(lambda i:request('/crud?id='+str(i)),range(2,202)))
            assert request('/clean')==baseline
            print('POSTGRES_PDO_PGSQL_OK prepared CRUD concurrent requests rollback direct libpq',flush=True)
        finally:
            if p.poll() is None:p.send_signal(signal.SIGINT)
            try:p.wait(timeout=20)
            except subprocess.TimeoutExpired:p.kill();p.wait()
        assert p.returncode==0,p.returncode

    diagnostic=(OUT/'server.log').read_text(errors='replace')
    match=re.search(r'^TENSEKAI_LIBPQ_TRACE (.+)$',diagnostic,re.M)
    assert match,'Missing libpq linker diagnostic'
    counts={key:int(value) for key,value in re.findall(r'(\w+)=(\d+)',match.group(1))}
    total=sum(counts[k] for k in ('sync','params','start','start_params'))
    assert total>=206 and counts['finish']==total,counts
    print('POSTGRES_LIBPQ_BOUNDARY_OK',counts,flush=True)
