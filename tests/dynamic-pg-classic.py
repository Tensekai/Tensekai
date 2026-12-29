#!/usr/bin/env python3
"""Classic-only paired experiment. Local synthetic DB, never production."""
import base64, concurrent.futures, json, os, pathlib, re, signal, socket, statistics, subprocess, sys, tempfile, time, urllib.request
assert os.environ.get('GITHUB_ACTIONS')=='true'
ROOT=pathlib.Path(__file__).resolve().parents[1]
BIN=ROOT/'target/release/tensekai-runtime'
PRISTINE=pathlib.Path(os.environ['PRISTINE_BIN'])
assert PRISTINE.is_file()
MODES=('static','dynamic','direct','pristine')
BENCH=pathlib.Path(os.environ['DRAINED_HTTP'])
OUT=pathlib.Path(sys.argv[1]).resolve();OUT.mkdir(parents=True,exist_ok=True)
PG='tensekai-dynamic-pg-classic'
def sql(code,database='postgres'):
    return subprocess.check_output(['docker','exec','-e','PGPASSWORD=fixture-root-only',PG,'psql','-w','-h','127.0.0.1','-p','15432','-U','tensekai_admin','-d',database,'-v','ON_ERROR_STOP=1','-Atq','-c',code],text=True,timeout=20).strip()
def user_password(name):
    return 'fixture-'+name+'-only'
for name in ('dyn_a','dyn_b'):
    sql(f"CREATE ROLE {name} LOGIN PASSWORD '{user_password(name)}'")
    sql(f"CREATE DATABASE {name} OWNER {name}")
    sql(f"REVOKE CONNECT ON DATABASE {name} FROM PUBLIC; GRANT CONNECT ON DATABASE {name} TO {name}")
    sql(f"SET ROLE {name}; CREATE TABLE probe (id int PRIMARY KEY); INSERT INTO probe VALUES(42);",name)
SCRIPT=r'''<?php
header('Content-Type: application/json');
$name=($_GET['account']??'a')==='b'?'dyn_b':'dyn_a';
$creds=require __DIR__.'/../credentials.php';
$password=$creds[$name];
if(($_GET['op']??'')==='bad')$password='fixture-invalid-only';
$db=($_GET['op']??'')==='other'?($name==='dyn_a'?'dyn_b':'dyn_a'):$name;
$host=getenv('FIXTURE_PG_HOST');
$port=$host==='tensekai-db.invalid'?5432:15432;
if(($_GET['op']??'')==='ping'){echo '{"ok":42}';return;}
try{
    $p=new PDO("pgsql:host=$host;port=$port;dbname=$db;sslmode=disable",$name,$password,[PDO::ATTR_ERRMODE=>PDO::ERRMODE_EXCEPTION,PDO::ATTR_EMULATE_PREPARES=>false,PDO::ATTR_TIMEOUT=>5]);
    $op=$_GET['op']??'bench';
    if($op==='bench'){
        $v=$p->query('SELECT id FROM probe WHERE id=42')->fetchColumn();
        echo json_encode(['ok'=>(int)$v]);return;
    }
    $row=$p->query("SELECT pg_backend_pid(), current_database(), current_user, current_setting('application_name')")->fetch(PDO::FETCH_NUM);
    if($op==='dirty'){$p->exec("SET application_name='fixture-dirty'");$p->beginTransaction();}
    echo json_encode(['id'=>(int)$row[0],'database'=>$row[1],'user'=>$row[2],'clean'=>$row[3]!=='fixture-dirty']);
}catch(PDOException $e){
    if(in_array($_GET['op']??'', ['bad','other'],true)){echo '{"denied":true}';return;}
    error_log("DB_FIXTURE_FAILURE SQLSTATE=".(string)$e->getCode());
    http_response_code(500);echo '{"database_error":true}';
}
'''
def port():
    with socket.socket() as s:s.bind(('127.0.0.1',0));return s.getsockname()[1]
def get(p,path='/index.php?op=state'):
    with urllib.request.urlopen(f'http://127.0.0.1:{p}{path}',timeout=15) as r:
        assert r.status==200
        return json.loads(r.read())
def wait(fn,seconds=20):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        try:
            x=fn()
            if x:return x
        except (OSError,urllib.error.HTTPError):pass
        time.sleep(.1)
    raise AssertionError('fixture condition timeout')
