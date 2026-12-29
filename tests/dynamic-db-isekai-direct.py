#!/usr/bin/env python3
"""Same-runner medians on the actual registered Isekai PHP Maseki runtime."""
import itertools,json,os,pathlib,re,shutil,signal,socket,statistics,subprocess as sp,sys,tempfile,time,urllib.request
assert os.environ.get('GITHUB_ACTIONS')=='true'
ROOT=pathlib.Path(__file__).resolve().parents[1]
candidate,adapter,out=map(lambda x:pathlib.Path(x).resolve(),sys.argv[1:4])
engine=sys.argv[4]
assert engine in ('mysql','postgres')
out.mkdir(parents=True,exist_ok=True)
bench=pathlib.Path(os.environ['DRAINED_HTTP'])
pem=sp.check_output(['docker','exec','tensekai-plain-mysql','cat','/var/lib/mysql/public_key.pem'],text=True).replace('\x00','').strip()
assert re.fullmatch(r'-----BEGIN PUBLIC KEY-----\s+[A-Za-z0-9+/=\s]+?\s*-----END PUBLIC KEY-----',pem)
FRONT=r'''<?php
declare(strict_types=1);
use Tensekai\Adapters\Php\Php;
use Tensekai\Adapters\Php\Request;
use Tensekai\Adapters\Php\Response;
require_once dirname(__DIR__).'/vendor/autoload.php';
$bootstrap=static function(){return (object)['count'=>0,'identity'=>null];};
$handler=static function($app,Request $r):Response{
    if($r->path()==='/ping')return Response::json(['ok'=>42]);
    if($r->path()==='/bench'){
        $engine=getenv('FIXTURE_ENGINE');$host=getenv('FIXTURE_DB_HOST');
        $opts=[PDO::ATTR_ERRMODE=>PDO::ERRMODE_EXCEPTION,PDO::ATTR_EMULATE_PREPARES=>false,PDO::ATTR_TIMEOUT=>5];
        $port=$host==='tensekai-db.invalid'?($engine==='mysql'?3306:5432):($engine==='mysql'?13306:15432);
        $driver=$engine==='mysql'?'mysql':'pgsql';
        $extra=$engine==='mysql'?'charset=utf8mb4':'sslmode=disable';
        $pdo=new PDO("$driver:host=$host;port=$port;dbname=tensekai_ci;$extra",'tensekai_ci','tensekai-runtime-ci-test-only',$opts);
        $value=(int)$pdo->query('SELECT id FROM dynamic_bench WHERE id=42')->fetchColumn();
        return Response::json(['ok'=>$value]);
    }
    return Response::text('not found',404);
};
if(Php::serve($bootstrap,$handler))return;
'''
sp.check_call(['docker','exec','-e','MYSQL_PWD=tensekai-runtime-ci-test-only','tensekai-plain-mysql','mysql','-utensekai_ci','tensekai_ci','-e','CREATE TABLE dynamic_bench (id int PRIMARY KEY); INSERT INTO dynamic_bench VALUES(42);'])
sp.check_call(['docker','exec','-e','PGPASSWORD=tensekai-runtime-ci-test-only','tensekai-plain-pg','psql','-w','-h127.0.0.1','-p15432','-Utensekai_ci','-dtensekai_ci','-v','ON_ERROR_STOP=1','-c','CREATE TABLE dynamic_bench (id int PRIMARY KEY); INSERT INTO dynamic_bench VALUES(42);'])
def env(mode):
    e={k:v for k,v in os.environ.items() if not k.startswith(('TENSEI_','TENSEKAI_'))}
    e.update(PHP_INI_SCAN_DIR='',USE_ZEND_ALLOC='1',FIXTURE_ENGINE=engine,FIXTURE_DB_HOST='127.0.0.1')
    mysql=engine in ('mysql','ping');pg=engine in ('postgres','ping')
    if mode=='automatic':
        e.update(TENSEKAI_CI_DYNAMIC_DB_ISEKAI='1',FIXTURE_DB_HOST='tensekai-db.invalid')
        if mysql:e.update(TENSEKAI_EXPERIMENTAL_DYNAMIC_MYSQL='1',TENSEKAI_DYNAMIC_MYSQL_UPSTREAM='127.0.0.1:13306',TENSEKAI_DYNAMIC_MYSQL_RSA_PUBLIC_KEY=pem,TENSEKAI_DYNAMIC_MYSQL_MAX='64')
        if pg:e.update(TENSEKAI_EXPERIMENTAL_DYNAMIC_PG='1',TENSEKAI_DYNAMIC_PG_UPSTREAM_HOST='127.0.0.1',TENSEKAI_DYNAMIC_PG_UPSTREAM_PORT='15432',TENSEKAI_DYNAMIC_PG_MAX='64')
    elif mode=='configured':
        e['TENSEKAI_DB_POOL_MAX_TOTAL']=str(64*(mysql+pg))
        if mysql:e.update(TENSEKAI_MYSQL_POOL_COUNT='1',TENSEKAI_MYSQL_POOL_1_NAME='pairedmysql',TENSEKAI_MYSQL_POOL_1_MAX='64',TENSEKAI_MYSQL_POOL_1_KEEPALIVE_SECONDS='0',TENSEKAI_MYSQL_POOL_1_UPSTREAM='127.0.0.1:13306',TENSEKAI_MYSQL_POOL_1_USER='tensekai_ci',TENSEKAI_MYSQL_POOL_1_DB='tensekai_ci',TENSEKAI_MYSQL_POOL_1_PASSWORD='tensekai-runtime-ci-test-only',TENSEKAI_MYSQL_POOL_1_RSA_PUBLIC_KEY=pem)
        if pg:e.update(TENSEKAI_PG_POOL_COUNT='1',TENSEKAI_PG_POOL_1_NAME='pairedpg',TENSEKAI_PG_POOL_1_MAX='64',TENSEKAI_PG_POOL_1_KEEPALIVE_SECONDS='0',TENSEKAI_PG_POOL_1_DSN='host=127.0.0.1 port=15432 dbname=tensekai_ci sslmode=disable connect_timeout=5 user=tensekai_ci password=tensekai-runtime-ci-test-only')
    return e
