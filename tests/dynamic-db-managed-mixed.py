#!/usr/bin/env python3
"""Disposable real root-launched Kami satellites; no public listeners."""
import concurrent.futures, http.client, json, os, pathlib, re, shutil, signal, stat, subprocess as sp, sys, tempfile, time
runtime, kami, cli, adapter, out = map(lambda s: pathlib.Path(s).resolve(), sys.argv[1:6])
out.mkdir(parents=True, exist_ok=True)
assert os.geteuid() == 0
port=18397
pem=sp.check_output(['docker','exec','tensekai-plain-mysql','cat','/var/lib/mysql/public_key.pem'],text=True).replace('\x00','').strip()
assert re.fullmatch(r'-----BEGIN PUBLIC KEY-----\s+[A-Za-z0-9+/=\s]+?\s*-----END PUBLIC KEY-----',pem)
pem+='\n'
php=r"""<?php
header('Content-Type: application/json');
$opts=[PDO::ATTR_ERRMODE=>PDO::ERRMODE_EXCEPTION,PDO::ATTR_EMULATE_PREPARES=>false,PDO::ATTR_TIMEOUT=>5];
$pg=new PDO('pgsql:host=tensekai-db.invalid;port=5432;dbname=tensekai_ci;sslmode=disable','tensekai_ci','tensekai-runtime-ci-test-only',$opts);
$my=new PDO('mysql:host=tensekai-db.invalid;port=3306;dbname=tensekai_ci;charset=utf8mb4','tensekai_ci','tensekai-runtime-ci-test-only',$opts);
$p=$pg->query("SELECT pg_backend_pid(),current_database(),current_user,current_setting('tensekai.fixture',true)")->fetch(PDO::FETCH_NUM);
$m=$my->query("SELECT CONNECTION_ID(),DATABASE(),SUBSTRING_INDEX(CURRENT_USER(),'@',1),@tensekai_fixture")->fetch(PDO::FETCH_NUM);
if(($p[3]!==null&&$p[3]!==false&&$p[3]!=='')||$m[3]!==null){http_response_code(500);echo '{"leak":true}';return;}
$pg->query("SELECT set_config('tensekai.fixture','private',false)")->fetchColumn();
$my->exec("SET @tensekai_fixture='private'");
$pg->query("SELECT pg_sleep(0.05)")->fetchColumn();
$my->query("SELECT SLEEP(0.05)")->fetchColumn();
echo json_encode(['site'=>getenv('TENSEKAI_TEST_SITE'),'pid'=>getmypid(),'pg'=>[(int)$p[0],$p[1],$p[2]],'my'=>[(int)$m[0],$m[1],$m[2]]]);
"""
isekai_php=r"""<?php
declare(strict_types=1);
use Tensekai\Adapters\Php\Php;
use Tensekai\Adapters\Php\Request;
use Tensekai\Adapters\Php\Response;
require_once dirname(__DIR__).'/vendor/autoload.php';
$bootstrap=static function(){return (object)['counter'=>0];};
$handler=static function($app, Request $request):Response{
    if (++$app->counter!==1) return Response::json(['request_reset_failed'=>true],500);
    $opts=[PDO::ATTR_ERRMODE=>PDO::ERRMODE_EXCEPTION,PDO::ATTR_EMULATE_PREPARES=>false,PDO::ATTR_TIMEOUT=>5];
    $pg=new PDO('pgsql:host=tensekai-db.invalid;port=5432;dbname=tensekai_ci;sslmode=disable','tensekai_ci','tensekai-runtime-ci-test-only',$opts);
    $my=new PDO('mysql:host=tensekai-db.invalid;port=3306;dbname=tensekai_ci;charset=utf8mb4','tensekai_ci','tensekai-runtime-ci-test-only',$opts);
    try{
        $p=$pg->query("SELECT pg_backend_pid(),current_database(),current_user,current_setting('tensekai.fixture',true)")->fetch(PDO::FETCH_NUM);
        $m=$my->query("SELECT CONNECTION_ID(),DATABASE(),SUBSTRING_INDEX(CURRENT_USER(),'@',1),@tensekai_fixture")->fetch(PDO::FETCH_NUM);
        if(($p[3]!==null&&$p[3]!==false&&$p[3]!=='')||$m[3]!==null)return Response::json(['session_reset_failed'=>true],500);
        $pg->query("SELECT set_config('tensekai.fixture','private',false)")->fetchColumn();
        $my->exec("SET @tensekai_fixture='private'");
        $pg->query("SELECT pg_sleep(0.05)")->fetchColumn();
        $my->query("SELECT SLEEP(0.05)")->fetchColumn();
        return Response::json(['site'=>getenv('TENSEKAI_TEST_SITE'),'pid'=>getmypid(),'mode'=>'isekai','pg'=>[(int)$p[0],$p[1],$p[2]],'my'=>[(int)$m[0],$m[1],$m[2]]]);
    }finally{unset($pg,$my);}
};
if(Php::serve($bootstrap,$handler))return;
http_response_code(500);
"""
def write(path,data,gid=0,mode=0o644):
    path.write_text(data);os.chown(path,0,gid);path.chmod(mode)
