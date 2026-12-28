#!/usr/bin/env python3
"""Standalone Classic dual-engine smoke and no-database performance gate."""
import base64, concurrent.futures, itertools, json, os, pathlib, re, signal, socket, statistics, subprocess, sys, tempfile, time, urllib.request
assert os.environ.get('GITHUB_ACTIONS')=='true'
ROOT=pathlib.Path(__file__).resolve().parents[1]
BIN=ROOT/'target/release/tensekai-runtime'
PRISTINE=pathlib.Path(os.environ['PRISTINE_BIN'])
BENCH=pathlib.Path(os.environ['DRAINED_HTTP'])
OUT=pathlib.Path(sys.argv[1]);OUT.mkdir(parents=True,exist_ok=True)
MYSQL='tensekai-dynamic-mysql-classic'
PG='tensekai-dynamic-pg-classic'
def mysql(sql):
    return subprocess.check_output(['docker','exec','-e','MYSQL_PWD=fixture-root-only',MYSQL,'mysql','-uroot','-N','-B','-e',sql],text=True,timeout=20).strip()
def pg(sql,db='postgres'):
    return subprocess.check_output(['docker','exec','-e','PGPASSWORD=fixture-root-only',PG,'psql','-w','-h','127.0.0.1','-p','15432','-U','tensekai_admin','-d',db,'-v','ON_ERROR_STOP=1','-Atq','-c',sql],text=True,timeout=20).strip()
for name,value in [('mixed_a',41),('mixed_b',42)]:
    password='fixture-'+name+'-only'
    mysql(f"CREATE DATABASE {name}; CREATE USER '{name}'@'%' IDENTIFIED WITH caching_sha2_password BY '{password}'; GRANT ALL ON {name}.* TO '{name}'@'%'; CREATE TABLE {name}.probe (id int PRIMARY KEY); INSERT INTO {name}.probe VALUES({value});")
    pg(f"CREATE ROLE {name} LOGIN PASSWORD '{password}'")
    pg(f"CREATE DATABASE {name} OWNER {name}")
    pg(f"REVOKE CONNECT ON DATABASE {name} FROM PUBLIC; GRANT CONNECT ON DATABASE {name} TO {name}")
    pg(f"SET ROLE {name}; CREATE TABLE probe (id int PRIMARY KEY); INSERT INTO probe VALUES({value});",name)
raw=subprocess.check_output(['docker','exec',MYSQL,'cat','/var/lib/mysql/public_key.pem']).decode().replace('\x00','').strip()
match=re.fullmatch(r'-----BEGIN PUBLIC KEY-----\s+([A-Za-z0-9+/=\s]+?)\s+-----END PUBLIC KEY-----',raw)
assert match
der=base64.b64decode(''.join(match.group(1).split()),validate=True)
rsa=subprocess.check_output(['openssl','rsa','-pubin','-inform','DER','-pubout'],input=der,stderr=subprocess.DEVNULL).decode()
SCRIPT=r'''<?php
header('Content-Type: application/json');
$name='__NAME__';
$password='fixture-'.$name.'-only';
$mysql=new PDO("mysql:host=tensekai-db.invalid;port=3306;dbname=$name;charset=utf8mb4",$name,$password,[PDO::ATTR_ERRMODE=>PDO::ERRMODE_EXCEPTION,PDO::ATTR_EMULATE_PREPARES=>false,PDO::ATTR_TIMEOUT=>5]);
$pg=new PDO("pgsql:host=tensekai-db.invalid;port=5432;dbname=$name;sslmode=disable",$name,$password,[PDO::ATTR_ERRMODE=>PDO::ERRMODE_EXCEPTION,PDO::ATTR_EMULATE_PREPARES=>false,PDO::ATTR_TIMEOUT=>5]);
$m=$mysql->query("SELECT id, DATABASE(), SUBSTRING_INDEX(CURRENT_USER(),'@',1), CONNECTION_ID() FROM probe")->fetch(PDO::FETCH_NUM);
$p=$pg->query("SELECT id, current_database(), current_user, pg_backend_pid() FROM probe")->fetch(PDO::FETCH_NUM);
echo json_encode(['mysql'=>[(int)$m[0],$m[1],$m[2],(int)$m[3]],'pg'=>[(int)$p[0],$p[1],$p[2],(int)$p[3]]]);
'''
def env(mode):
    e=dict(os.environ)
    if mode=='enabled':
        e.update(TENSEKAI_EXPERIMENTAL_DYNAMIC_MYSQL='1',TENSEKAI_DYNAMIC_MYSQL_UPSTREAM='127.0.0.1:13306',
            TENSEKAI_DYNAMIC_MYSQL_MAX='8',TENSEKAI_DYNAMIC_MYSQL_RSA_PUBLIC_KEY=rsa,TENSEKAI_NATIVE_BATCH_RESET='1',
            TENSEKAI_EXPERIMENTAL_DYNAMIC_PG='1',TENSEKAI_DYNAMIC_PG_UPSTREAM_HOST='127.0.0.1',
            TENSEKAI_DYNAMIC_PG_UPSTREAM_PORT='15432',TENSEKAI_DYNAMIC_PG_MAX='8')
    return e
def get(p,path):
    with urllib.request.urlopen(f'http://127.0.0.1:{p}{path}',timeout=15) as response:
        assert response.status==200
        return json.loads(response.read())
