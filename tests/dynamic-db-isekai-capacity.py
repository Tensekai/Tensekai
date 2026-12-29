#!/usr/bin/env python3
"""Actual Composer-installed PHP Maseki through the same Classic/Isekai executable."""
import concurrent.futures,http.client,json,os,pathlib,re,shutil,socket,subprocess as sp,sys,tempfile,time
runtime,adapter,out=map(lambda x:pathlib.Path(x).resolve(),sys.argv[1:4])
out.mkdir(parents=True,exist_ok=True)
version_id=int(sp.check_output([str(runtime/'php-cli'),'-n','-r','echo PHP_VERSION_ID;'],text=True))
assert 80100<=version_id<80700
opcache=runtime/'opcache.so'
assert opcache.is_file()==(version_id<80500)
env={k:v for k,v in os.environ.items() if not k.startswith(('TENSEI_','TENSEKAI_','TENSEKAI_','TENSEKAI_')) and k!='GITHUB_ACTIONS'}
env.update(PHP_INI_SCAN_DIR='',USE_ZEND_ALLOC='1')
pem=sp.check_output(['docker','exec','tensekai-plain-mysql','cat','/var/lib/mysql/public_key.pem'],text=True).replace('\x00','').strip()
assert re.fullmatch(r'-----BEGIN PUBLIC KEY-----\s+[A-Za-z0-9+/=\s]+?\s*-----END PUBLIC KEY-----',pem)
# These are the current checkpoint's internal environment keys. The upcoming
# nomenclature cleanup changes them separately, never the package API.
env.update(TENSEKAI_DB_POOL_MAX_TOTAL='64',TENSEKAI_PG_POOL_COUNT='1',TENSEKAI_PG_POOL_1_NAME='plainpg',
    TENSEKAI_PG_POOL_1_MAX='32',TENSEKAI_PG_POOL_1_KEEPALIVE_SECONDS='0',
    TENSEKAI_PG_POOL_1_DSN='host=127.0.0.1 port=15432 dbname=tensekai_ci sslmode=disable connect_timeout=5 user=tensekai_ci password=tensekai-runtime-ci-test-only',
    TENSEKAI_MYSQL_POOL_COUNT='1',TENSEKAI_MYSQL_POOL_1_NAME='plainmysql',TENSEKAI_MYSQL_POOL_1_MAX='32',
    TENSEKAI_MYSQL_POOL_1_KEEPALIVE_SECONDS='0',TENSEKAI_MYSQL_POOL_1_UPSTREAM='127.0.0.1:13306',
    TENSEKAI_MYSQL_POOL_1_USER='tensekai_ci',TENSEKAI_MYSQL_POOL_1_DB='tensekai_ci',
    TENSEKAI_MYSQL_POOL_1_PASSWORD='tensekai-runtime-ci-test-only',TENSEKAI_MYSQL_POOL_1_RSA_PUBLIC_KEY=pem)
assert os.environ.get('GITHUB_ACTIONS')=='true'
for key in list(env):
    if key.startswith(('TENSEKAI_MYSQL_POOL_','TENSEKAI_PG_POOL_')) or key=='TENSEKAI_DB_POOL_MAX_TOTAL':
        del env[key]
env.update(GITHUB_ACTIONS='true',TENSEKAI_CI_DYNAMIC_DB_ISEKAI='1',
    TENSEKAI_EXPERIMENTAL_DYNAMIC_MYSQL='1',TENSEKAI_DYNAMIC_MYSQL_UPSTREAM='127.0.0.1:13306',
    TENSEKAI_DYNAMIC_MYSQL_RSA_PUBLIC_KEY=pem,
    TENSEKAI_EXPERIMENTAL_DYNAMIC_PG='1',TENSEKAI_DYNAMIC_PG_UPSTREAM_HOST='127.0.0.1',
    TENSEKAI_DYNAMIC_PG_UPSTREAM_PORT='15432',TENSEKAI_DYNAMIC_PG_MAX='151')
def mysql_admin(sql):
    return sp.check_output(['docker','exec','-e','MYSQL_PWD=tensekai-runtime-ci-root-only','tensekai-plain-mysql','mysql','-uroot','-N','-B','-e',sql],text=True,timeout=20).strip()