def config_env(mode):
    env=dict(os.environ,FIXTURE_PG_HOST='127.0.0.1')
    if mode=='dynamic':
        env.update(FIXTURE_PG_HOST='tensekai-db.invalid',TENSEKAI_EXPERIMENTAL_DYNAMIC_PG='1',
            TENSEKAI_DYNAMIC_PG_UPSTREAM_HOST='127.0.0.1',TENSEKAI_DYNAMIC_PG_UPSTREAM_PORT='15432',TENSEKAI_DYNAMIC_PG_MAX='8')
    if mode in ('static','pristine'):
        env.update(TENSEKAI_DB_POOL_MAX_TOTAL='8',TENSEKAI_PG_POOL_COUNT='1',
            TENSEKAI_PG_POOL_1_NAME='baseline',TENSEKAI_PG_POOL_1_MAX='8',
            TENSEKAI_PG_POOL_1_IDLE_SECONDS='60',TENSEKAI_PG_POOL_1_KEEPALIVE_SECONDS='0',
            TENSEKAI_PG_POOL_1_DSN='host=127.0.0.1 port=15432 dbname=dyn_a user=dyn_a password='+user_password('dyn_a')+' sslmode=disable connect_timeout=5')
    return env
def write_credentials(app, changed=False):
    p=app/'credentials.next'
    p.write_text("<?php return ['dyn_a'=>'"+('fixture-rotated-only' if changed else user_password('dyn_a'))+"','dyn_b'=>'"+user_password('dyn_b')+"'];")
    p.replace(app/'credentials.php')
def run(mode,label,fn):
    with tempfile.TemporaryDirectory(prefix='tensekai-dynamic-pg-classic-') as td:
        t=pathlib.Path(td);app=t/'app';(app/'htdocs').mkdir(parents=True)
        for entry in ('index.php','alternate.php'):(app/'htdocs'/entry).write_text(SCRIPT)
        write_credentials(app)
        p=port();cfg=t/'server.toml'
        cfg.write_text(f'[server]\nlisten="127.0.0.1:{p}"\nphp_threads=4\nmax_inflight=64\n[application]\nroot={json.dumps(str(app))}\npublic="htdocs"\n[php]\nini={json.dumps(str(ROOT/"php.ini"))}\nentrypoints=["/index.php","/alternate.php"]\n')
        cpus=','.join(str(x) for x in sorted(os.sched_getaffinity(0))[:2])
        log=OUT/(label+'.log')
        with log.open('wb') as out:
            proc=subprocess.Popen(['taskset','-c',cpus,str(PRISTINE if mode=='pristine' else BIN),'--config',str(cfg)],env=config_env(mode),stdout=out,stderr=subprocess.STDOUT)
            try:
                wait(lambda:get(p,'/index.php?op=ping')=={'ok':42})
                return fn(p,proc,app,log)
            except Exception:
                print(log.read_text(errors='replace')[-4000:],flush=True)
                raise
            finally:
                if proc.poll() is None:proc.send_signal(signal.SIGTERM)
                try:proc.wait(timeout=30)
                except subprocess.TimeoutExpired:proc.kill();proc.wait()
                assert proc.returncode==0,(label,proc.returncode,log.read_text(errors='replace')[-4000:])
                if label!='functional' and mode!='direct':
                    marker='PG_DYNAMIC_CLASSIC_STATS' if mode=='dynamic' else 'POSTGRES_LIBPQ_POOL_STATS'
                    evidence=[l for l in log.read_text(errors='replace').splitlines() if marker in l]
                    assert evidence and any(int(re.search(r'reused=(\d+)',l)[1])>0 and 'drained=true' in l for l in evidence),evidence
def check_identity(row,name):
    assert row['user']==row['database']==name and row['clean'] is True,row
def observer_epoch(log):
    # A new physical connection alone is not proof of a new generation:
    # the global budget can evict a warm connection before a deploy is seen.
    epochs=re.findall(r'TENSEKAI_PERSISTENT_GENERATION epoch=(\d+)',log.read_text(errors='replace'))
    return max([1]+[int(x) for x in epochs])