def run(mode,label,fn):
    with tempfile.TemporaryDirectory(prefix='tensekai-db-integrated-') as td:
        t=pathlib.Path(td);app=t/'app';(app/'htdocs').mkdir(parents=True)
        (app/'htdocs/index.php').write_text('<?php header("Content-Type: application/json");echo \'{"ok":42}\';')
        for n in ['mixed_a','mixed_b']:
            (app/f'htdocs/{n}.php').write_text(SCRIPT.replace('__NAME__',n))
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0));p=sock.getsockname()[1]
        cfg=t/'server.toml'
        cfg.write_text(f'[server]\nlisten="127.0.0.1:{p}"\nphp_threads=4\nmax_inflight=64\n[application]\nroot={json.dumps(str(app))}\npublic="htdocs"\n[php]\nini={json.dumps(str(ROOT/"php.ini"))}\nentrypoints=["/index.php","/mixed_a.php","/mixed_b.php"]\n')
        cpus=','.join(str(x) for x in sorted(os.sched_getaffinity(0))[:2])
        log=OUT/(label+'.log')
        with log.open('wb') as out:
            proc=subprocess.Popen(['taskset','-c',cpus,str(PRISTINE if mode=='pristine' else BIN),'--config',str(cfg)],env=env(mode),stdout=out,stderr=subprocess.STDOUT)
            try:
                for _ in range(150):
                    try:
                        if get(p,'/index.php')=={'ok':42}:break
                    except OSError:pass
                    if proc.poll() is not None:raise RuntimeError('runtime exited')
                    time.sleep(.1)
                else:raise RuntimeError('startup timeout')
                return fn(p,proc)
            except Exception:
                print(log.read_text(errors='replace')[-4000:],flush=True)
                raise
            finally:
                if proc.poll() is None:proc.send_signal(signal.SIGTERM)
                try:proc.wait(timeout=30)
                except subprocess.TimeoutExpired:proc.kill();proc.wait()
                assert proc.returncode==0,(label,proc.returncode)
                if label=='mixed':
                    lines=log.read_text(errors='replace').splitlines()
                    for marker in ['MYSQL_DYNAMIC_CLASSIC_STATS','PG_DYNAMIC_CLASSIC_STATS']:
                        evidence=[l for l in lines if marker in l]
                        assert evidence and any(int(re.search(r'reused=(\d+)',l)[1])>0 for l in evidence),evidence
def mixed(p,proc):
    for n,value in [('mixed_a',41),('mixed_b',42)]:
        a=get(p,f'/{n}.php');b=get(p,f'/{n}.php')
        assert a==b,(a,b)
        for key in ('mysql','pg'):assert a[key][:3]==[value,n,n],a
    with concurrent.futures.ThreadPoolExecutor(max_workers=16) as ex:
        rows=list(ex.map(lambda i:get(p,'/mixed_a.php' if i%2==0 else '/mixed_b.php'),range(256)))
    for i,row in enumerate(rows):
        n,v=('mixed_a',41) if i%2==0 else ('mixed_b',42)
        for key in ('mysql','pg'):assert row[key][:3]==[v,n,n],row
    assert int(mysql("SELECT COUNT(*) FROM information_schema.PROCESSLIST WHERE USER IN ('mixed_a','mixed_b')"))<=8
    assert int(pg("SELECT COUNT(*) FROM pg_stat_activity WHERE usename IN ('mixed_a','mixed_b')"))<=8
    print('CLASSIC_BOTH_ENGINES_OK',flush=True)
run('enabled','mixed',mixed)
def bench(p,proc):
    def sample(seconds):
        out=subprocess.check_output([str(BENCH),f'http://127.0.0.1:{p}/index.php','GET','{"ok":42}','16',str(seconds)],text=True,timeout=seconds+20)
        row={k:int(v) for k,v in re.findall(r'(\w+)=(\d+)',out)}
        assert row['requests']==row['checked'] and row['bad']==0 and row['requests']>0,row
        row['rps']=row['requests']*1e6/row['duration_us']
        row['pss_kib']=int(next(l for l in pathlib.Path(f'/proc/{proc.pid}/smaps_rollup').read_text().splitlines() if l.startswith('Pss:')).split()[1])
        return row
    sample(3)
    return sample(8)
modes=('pristine','disabled','enabled')
rows=[]
for trial,order in enumerate(itertools.permutations(modes)):
    for mode in order:
        r=run(mode,f'ping-{trial}-{mode}',bench)
        r.update(trial=trial,mode=mode);rows.append(r)
        (OUT/'ping-raw.json').write_text(json.dumps(rows,indent=2)+'\n')
        print('CLASSIC_PING_PAIRED',json.dumps(r),flush=True)
medians={mode:statistics.median(r['rps'] for r in rows if r['mode']==mode) for mode in modes}
summary={'median_rps':medians,'disabled_vs_pristine':medians['disabled']/medians['pristine'],'enabled_vs_pristine':medians['enabled']/medians['pristine']}
(OUT/'ping-summary.json').write_text(json.dumps(summary,indent=2)+'\n')
print('CLASSIC_PING_SUMMARY',json.dumps(summary),flush=True)
assert min(summary['disabled_vs_pristine'],summary['enabled_vs_pristine'])>=.99,'no-database regression exceeds 1%; do not promote'