def pg_admin(sql,db='postgres'):
    return sp.check_output(['docker','exec','-e','PGPASSWORD=tensekai-runtime-ci-test-only','tensekai-plain-pg','psql','-w','-h127.0.0.1','-p15432','-Utensekai_ci','-d',db,'-v','ON_ERROR_STOP=1','-Atq','-c',sql],text=True,timeout=20).strip()
for name,value in [('tenant_a',41),('tenant_b',42)]:
    password='fixture-'+name+'-only'
    mysql_admin(f"CREATE DATABASE {name}; CREATE USER '{name}'@'%' IDENTIFIED WITH caching_sha2_password BY '{password}'; GRANT ALL ON {name}.* TO '{name}'@'%'; CREATE TABLE {name}.private_data (value int PRIMARY KEY); INSERT INTO {name}.private_data VALUES({value});")
    pg_admin(f"CREATE ROLE {name} LOGIN PASSWORD '{password}'")
    pg_admin(f"CREATE DATABASE {name} OWNER {name}")
    pg_admin(f"REVOKE CONNECT ON DATABASE {name} FROM PUBLIC; GRANT CONNECT ON DATABASE {name} TO {name}")
    pg_admin(f"SET ROLE {name}; CREATE TABLE private_data(value int PRIMARY KEY); INSERT INTO private_data VALUES({value});",name)
mysql_admin("CREATE USER 'fixture_reader'@'%' IDENTIFIED WITH caching_sha2_password BY 'fixture-read-only'; GRANT SELECT ON tenant_a.private_data TO 'fixture_reader'@'%'")
pg_admin("CREATE ROLE fixture_reader LOGIN PASSWORD 'fixture-read-only'; GRANT CONNECT ON DATABASE tenant_a TO fixture_reader")
pg_admin("GRANT USAGE ON SCHEMA public TO fixture_reader; GRANT SELECT ON private_data TO fixture_reader", 'tenant_a')
def credentials(app,rotated=False):
    path=app/'tenant-credentials.next'
    a='fixture-rotated-a-only' if rotated else 'fixture-tenant_a-only'
    path.write_text("<?php return ['tenant_a'=>'"+a+"','tenant_b'=>'fixture-tenant_b-only'];")
    os.replace(path,app/'tenant-credentials.php')
def pss_kib(pid):
    return int(next(l for l in pathlib.Path(f'/proc/{pid}/smaps_rollup').read_text().splitlines() if l.startswith('Pss:')).split()[1])