def port():
    with socket.socket() as s:s.bind(('127.0.0.1',0));return s.getsockname()[1]
def run(mode,label,delay,concurrency,template):
    with tempfile.TemporaryDirectory(prefix='tensekai-ise-paired-') as td:
        t=pathlib.Path(td);app=t/'app';shutil.copytree(template,app)
        (app/'public').mkdir();(app/'public/index.php').write_text(FRONT)
        (app/'Madosho').write_text('isekai=true\n')
        ini=t/'php.ini';ini.write_text('display_errors=0\nlog_errors=1\nvariables_order=GPCS\nopcache.enable=1\nopcache.enable_cli=1\nopcache.jit=tracing\nopcache.jit_buffer_size=64M\n')
        p=port();cfg=t/'server.toml'
        cfg.write_text(f'[server]\nlisten="127.0.0.1:{p}"\nphp_threads=2\nmax_inflight=128\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\npersistent=false\n')
        cpus=','.join(map(str,sorted(os.sched_getaffinity(0))[:2]))
        binary=candidate/'tensekai-runtime'
        logpath=out/(label+'.log')
        with logpath.open('wb') as log:
            proc=sp.Popen(['taskset','-c',cpus,str(binary),'--config',str(cfg)],env=env(mode),stdout=log,stderr=sp.STDOUT)
            try:
                for _ in range(600):
                    assert proc.poll() is None,proc.returncode
                    try:
                        with urllib.request.urlopen(f'http://127.0.0.1:{p}/ping',timeout=5) as r:
                            assert json.loads(r.read())=={'ok':42}
                            assert r.headers.get('x-tensei-world') is not None
                            break
                    except OSError:time.sleep(.2)
                else:raise RuntimeError('Isekai startup timeout')
                assert 'TENSEKAI_CORE_DEFAULT_ACTIVE source=registered-snapshot' in logpath.read_text()
                url=f'http://127.0.0.1:{p}/'+('ping' if engine=='ping' else 'bench')
                def sample(seconds):
                    outstr=sp.check_output([str(bench),url,'GET','{"ok":42}',str(concurrency),str(seconds)],text=True,timeout=seconds+30)
                    row={k:int(v) for k,v in re.findall(r'(\w+)=(\d+)',outstr)}
                    assert row['requests']==row['checked'] and row['bad']==0 and row['requests']>0,row
                    row['rps']=row['requests']*1e6/row['duration_us']
                    row['pss_kib']=int(next(l for l in pathlib.Path(f'/proc/{proc.pid}/smaps_rollup').read_text().splitlines() if l.startswith('Pss:')).split()[1])
                    return row
                sample(4)
                return sample(12)
            except Exception:
                print(logpath.read_text(errors='replace')[-12000:],flush=True)
                raise
            finally:
                if proc.poll() is None:proc.send_signal(signal.SIGTERM)
                try:proc.wait(timeout=60)
                except sp.TimeoutExpired:proc.kill();proc.wait()
                assert proc.returncode==0,(label,proc.returncode)
                evidence=logpath.read_text(errors='replace')
                assert 'ISEKAI_MEMORY_FAIL' not in evidence
                scheduler=[l for l in evidence.splitlines() if 'TENSEKAI_PROBE_SCHEDULER_DRAINED' in l or 'TENSEKAI_PROBE_DEMAND' in l]
                assert scheduler and any('admitted=' in l and 'abandoned=0' in l for l in scheduler),scheduler
                print('ISEKAI_DB_DIRECT_SCHEDULER',label,scheduler,flush=True)
                if mode!='direct':
                    marker=('MYSQL_DYNAMIC_CLASSIC_STATS' if mode=='automatic' else 'MYSQL_NATIVE_STATS') if engine=='mysql' else ('PG_DYNAMIC_CLASSIC_STATS' if mode=='automatic' else 'POSTGRES_LIBPQ_POOL_STATS')
                    lines=[l for l in evidence.splitlines() if marker in l]
                    assert lines and any(int(re.search(r'reused=(\d+)',l)[1])>0 and 'drained=true' in l for l in lines),lines
                    print('ISEKAI_DB_LEASE_EVIDENCE',label,lines,flush=True)
                    if engine=='postgres' and mode=='automatic':
                        resets=[l for l in evidence.splitlines() if 'PG_DYNAMIC_ASYNC_RESET' in l]
                        assert resets and any(int(re.search(r'submitted=(\d+)',l)[1])>0 and re.search(r'submitted=(\d+)',l)[1]==re.search(r'completed=(\d+)',l)[1] and 'pending=0 inflight=0 waiters=0' in l for l in resets),resets
                        print('ISEKAI_DB_ASYNC_RESET_EVIDENCE',label,resets,flush=True)
                    if engine=='mysql' and mode=='automatic':
                        resets=[l for l in evidence.splitlines() if 'MYSQL_DYNAMIC_ASYNC_RESET' in l]
                        assert resets and any(int(re.search(r'submitted=(\d+)',l)[1])>0 and re.search(r'submitted=(\d+)',l)[1]==re.search(r'completed=(\d+)',l)[1] and 'drained=true' in l for l in resets),resets
                        print('ISEKAI_DB_ASYNC_RESET_EVIDENCE',label,resets,flush=True)