def fetch(host):
    c=http.client.HTTPConnection('127.0.0.1',port,timeout=15)
    try:
        c.request('GET','/',headers={'Host':host})
        response=c.getresponse(); body=response.read()
        assert response.status==200,(host,response.status,body)
        d=json.loads(body)
        assert (d.get('mode')=='isekai')==(host=='two.test'),d
        assert (response.getheader('x-tensei-world') is not None)==(host=='two.test'),(host,response.getheaders())
        assert d['site']==host and d['pg'][1:]==['tensekai_ci','tensekai_ci'] and d['my'][1:]==['tensekai_ci','tensekai_ci'],d
        return d
    finally:c.close()
def protected_parent(path):
    # Hosted runner /opt may be owned/writable by runner. Never relax the
    # actual Kami root-owned-path rule just to make a fixture pass.
    for part in (path,*path.parents):
        st=part.lstat()
        if st.st_uid!=0 or not stat.S_ISDIR(st.st_mode) or st.st_mode&0o022 or not st.st_mode&0o001:
            return False
    return True
parents=[pathlib.Path(x) for x in ('/srv','/var/lib','/usr/local/share','/opt') if pathlib.Path(x).is_dir()]
parent=next((x for x in parents if protected_parent(x)),None)
assert parent is not None,[(str(x),oct(x.stat().st_mode),x.stat().st_uid) for x in parents]
print('MANAGED_MIXED_FIXTURE_PARENT',parent,flush=True)
with tempfile.TemporaryDirectory(prefix='tensekai-managed-ci-',dir=parent) as td:
    base=pathlib.Path(td);base.chmod(0o755)
    binary=base/'runtime';shutil.copy2(runtime,binary);binary.chmod(0o755)
    shutil.copy2(cli,base/'php-cli');(base/'php-cli').chmod(0o755)
    template=base/'template';template.mkdir()
    (template/'composer.json').write_text(json.dumps({'name':'tensekai/managed-mixed-qualification','require':{'tensekai/adapter-php':'dev-candidate'},'repositories':[{'type':'path','url':str(adapter),'options':{'symlink':False,'versions':{'tensekai/adapter-php':'dev-candidate'}}}]}))
    composer_env=dict(os.environ,COMPOSER_ALLOW_SUPERUSER='1',PHP_INI_SCAN_DIR='')
    sp.run([str(cli),'-n',shutil.which('composer'),'--working-dir='+str(template),'install','--no-dev','--no-interaction','--no-scripts','--prefer-dist'],check=True,timeout=120,env=composer_env)
    assert (template/'vendor/tensekai/adapter-php/src/Php.php').read_bytes()==(adapter/'src/Php.php').read_bytes()
    key=base/'mysql-public.pem';write(key,pem)
    text=f'listen="127.0.0.1:{port}"\nisolate_users=true\nrestart_workers=true\n[database_pools.mysql]\nupstream="127.0.0.1:13306"\nphysical_limit=4\nrsa_public_key={json.dumps(str(key))}\n[database_pools.postgres]\nupstream="127.0.0.1:15432"\nphysical_limit=4\n'
    for n,host in enumerate(('one.test','two.test')):
        uid=gid=27101+n
        app=base/host;app.mkdir();os.chown(app,uid,gid);app.chmod(0o750)
        pub=app/'public';pub.mkdir();os.chown(pub,uid,gid);pub.chmod(0o750)
        front=pub/'index.php';front.write_text(php if n==0 else isekai_php);os.chown(front,uid,gid);front.chmod(0o640)
        if n==1:
            shutil.copytree(template/'vendor',app/'vendor')
            shutil.copy2(template/'composer.json',app/'composer.json')
            shutil.copy2(template/'composer.lock',app/'composer.lock')
            (app/'Madosho').write_text('isekai=true\n')
            for q in [app/'Madosho',app/'composer.json',app/'composer.lock',*(app/'vendor').rglob('*')]:
                os.chown(q,uid,gid);q.chmod(0o750 if q.is_dir() else 0o640)
        ini=base/f'{host}.ini';write(ini,'display_errors=0\nlog_errors=1\n',gid,0o640)
        inflight=16 if n==0 else 128
        cfg=base/f'{host}.toml';write(cfg,f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=4\nmax_inflight={inflight}\nhosts=["{host}"]\n[application]\nroot={json.dumps(str(app))}\npublic="public"\n[php]\nini={json.dumps(str(ini))}\nentrypoints=["/index.php"]\n'+('[php.isekai]\ncount=32\nprewarm=32\nadaptive=false\n' if n==1 else ''),gid,0o640)
        text+=f'[[sites]]\nhosts=["{host}"]\nruntime={json.dumps(str(binary))}\nconfig={json.dumps(str(cfg))}\nuid={uid}\ngid={gid}\n[sites.database_limits]\nmysql=2\npostgres=2\n[sites.env]\nTENSEKAI_TEST_SITE="{host}"\n'
    config=base/'kamisho.toml';write(config,text,mode=0o600)
    invalid=base/'invalid.toml';write(invalid,text.replace('physical_limit=4','physical_limit=3',1),mode=0o600)
    bad=sp.run([str(kami),'--config',str(invalid)],capture_output=True,timeout=15)
    assert bad.returncode and b'database capacity reservation exceeds operator policy' in bad.stderr,bad.stderr
    override=base/'override.toml';write(override,text.replace('TENSEKAI_TEST_SITE="one.test"','TENSEKAI_TEST_SITE="one.test"\nTENSEKAI_MANAGED_DB="1"'),mode=0o600)
    bad=sp.run([str(kami),'--config',str(override)],capture_output=True,timeout=15)
    assert bad.returncode and b'invalid worker env key' in bad.stderr,bad.stderr
    log=out/'kami.log'
    with log.open('wb') as logfile:
        p=sp.Popen([str(kami),'--config',str(config)],stdout=logfile,stderr=sp.STDOUT)
        try:
            for _ in range(400):
                assert p.poll() is None,log.read_text()
                if 'TENSEKAI_MASTER_WORKERS_READY count=2' in log.read_text():break
                time.sleep(.05)
            else: raise AssertionError('Kami readiness timeout')
            assert 'TENSEKAI_CORE_DEFAULT_ACTIVE source=registered-snapshot owners=4 worlds=32' in log.read_text(),log.read_text()
            records={'one.test':[],'two.test':[]}
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
                for host,result in zip(['one.test','two.test']*16,pool.map(fetch,['one.test','two.test']*16)):
                    records[host].append(result)
            pids={host:{x['pid'] for x in rows} for host,rows in records.items()}
            assert all(len(ids)==1 for ids in pids.values()) and pids['one.test'].isdisjoint(pids['two.test']),pids
            evidence={}
            for engine in ('pg','my'):
                ids={host:{x[engine][0] for x in rows} for host,rows in records.items()}
                assert all(1<=len(values)<=2 for values in ids.values()),ids
                assert ids['one.test'].isdisjoint(ids['two.test']),ids
                evidence[engine]={host:sorted(values) for host,values in ids.items()}
            (out/'evidence.json').write_text(json.dumps({'responses':32,'worker_pids':{h:list(v) for h,v in pids.items()},'physical_connection_ids':evidence,'per_site_capacity':2,'global_capacity':4,'invalid_capacity_rejected':True,'env_override_rejected':True},indent=2))
            print('MANAGED_MIXED_DB_OK',json.dumps(evidence),flush=True)
        finally:
            if p.poll() is None:p.send_signal(signal.SIGTERM)
            try:p.wait(timeout=25)
            except sp.TimeoutExpired:p.kill();p.wait()
    assert p.returncode==0,log.read_text()