FRONT=r"""<?php
declare(strict_types=1);
use Tensekai\Adapters\Php\Php;
use Tensekai\Adapters\Php\Request;
use Tensekai\Adapters\Php\Response;
require_once dirname(__DIR__).'/vendor/autoload.php';
$bootstrap=static function(){return (object)['count'=>0,'identity'=>null];};
$handler=static function($app,Request $r):Response{
    if($r->path()==='/probe')return Response::text('ok');
    if($r->path()==='/version')return Response::text('version-1');
    if($r->path()==='/state'){
        $prior=$app->identity;$priorGlobal=$GLOBALS['plain_private']??null;
        $app->identity=$r->header('x-identity');$GLOBALS['plain_private']=$app->identity;
        return Response::json(['previous'=>$prior,'previous_global'=>$priorGlobal,'count'=>++$app->count,'identity'=>$app->identity,'query'=>$r->query,'cookie'=>$r->cookies,'server'=>$_SERVER['REQUEST_METHOD']??null]);
    }
    if($r->path()==='/raw'){
        $one=file_get_contents('php://input');$two=file_get_contents('php://input');
        return Response::json(['body'=>$r->body,'same'=>$one===$two&&$one===$r->body,'form'=>$r->form,'request'=>$_REQUEST]);
    }
    if($r->path()==='/upload'){
        $file=$r->files['file']??null;
        if(!is_array($file)||!is_uploaded_file($file['tmp_name']))return Response::text('invalid upload',400);
        return Response::json(['name'=>$file['name'],'content'=>file_get_contents($file['tmp_name']),'field'=>$r->form['field']??null]);
    }
    if($r->path()==='/stream'||$r->path()==='/undeclared'){
        return Response::streamed(static function()use($r){
            echo "data: first\n\n";flush();
            if($r->path()==='/stream'){
                $pg=new PDO('pgsql:host=tensekai-db.invalid;port=5432;dbname=tensekai_ci;sslmode=disable','tensekai_ci','tensekai-runtime-ci-test-only',[PDO::ATTR_ERRMODE=>PDO::ERRMODE_EXCEPTION,PDO::ATTR_EMULATE_PREPARES=>false,PDO::ATTR_TIMEOUT=>5]);
                $pg->query('SELECT pg_sleep(0.25)')->fetchColumn();unset($pg);
            }
            echo "data: last\n\n";flush();
        },[['Content-Type','text/event-stream']]);
    }
    if($r->path()==='/tenant'){
        $name=$r->header('x-fixture-tenant')==='b'?'tenant_b':'tenant_a';
        $creds=require dirname(__DIR__).'/tenant-credentials.php';
        $password=$creds[$name];
        // Only the disposable CI fixture uses this deliberately old password.
        $old=$r->header('x-fixture-old')==='yes';
        if($old)$password='fixture-tenant_a-only';
        $opts=[PDO::ATTR_ERRMODE=>PDO::ERRMODE_EXCEPTION,PDO::ATTR_EMULATE_PREPARES=>false,PDO::ATTR_TIMEOUT=>5];
        $prior=$app->identity;$priorGlobal=$GLOBALS['tenant_private']??null;
        $app->identity=$name;$GLOBALS['tenant_private']=$name;
        try{
            if($old&&$r->header('x-fixture-engine')==='mysql'){
                $my=new PDO("mysql:host=tensekai-db.invalid;port=3306;dbname=$name;charset=utf8mb4",$name,$password,$opts);
                return Response::json(['denied'=>false]);
            }
            if($old&&$r->header('x-fixture-engine')==='postgres'){
                $pg=new PDO("pgsql:host=tensekai-db.invalid;port=5432;dbname=$name;sslmode=disable",$name,$password,$opts);
                return Response::json(['denied'=>false]);
            }
            $pg=new PDO("pgsql:host=tensekai-db.invalid;port=5432;dbname=$name;sslmode=disable",$name,$password,$opts);
            $my=new PDO("mysql:host=tensekai-db.invalid;port=3306;dbname=$name;charset=utf8mb4",$name,$password,$opts);
            $p=$pg->query("SELECT value,current_database(),current_user,current_setting('tensekai.tenant_nonce',true) FROM private_data")->fetch(PDO::FETCH_NUM);
            $m=$my->query("SELECT value,DATABASE(),SUBSTRING_INDEX(CURRENT_USER(),'@',1),@tensekai_tenant_nonce FROM private_data")->fetch(PDO::FETCH_NUM);
            if(($p[3]!==null&&$p[3]!==false&&$p[3]!=='')||$m[3]!==null)throw new RuntimeException('Connection state leaked');
            $pg->query("SELECT set_config('tensekai.tenant_nonce','fixture-private',false)")->fetchColumn();
            $my->exec("SET @tensekai_tenant_nonce='fixture-private'");
            return Response::json(['pg'=>[(int)$p[0],$p[1],$p[2]],'mysql'=>[(int)$m[0],$m[1],$m[2]],'previous'=>$prior,'previous_global'=>$priorGlobal]);
        }catch(PDOException $e){
            if($old)return Response::json(['denied'=>true]);
            error_log('TENANT_FIXTURE_SQLSTATE='.(string)$e->getCode());
            return Response::json(['database_error'=>true],500);
        }finally{unset($pg,$my);}
    }
    if($r->path()==='/readonly'){
        $engine=$r->header('x-fixture-engine');
        $direct=$r->header('x-fixture-direct')==='yes';
        $host=$direct?'127.0.0.1':'tensekai-db.invalid';
        $port=$engine==='mysql'?($direct?13306:3306):($direct?15432:5432);
        $driver=$engine==='mysql'?'mysql':'pgsql';
        $extra=$engine==='mysql'?'charset=utf8mb4':'sslmode=disable';
        $pdo=new PDO("$driver:host=$host;port=$port;dbname=tenant_a;$extra",'fixture_reader','fixture-read-only',[PDO::ATTR_ERRMODE=>PDO::ERRMODE_EXCEPTION,PDO::ATTR_EMULATE_PREPARES=>false,PDO::ATTR_TIMEOUT=>5]);
        $value=(int)$pdo->query('SELECT value FROM private_data')->fetchColumn();
        $pdo->beginTransaction();
        $denied=false;
        try{$pdo->exec('INSERT INTO private_data VALUES(99)');}
        catch(PDOException $e){$denied=(string)$e->getCode()===($engine==='mysql'?'42000':'42501');}
        finally{if($pdo->inTransaction())$pdo->rollBack();unset($pdo);}
        return Response::json(['value'=>$value,'denied'=>$denied]);
    }
    if($r->path()==='/sql'){
        $opts=[PDO::ATTR_ERRMODE=>PDO::ERRMODE_EXCEPTION,PDO::ATTR_EMULATE_PREPARES=>false,PDO::ATTR_TIMEOUT=>5];
        $pg=new PDO('pgsql:host=tensekai-db.invalid;port=5432;dbname=tensekai_ci;sslmode=disable','tensekai_ci','tensekai-runtime-ci-test-only',$opts);
        $my=new PDO('mysql:host=tensekai-db.invalid;port=3306;dbname=tensekai_ci;charset=utf8mb4','tensekai_ci','tensekai-runtime-ci-test-only',$opts);
        try{
            $old=$pg->query("SELECT current_setting('tensekai.plain_nonce',true)")->fetchColumn();
            if(($old!==null&&$old!==false&&$old!=='')||$my->query('SELECT @tensekai_plain_nonce')->fetchColumn()!==null)throw new RuntimeException('Connection state leaked');
            $pg->query("SELECT set_config('tensekai.plain_nonce','private',false)")->fetchColumn();
            $my->exec("SET @tensekai_plain_nonce='private'");
            $a=(int)$pg->query('SELECT 42 FROM pg_sleep(0.20)')->fetchColumn();
            $b=(int)$my->query('SELECT 42+SLEEP(0.20)')->fetchColumn();
            return Response::json(['pg'=>$a,'mysql'=>$b]);
        }finally{unset($pg,$my);}
    }
    return Response::text('not found',404);
};
if(Php::serve($bootstrap,$handler))return;
"""
def port():
    with socket.socket() as s:s.bind(('127.0.0.1',0));return s.getsockname()[1]