def functional(p,proc,app,log):
    assert sql("SELECT count(*) FROM pg_stat_activity WHERE usename IN ('dyn_a','dyn_b')")=='0'
    assert get(p,'/index.php?op=bad')=={'denied':True}
    assert sql("SELECT count(*) FROM pg_stat_activity WHERE usename IN ('dyn_a','dyn_b')")=='0'
    a=get(p);b=get(p,'/index.php?account=b&op=state')
    check_identity(a,'dyn_a');check_identity(b,'dyn_b');assert a['id']!=b['id']
    assert get(p,'/index.php?op=dirty')['id']==a['id']
    a2=get(p);check_identity(a2,'dyn_a');assert a2['id']==a['id']
    assert get(p,'/index.php?op=bad')=={'denied':True}
    assert get(p,'/index.php?op=other')=={'denied':True}
    alternate=get(p,'/alternate.php?op=state');check_identity(alternate,'dyn_a');assert alternate['id']!=a['id']
    assert get(p,'/alternate.php?op=state')['id']==alternate['id']
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
        rows=list(ex.map(lambda i:get(p,'/index.php?op=state&account='+('a' if i%2==0 else 'b')),range(128)))
    for i,row in enumerate(rows):
        check_identity(row,'dyn_a' if i%2==0 else 'dyn_b')
    assert int(sql("SELECT count(*) FROM pg_stat_activity WHERE usename IN ('dyn_a','dyn_b')"))<=8
    sql("ALTER ROLE dyn_a PASSWORD 'fixture-rotated-only'")
    epoch_before=observer_epoch(log)
    write_credentials(app,True)
    wait(lambda:observer_epoch(log)>epoch_before)
    def fresh():
        row=get(p)
        return row if row['id'] not in (a['id'],alternate['id']) else None
    new=wait(fresh);check_identity(new,'dyn_a')
    assert get(p,'/index.php?op=bad')=={'denied':True}
    # Explicitly verify the old fixture credentials may no longer log in
    # after the Observer saw the deployment change; avoid stale local cache.
    before=get(p,'/alternate.php?account=b&op=state')
    check_identity(before,'dyn_b')
    epoch_before=observer_epoch(log)
    write_credentials(app,False)
    wait(lambda:observer_epoch(log)>epoch_before)
    def stable_other():
        row=get(p,'/alternate.php?account=b&op=state')
        check_identity(row,'dyn_b')
        return row if row['id']!=before['id'] else None
    wait(stable_other)
    for _ in range(12):
        check_identity(get(p,'/index.php?account=b&op=state'),'dyn_b')
        try:
            get(p)
        except urllib.error.HTTPError as e:
            assert e.code==500
        else:
            raise AssertionError('rotated credential unexpectedly accepted')
    print('PG_DYNAMIC_CLASSIC_IDENTITY_RESET_ROTATION_OK',flush=True)
try:
    run('dynamic','functional',functional)
finally:
    sql("ALTER ROLE dyn_a PASSWORD '"+user_password('dyn_a')+"'")
wait(lambda:sql("SELECT count(*) FROM pg_stat_activity WHERE usename IN ('dyn_a','dyn_b')")=='0')
def benchmark(p,proc,app,log):
    url=f'http://127.0.0.1:{p}/index.php?op=bench'
    def sample(seconds):
        out=subprocess.check_output([str(BENCH),url,'GET','{"ok":42}','16',str(seconds)],text=True,timeout=seconds+20)
        row={k:int(v) for k,v in re.findall(r'(\w+)=(\d+)',out)}
        assert row['requests']==row['checked'] and row['bad']==0 and row['requests']>0,row
        row['rps']=row['requests']*1e6/row['duration_us']
        row['pss_kib']=int(next(l for l in pathlib.Path(f'/proc/{proc.pid}/smaps_rollup').read_text().splitlines() if l.startswith('Pss:')).split()[1])
        return row
    sample(3)
    return sample(8)
rows=[]
for delay in (0,5000):
    try:
        if delay:subprocess.check_call(['bash',str(ROOT/'scripts/probe-db-delay.sh'),'apply','postgres',str(delay)])
        for trial in range(8):
            # Every mode occupies each position twice, with reverse order
            # on the second set for thermal and temporal drift control.
            order=MODES if trial<4 else tuple(reversed(MODES))
            shift=trial%4
            order=order[shift:]+order[:shift]
            for mode in order:
                row=run(mode,f'delay-{delay}-{trial}-{mode}',benchmark)
                row.update(delay_us=delay,trial=trial,mode=mode);rows.append(row)
                (OUT/'classic-pg-raw.json').write_text(json.dumps(rows,indent=2)+'\n')
                print('PG_CLASSIC_PAIRED',json.dumps(row),flush=True)
    finally:
        if delay:subprocess.check_call(['bash',str(ROOT/'scripts/probe-db-delay.sh'),'cleanup'])
summary={}
for delay in (0,5000):
    medians={mode:statistics.median(r['rps'] for r in rows if r['delay_us']==delay and r['mode']==mode) for mode in MODES}
    ratio=medians['dynamic']/medians['static']
    summary[str(delay)]={'median_rps':medians,'dynamic_vs_static':ratio,
                         'dynamic_vs_pristine':medians['dynamic']/medians['pristine'],
                         'static_vs_pristine':medians['static']/medians['pristine']}
(OUT/'classic-pg-summary.json').write_text(json.dumps(summary,indent=2)+'\n')
print('PG_CLASSIC_PAIRED_SUMMARY',json.dumps(summary),flush=True)
assert all(v[k]>=.99 for v in summary.values() for k in ('dynamic_vs_static','dynamic_vs_pristine','static_vs_pristine')),'automatic or opt-out pool exceeds 1% regression threshold; do not promote'
