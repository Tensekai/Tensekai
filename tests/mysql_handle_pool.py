#!/usr/bin/env python3
"""Disposable HTTP gate for experimental stock mysqlnd PDO handles."""
import concurrent.futures,json,os,pathlib,re,signal,subprocess,time,urllib.request,tempfile,shutil
ROOT=pathlib.Path(__file__).resolve().parents[1]
OUT=ROOT/'competitive-results/mysql-handle/security';OUT.mkdir(parents=True,exist_ok=True)
def run(threads,fn):
    env=dict(os.environ,TENSEKAI_MYSQL_HANDLE_POOL='1',TENSEKAI_MYSQL_HANDLE_HOST='127.0.0.1',
        TENSEKAI_MYSQL_HANDLE_PORT='13306',TENSEKAI_MYSQL_HANDLE_USER='tensekai_ci',TENSEKAI_MYSQL_HANDLE_DB='tensekai_ci',
        TENSEKAI_MYSQL_HANDLE_PASSWORD='tensekai-runtime-ci-test-only',TENSEKAI_MYSQL_HANDLE_MAX=str(max(2,threads)),
        TENSEKAI_BENCH_DSN='mysql:host=127.0.0.1;port=13306;dbname=tensekai_ci;charset=utf8mb4',
        TENSEKAI_BENCH_USER='tensekai_ci',TENSEKAI_BENCH_PASSWORD='tensekai-runtime-ci-test-only',TENSEKAI_NATIVE_MYSQL='0')
    policy=os.environ.get('TENSEKAI_MYSQL_HANDLE_RESET','change-user')+'-'+os.environ.get('TENSEKAI_MYSQL_HANDLE_HEALTH','ping')
    logfile=OUT/f'{policy}-workers-{threads}.log'
    with tempfile.TemporaryDirectory() as temp:
        app=pathlib.Path(temp)/'app';shutil.copytree(ROOT/'applications/native-mysql-test',app)
        index=app/'public/index.php';s=index.read_text()
        def patch(old,new):
            nonlocal s
            assert s.count(old)==1,old
            s=s.replace(old,new)
        patch("    if($path==='/persistent-refused'){", """    if($path==='/handle-nested'){
        $a=db();$b=db();
        $ids=[(int)$a->query('SELECT CONNECTION_ID()')->fetchColumn(),(int)$b->query('SELECT CONNECTION_ID()')->fetchColumn()];
        check($ids[0]!==$ids[1],'exclusive nested leases violated');
        try{db();throw new RuntimeException('capacity exceeded');}catch(PDOException $e){}
        echo json_encode(['ok'=>true,'ids'=>$ids]);return;
    }
    if($path==='/handle-unsupported'){
        $a=db();$b=db(null,[PDO::MYSQL_ATTR_INIT_COMMAND=>"SET @tensekai_independent='yes'"]);
        check($a->query('SELECT CONNECTION_ID()')->fetchColumn()!==$b->query('SELECT CONNECTION_ID()')->fetchColumn(),'unsupported option pooled');
        check($b->query('SELECT @tensekai_independent')->fetchColumn()==='yes','stock option lost');
        echo '{"ok":true}';return;
    }
    if($path==='/persistent-refused'){""")
        patch("        $p->exec('CREATE TEMPORARY TABLE tensekai_native_temp(id INT)');","        $p->exec('CREATE TEMPORARY TABLE tensekai_native_temp(id INT)');\n        $p->exec('PREPARE tensekai_handle_probe FROM \\'SELECT 1\\'');")
        patch("        check($p->query('SELECT @tensekai_native_secret')->fetchColumn()===null,'variable leaked');","""        check($p->query('SELECT @tensekai_native_secret')->fetchColumn()===null,'variable leaked');
        try{$p->query('EXECUTE tensekai_handle_probe');throw new RuntimeException('prepared statement leaked');}
        catch(PDOException $e){check((int)($e->errorInfo[1]??0)===1243,'unexpected prepared statement error');}""")
        index.write_text(s)
        with logfile.open('wb') as log:
            p=subprocess.Popen([str(ROOT/'target/release/tensekai-runtime'),str(app),'18084',str(threads),'128'],cwd=ROOT,env=env,stdout=log,stderr=subprocess.STDOUT)
            def get(path):
                with urllib.request.urlopen('http://127.0.0.1:18084'+path,timeout=15) as response:
                    assert response.status==200
                    return json.load(response)
            try:
                for _ in range(100):
                    assert p.poll() is None
                    if 'Tensekai listening' in logfile.read_text(errors='replace'):break
                    time.sleep(.1)
                else:raise AssertionError('not ready')
                fn(get)
            finally:
                if p.poll() is None:p.send_signal(signal.SIGINT)
                try:p.wait(timeout=30)
                except subprocess.TimeoutExpired:p.kill();p.wait()
                log.flush()
                print(logfile.read_text(errors='replace')[-12000:],flush=True)
            assert p.returncode==0,p.returncode
    m=re.search(r'MYSQL_HANDLE_POOL_STATS created=(\d+) reused=(\d+) reset=(\d+) discarded=(\d+) denied=(\d+) drained=true',logfile.read_text())
    assert m and int(m[2])>0 and int(m[3])>=int(m[2]),'handle reuse/reset/drain not proven'
    if threads==1:assert int(m[4])>=1 and int(m[5])>=2,'fault rejection not exercised'
    else:assert int(m[4])==0 and int(m[5])==0,'unexpected stress discard or denial'
def isolation(get):
    assert get('/bad-password')=={'ok':True}
    assert get('/bad-user')=={'ok':True}
    assert get('/handle-unsupported')=={'ok':True}
    a=get('/mutate');assert get('/verify')==a,'session state or physical handle changed'
    assert get('/metadata')=={'id':a['id'],'ok':True}
    assert get('/large')=={'ok':True,'id':a['id'],'bytes':262144}
    assert get('/handle-nested')['ok'] is True
    # External kill of an idle physical session; no application query replay.
    last=get('/metadata')['id']
    subprocess.run(['docker','exec','tensekai-fixture-mysql','mysql','-uroot','-ptensekai-runtime-ci-root-only','-e',f'KILL CONNECTION {last}'],check=True)
    # KILL is acknowledged on the admin connection; wait briefly for the
    # idle socket EOF to arrive. A future failure is still not replayed.
    time.sleep(.1)
    assert get('/metadata')['id']!=last
def stress(get):
    with concurrent.futures.ThreadPoolExecutor(max_workers=24) as ex:
        rows=list(ex.map(lambda i:get('/stress?token='+str(i)),range(800)))
    assert len({r['id'] for r in rows})<=4 and all(r['token']==str(i) for i,r in enumerate(rows))
run(1,isolation)
run(4,stress)
print('MYSQL_HANDLE_SECURITY_GATE_OK statement/temp/lock/rollback/charset/auth/nested/dead-backend/concurrent/drain',flush=True)