def call(p,path,method='GET',body=None,headers=None):
    c=http.client.HTTPConnection('127.0.0.1',p,timeout=15)
    try:
        c.request(method,path,body=body,headers={'Connection':'close',**(headers or {})})
        r=c.getresponse();return r.status,r.read(),{k.lower():v for k,v in r.getheaders()}
    finally:c.close()
def wait(p,path,expected,proc):
    deadline=time.monotonic()+120
    while time.monotonic()<deadline:
        assert proc.poll() is None,proc.returncode
        try:
            st,b,h=call(p,path)
            if st==200 and b==expected:return h
        except (OSError,http.client.HTTPException):pass
        time.sleep(.15)
    raise AssertionError(('readiness',path,expected))
with tempfile.TemporaryDirectory(prefix='tensekai-php-maseki-',dir=os.environ['RUNNER_TEMP']) as tmp:
    root=pathlib.Path(tmp);template=root/'template';template.mkdir()
    (template/'composer.json').write_text(json.dumps({'name':'tensekai/plain-qualification','require':{'tensekai/adapter-php':'dev-candidate'},
       'repositories':[{'type':'path','url':str(adapter),'options':{'symlink':False,'versions':{'tensekai/adapter-php':'dev-candidate'}}}]}))
    sp.run([str(runtime/'php-cli'),'-n',shutil.which('composer'),'--working-dir='+str(template),'install','--no-dev','--no-interaction','--no-scripts','--prefer-dist'],check=True,timeout=120)
    sp.run([str(runtime/'php-cli'),'-n',shutil.which('composer'),'--working-dir='+str(template),'check-platform-reqs','--no-dev'],check=True,timeout=120)
    shutil.copy2(template/'composer.lock',out/'composer.lock')
    installed=json.loads((template/'vendor/composer/installed.json').read_text())
    assert any(x['name']=='tensekai/adapter-php' and x.get('extra',{}).get('tensekai',{}).get('snapshot-abi')==1 for x in installed['packages'])
    assert (template/'vendor/tensekai/adapter-php/src/Php.php').read_bytes()==(adapter/'src/Php.php').read_bytes()
    for mode in ('isekai',):
        app=root/mode;shutil.copytree(template,app);(app/'public').mkdir()
        front=app/'public/index.php';front.write_text(FRONT)
        credentials(app)
        (app/'Madosho').write_text('isekai='+('true\nstreaming_routes=["/stream"]\n' if mode=='isekai' else 'false\n'))
        ini=root/(mode+'.ini');ini.write_text('display_errors=0\nlog_errors=1\nvariables_order=GPCS\nrequest_order=GP\nopcache.enable=1\nopcache.enable_cli=1\nopcache.jit=tracing\nopcache.jit_buffer_size=64M\n')
        if opcache.is_file():ini.write_text('zend_extension='+json.dumps(str(opcache))+'\n'+ini.read_text())
        p=port();cfg=out/(mode+'.toml')
        cfg.write_text(f'[server]\nlisten="127.0.0.1:{p}"\nphp_threads=4\nmax_inflight=128\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\npersistent=false\n')
        logpath=out/(mode+'.log')
        with logpath.open('wb') as log:
            proc=sp.Popen([str(runtime/'tensekai-runtime'),'--config',str(cfg)],env=env,stdout=log,stderr=sp.STDOUT)
            try:
                h=wait(p,'/probe',b'ok',proc)
                assert ('x-tensei-world' in h)==(mode=='isekai'),h
                worlds=set()
                for n in range(48):
                    identity='private-'+str(n) if n%2==0 else None
                    st,b,h=call(p,'/state?q=1',headers={'X-Identity':identity,'Cookie':'fixture=secret'} if identity else {})
                    d=json.loads(b);assert st==200 and d=={'previous':None,'previous_global':None,'count':1,'identity':identity,'query':{'q':'1'},'cookie':{'fixture':'secret'} if identity else [],'server':'GET'},d
                    if mode=='isekai':worlds.add(h['x-tensei-world'])
                if mode=='isekai':assert worlds and len(worlds)<48
                st,b,h=call(p,'/raw?a=g','POST','a=p&b=2',{'Content-Type':'application/x-www-form-urlencoded','Cookie':'excluded=yes'})
                d=json.loads(b);assert st==200 and d=={'body':'a=p&b=2','same':True,'form':{'a':'p','b':'2'},'request':{'a':'p','b':'2'}},d
                boundary='tensekai-test-boundary'
                multipart=(f'--{boundary}\r\nContent-Disposition: form-data; name="field"\r\n\r\nvalue\r\n--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="plain.txt"\r\nContent-Type: text/plain\r\n\r\nplain-body\r\n--{boundary}--\r\n').encode()
                st,b,h=call(p,'/upload','POST',multipart,{'Content-Type':'multipart/form-data; boundary='+boundary})
                if mode=='isekai' and version_id<80400:
                    assert st==501,(st,b) # Documented native multipart parser unavailable before PHP 8.4.
                else:
                    assert st==200 and json.loads(b)=={'name':'plain.txt','content':'plain-body','field':'value'},(st,b)
                st,b,h=call(p,'/stream');assert st==200 and b==b'data: first\n\ndata: last\n\n',(st,b)
                st,b,h=call(p,'/undeclared',headers={'X-Tensekai-Streaming':'true'})
                assert ((st==501 and b'data:' not in b) if mode=='isekai' else (st==200 and b.startswith(b'data: first'))),(st,b)
                def sql(_):
                    st,b,h=call(p,'/sql')
                    assert st==200 and json.loads(b)=={'pg':42,'mysql':42},(st,b)
                if mode=='isekai':
                    with concurrent.futures.ThreadPoolExecutor(max_workers=96) as pool:list(pool.map(sql,range(288)))
                    mysql_count=int(mysql_admin("SELECT COUNT(*) FROM information_schema.PROCESSLIST WHERE USER='tensekai_ci'"))
                    pg_count=int(pg_admin("SELECT COUNT(*) FROM pg_stat_activity WHERE usename='tensekai_ci' AND pid<>pg_backend_pid()"))
                    print('ISEKAI_DYNAMIC_CAPACITY',json.dumps({'mysql':mysql_count,'postgres':pg_count,'limit':151}),flush=True)
                    assert 64<mysql_count<=151 and 64<pg_count<=151,(mysql_count,pg_count)
                else:
                    for n in range(4):sql(n)
                for engine in ('mysql','postgres'):
                    for direct in ('yes','no'):
                        for _ in range(4):
                            st,b,_=call(p,'/readonly',headers={'X-Fixture-Engine':engine,'X-Fixture-Direct':direct})
                            assert st==200 and json.loads(b)=={'value':41,'denied':True},(engine,direct,st,b)
                print('ISEKAI_DYNAMIC_READONLY_OK',flush=True)
                def tenant(i):
                    name,value,letter=('tenant_a',41,'a') if i%2==0 else ('tenant_b',42,'b')
                    st,b,h=call(p,'/tenant',headers={'X-Fixture-Tenant':letter})
                    expected={'pg':[value,name,name],'mysql':[value,name,name],'previous':None,'previous_global':None}
                    assert st==200 and json.loads(b)==expected,(st,b,expected)
                    assert 'x-tensei-world' in h
                with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
                    list(pool.map(tenant,range(512)))
                    plateau=[]
                    for batch in range(3):
                        list(pool.map(tenant,range(2048)))
                        time.sleep(.2)
                        plateau.append(pss_kib(proc.pid))
                print('ISEKAI_TENANT_MEMORY',json.dumps({'responses':6656,'pss_kib':plateau}),flush=True)
                # Warm allocator/pool pages may vary; reject sustained growth
                # above 16 MiB over the backed-to-back measured windows.
                assert plateau[-1]-plateau[0]<=16*1024,plateau
                assert int(mysql_admin("SELECT COUNT(*) FROM information_schema.PROCESSLIST WHERE USER IN ('tenant_a','tenant_b','tensekai_ci','fixture_reader')"))<=151
                assert int(pg_admin("SELECT COUNT(*) FROM pg_stat_activity WHERE usename IN ('tenant_a','tenant_b','tensekai_ci','fixture_reader') AND pid<>pg_backend_pid()"))<=151
                assert call(p,'/probe')[:2]==(200,b'ok')
                if mode=='isekai':
                    assert call(p,'/version')[:2]==(200,b'version-1')
                    mysql_admin("ALTER USER 'tenant_a'@'%' IDENTIFIED WITH caching_sha2_password BY 'fixture-rotated-a-only'")
                    pg_admin("ALTER ROLE tenant_a PASSWORD 'fixture-rotated-a-only'")
                    credentials(app,True)
                    temp=app/'public/index.php.next';temp.write_text(FRONT.replace('version-1','version-2'));os.replace(temp,front)
                    wait(p,'/version',b'version-2',proc)
                    for n in range(12):
                        tenant(0);tenant(1)
                        for engine in ('mysql','postgres'):
                            st,b,_=call(p,'/tenant',headers={'X-Fixture-Tenant':'a','X-Fixture-Old':'yes','X-Fixture-Engine':engine})
                            assert st==200 and json.loads(b)=={'denied':True},(engine,st,b)
                    print('ISEKAI_TENANT_IDENTITY_ROTATION_OK',flush=True)
            finally:
                if proc.poll() is None:
                    proc.terminate()
                    try:proc.wait(timeout=60)
                    except sp.TimeoutExpired:proc.kill();proc.wait()
                print(logpath.read_text()[-30000:],flush=True)
            assert proc.returncode==0,proc.returncode
        evidence=logpath.read_text()
        if mode=='isekai':
            assert 'TENSEKAI_SNAPSHOT_DECLARED adapter=php' in evidence
            assert 'TENSEKAI_CORE_DEFAULT_ACTIVE source=registered-snapshot' in evidence
            assert 'MYSQL_DYNAMIC_CLASSIC_READY max=151' in evidence and 'PG_DYNAMIC_CLASSIC_READY max=151' in evidence
            assert re.search(r'MYSQL_DYNAMIC_CLASSIC_STATS[^\n]*reused=[1-9]\d*',evidence)
            assert re.search(r'PG_DYNAMIC_CLASSIC_STATS[^\n]*reused=[1-9]\d*[^\n]*drained=true',evidence)
            assert 'TENSEKAI_SNAPSHOT_APP_DRAINED_REEXEC' in evidence
        assert 'ISEKAI_MEMORY_FAIL' not in evidence
        print('TENSEKAI_PHP_MASEKI_OK mode='+mode,flush=True)