modes=('direct','configured','automatic')
rows=[]
with tempfile.TemporaryDirectory(prefix='tensekai-ise-paired-vendor-') as tmp:
    template=pathlib.Path(tmp)
    (template/'composer.json').write_text(json.dumps({'name':'tensekai/ise-paired','require':{'tensekai/adapter-php':'dev-candidate'},'repositories':[{'type':'path','url':str(adapter),'options':{'symlink':False,'versions':{'tensekai/adapter-php':'dev-candidate'}}}]}))
    sp.check_call([str(candidate/'php-cli'),'-n',shutil.which('composer'),'--working-dir='+str(template),'install','--no-dev','--no-scripts','--no-interaction','--prefer-dist'])
    shutil.copy2(template/'composer.lock',out/'composer.lock')
    for delay in ((0,) if engine=='ping' else (0,5000)):
        try:
            if delay:sp.check_call(['bash',str(ROOT/'scripts/probe-db-delay.sh'),'apply',engine,str(delay)])
            for concurrency in (16,64):
                for trial,order in enumerate(itertools.permutations(modes)):
                    for mode in order:
                        row=run(mode,f'{engine}-{delay}-{concurrency}-{trial}-{mode}',delay,concurrency,template)
                        row.update(engine=engine,delay_us=delay,concurrency=concurrency,trial=trial,mode=mode);rows.append(row)
                        (out/'paired-raw.json').write_text(json.dumps(rows,indent=2)+'\n')
                        print('ISEKAI_DB_PAIRED',json.dumps(row),flush=True)
        finally:
            if delay:sp.check_call(['bash',str(ROOT/'scripts/probe-db-delay.sh'),'cleanup'])
summary={}
for delay,concurrency in sorted({(r['delay_us'],r['concurrency']) for r in rows}):
    median={mode:statistics.median(r['rps'] for r in rows if r['delay_us']==delay and r['concurrency']==concurrency and r['mode']==mode) for mode in modes}
    summary[f'{delay}-{concurrency}']={'median_rps':median,'automatic_vs_direct':median['automatic']/median['direct'],'automatic_vs_configured':median['automatic']/median['configured'],'configured_vs_direct':median['configured']/median['direct']}
(out/'paired-summary.json').write_text(json.dumps(summary,indent=2)+'\n')
print('ISEKAI_DB_PAIRED_SUMMARY',json.dumps(summary),flush=True)
assert all(v['automatic_vs_configured']>=.99 for v in summary.values()),'1% configured-to-automatic regression gate; do not promote'
# Direct is a reference to be reported, not an assumed winner or loser.
