#!/usr/bin/env python3
"""Disposable databases only; two actual isolated satellites, stock PHP PDO."""
import base64,concurrent.futures,http.client,json,os,pathlib,re,shutil,signal,socket,subprocess,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
BIN=ROOT/'target/release/tensekai-runtime'
MASTER=ROOT/'target/master/release/tensekai-kami'
assert os.geteuid()==0
MYSQL='tensekai-db-mysql';PG='tensekai-db-postgres'
NAMES=('mp_a','mp_b','mp_c','mp_direct')
def command(args):
    result=subprocess.run(args,capture_output=True,text=True,timeout=30)
    if result.returncode:
        # Disposable fixture only; retain useful stderr without printing
        # command arguments or the fixture passwords.
        stderr=re.sub(r'fixture-[a-zA-Z0-9_-]+-only|fixture-root-only|tensekai-runtime-ci-test-only','[redacted]',result.stderr)
        raise RuntimeError(f'database fixture command failed (exit {result.returncode}): {stderr[:2000]}')
    return result.stdout.strip()
def mysql(sql):
    return command(['docker','exec','-e','MYSQL_PWD=fixture-root-only',MYSQL,'mysql','-uroot','-N','-e',sql])
def pg(sql):
    return command(['docker','exec','-e','PGPASSWORD=tensekai-runtime-ci-test-only',PG,'psql','-w','-h','127.0.0.1','-p','15432','-U','tensekai_ci','-d','postgres','-v','ON_ERROR_STOP=1','-Atc',sql])
def password(name):return 'fixture-'+name+'-only'
for name in NAMES:
    pw=password(name)
    mysql(f"CREATE DATABASE {name}; CREATE USER '{name}'@'%' IDENTIFIED WITH caching_sha2_password BY '{pw}'; GRANT ALL ON {name}.* TO '{name}'@'%'; CREATE TABLE {name}.private_probe (id INT);")
    pg(f"CREATE ROLE {name} LOGIN PASSWORD '{pw}'")
    pg(f"CREATE DATABASE {name} OWNER {name}")
    pg(f"REVOKE CONNECT ON DATABASE {name} FROM PUBLIC; GRANT CONNECT ON DATABASE {name} TO {name}")
# Canonicalize the public key before transporting it through execve/TOML.
# The disposable container's exported PEM may contain NUL padding; do not
# propagate that padding into the worker environment. Verify the DER instead
# of treating a mere BEGIN marker as proof of a valid RSA key.
raw_rsa=command(['docker','exec',MYSQL,'cat','/var/lib/mysql/public_key.pem'])
if '\x00' in raw_rsa:
    print('DB_FIXTURE_PUBLIC_KEY_NUL_PADDING',flush=True)
pem=raw_rsa.replace('\x00','').strip()
match=re.fullmatch(r'-----BEGIN PUBLIC KEY-----\s+([A-Za-z0-9+/=\s]+?)\s+-----END PUBLIC KEY-----',pem)
assert match,'unexpected fixture public-key encoding'
der=base64.b64decode(''.join(match.group(1).split()),validate=True)
parsed=subprocess.run(['openssl','rsa','-pubin','-inform','DER','-pubout'],input=der,capture_output=True,timeout=10)
assert parsed.returncode==0,'invalid fixture RSA public key'
rsa=parsed.stdout.decode('ascii').strip()+'\n'
assert '\x00' not in rsa and rsa.startswith('-----BEGIN PUBLIC KEY-----') and rsa.endswith('-----END PUBLIC KEY-----\n')
print('DB_FIXTURE_RSA_CANONICAL_OK',flush=True)
# Only the deliberately direct account is primed by a trusted local client;
# pooled accounts must still exercise cold authentication.
assert command(['docker','exec','-e','MYSQL_PWD='+password('mp_direct'),MYSQL,'mysql','--protocol=TCP','-h127.0.0.1','-P13306','--get-server-public-key','-ump_direct','mp_direct','-N','-e','SELECT 1'])=='1'
# No connection using pooled MySQL fixture accounts before lazy checkout.
def sessions():
    m=int(mysql("SELECT COUNT(*) FROM information_schema.PROCESSLIST WHERE USER IN ('mp_a','mp_b','mp_c','mp_direct')"))
    p=int(pg("SELECT count(*) FROM pg_stat_activity WHERE usename IN ('mp_a','mp_b','mp_c','mp_direct')"))
    return m,p
def env_for(names):
    env={'TENSEKAI_DB_POOL_MAX_TOTAL':str(len(names)*2),'TENSEKAI_MYSQL_POOL_COUNT':str(len(names)),'TENSEKAI_PG_POOL_COUNT':str(len(names))}
    for i,name in enumerate(names,1):
        pw=password(name)
        m=f'TENSEKAI_MYSQL_POOL_{i}_';p=f'TENSEKAI_PG_POOL_{i}_'
        env.update({m+'NAME':'mysql_'+name,m+'MAX':'1',m+'IDLE_SECONDS':'5',m+'KEEPALIVE_SECONDS':'0',m+'UPSTREAM':'127.0.0.1:13306',m+'USER':name,m+'DB':name,m+'PASSWORD':pw,m+'RSA_PUBLIC_KEY':rsa,
            p+'NAME':'pg_'+name,p+'MAX':'1',p+'IDLE_SECONDS':'5',p+'KEEPALIVE_SECONDS':'0',p+'DSN':f'host=127.0.0.1 port=15432 dbname={name} user={name} password={pw} sslmode=disable connect_timeout=5'})
    for k,v in env.items():
        assert '\x00' not in k and '\x00' not in v,f'invalid fixture environment field {k}'
    return env
def quote(x):return json.dumps(str(x))
def wait(fn,seconds=25):
    end=time.monotonic()+seconds
    while time.monotonic()<end:
        try:
            value=fn()
            if value:return value
        except (OSError,http.client.HTTPException):pass
        time.sleep(.05)
    raise AssertionError('fixture readiness/condition timeout')
with socket.socket() as s:
    s.bind(('127.0.0.1',0));PORT=s.getsockname()[1]
with tempfile.TemporaryDirectory(prefix='tensekai-db-',dir='/var/lib') as td:
    base=pathlib.Path(td);base.chmod(0o755)
    runtime=base/'runtime';shutil.copyfile(BIN,runtime);runtime.chmod(0o755)
    ini=base/'php.ini';shutil.copyfile(ROOT/'php.ini',ini);ini.chmod(0o644)
    parent=pathlib.Path('/sys/fs/cgroup')/f'tensekai-db-{os.getpid()}';parent.mkdir()
    process=None
    try:
        (parent/'cgroup.subtree_control').write_text('+cpu +memory +pids')
        master=f'listen="127.0.0.1:{PORT}"\ntls=false\nisolate_users=true\nrestart_workers=true\ncgroup_parent={quote(parent)}\n[runtimes.php85]\nbinary={quote(runtime)}\nphp_version="8.5.13"\n'
        for host,uid,names in [('a.test',23321,('mp_a','mp_b')),('b.test',23322,('mp_c',))]:
            app=base/host;public=app/'public';public.mkdir(parents=True)
            script=public/'index.php'
            script.write_text("<?php\n$names=json_decode('"+json.dumps(names)+"',true);\n"+r'''
header('Content-Type: application/json');
function db($engine,$name,$wrong=false,$dbName=null){
    $schema=$dbName??$name;$pw=$wrong?'incorrect':'fixture-'.$name.'-only';
    $dsn=$engine==='mysql'?"mysql:host=127.0.0.1;port=13306;dbname=$schema;charset=utf8mb4":"pgsql:host=127.0.0.1;port=15432;dbname=$schema;sslmode=disable";
    return new PDO($dsn,$name,$pw,[PDO::ATTR_ERRMODE=>PDO::ERRMODE_EXCEPTION,PDO::ATTR_EMULATE_PREPARES=>false,PDO::ATTR_TIMEOUT=>5]);
}
function identity($p,$engine){
    $q=$engine==='mysql'?'SELECT CONNECTION_ID(), DATABASE(), SUBSTRING_INDEX(CURRENT_USER(),\'@\',1), @private_canary':"SELECT pg_backend_pid(), current_database(), current_user, current_setting('application_name')";
    $r=$p->query($q)->fetch(PDO::FETCH_NUM);
    return ['id'=>(int)$r[0],'db'=>$r[1],'user'=>$r[2],'clean'=>$engine==='mysql'?$r[3]===null:$r[3]!=='private_canary'];
}
function rejected($fn){try{$fn();return false;}catch(PDOException){return true;}}
$path=parse_url($_SERVER['REQUEST_URI'],PHP_URL_PATH);
if($path==='/ping'){echo json_encode(['pid'=>getmypid()]);return;}
if($path==='/bad'){
    $out=[];foreach(['mysql','pg'] as $e)foreach($names as $n)$out[$e.$n]=rejected(fn()=>db($e,$n,true));
    echo json_encode($out);return;
}
if($path==='/grant'){
    $n=$names[0];$other=$n==='mp_a'?'mp_b':'mp_a';
    $p=db('mysql',$n);
    $mysql=rejected(fn()=>$p->query("SELECT * FROM $other.private_probe"));
    $pg=rejected(fn()=>db('pg',$n,false,$other));
    echo json_encode(['mysql'=>$mysql,'pg'=>$pg]);return;
}
if($path==='/direct'){
    $m=db('mysql','mp_direct');$p=db('pg','mp_direct');
    echo json_encode(['mysql'=>identity($m,'mysql'),'pg'=>identity($p,'pg')]);return;
}
$out=[];$held=[];
foreach(['mysql','pg'] as $e)foreach($names as $n){
    $p=db($e,$n);$id=identity($p,$e);$out[$e.$n]=$id;$held[$e.$n]=$p;
    if($path==='/dirty'){
        if($e==='mysql')$p->exec("SET @private_canary='secret'");
        else $p->exec("SET application_name='private_canary'");
        $p->beginTransaction();
    }
}
if($path==='/saturate'){
    $n=$names[0];$start=microtime(true);
    $m=rejected(fn()=>db('mysql',$n));$pg=rejected(fn()=>db('pg',$n));
    echo json_encode(['mysql'=>$m,'pg'=>$pg,'seconds'=>microtime(true)-$start,'held'=>count($held)]);return;
}
echo json_encode($out);
''')
            for p in (app,public,script):os.chown(p,uid,uid)
            app.chmod(0o700);public.chmod(0o700);script.chmod(0o600)
            worker=base/(host+'.toml');worker.write_text(f'[server]\nlisten="127.0.0.1:{PORT}"\nphp_threads=4\nmax_inflight=32\nhosts=["{host}"]\n[application]\nroot={quote(app)}\n[php]\nini={quote(ini)}\n')
            os.chown(worker,0,uid);worker.chmod(0o640)
            marker=base/(host+'.marker');marker.write_text(worker.name+'\n');marker.chmod(0o600)
            master+=f'[[sites]]\nhosts=["{host}"]\nruntime_id="php85"\nconfig={quote(worker)}\nuid={uid}\ngid={uid}\n[sites.limits]\ncpu_millis=2000\nmemory_mib=1024\npids_max=128\n[sites.deploy]\nmarker={quote(marker)}\ngeneration_memory_mib=512\ngeneration_pids_max=64\n[sites.env]\n'
            master+=''.join(f'{k}={quote(v)}\n' for k,v in env_for(names).items())
        # Validate the generated TOML and exact string roundtrip locally.
        import tomllib
        parsed_master=tomllib.loads(master)
        assert parsed_master['sites'][0]['env']==env_for(('mp_a','mp_b'))
        assert parsed_master['sites'][1]['env']==env_for(('mp_c',))
        cfg=base/'master.toml';cfg.write_text(master);cfg.chmod(0o600)
        # Invalid aggregate, duplicate profile names and mixed legacy must
        # fail startup without making any physical database connections.
        worker=base/'a.test.toml'
        good=env_for(('mp_a','mp_b'))
        bads=[{**good,'TENSEKAI_DB_POOL_MAX_TOTAL':'3'},{**good,'TENSEKAI_MYSQL_POOL_2_NAME':good['TENSEKAI_MYSQL_POOL_1_NAME']},{**good,'TENSEKAI_NATIVE_MYSQL':'1'},{**good,'TENSEKAI_MYSQL_POOL_3_MAX':'1'},{**good,'TENSEKAI_MYSQL_POOL_2_USER':'mp_a','TENSEKAI_MYSQL_POOL_2_DB':'mp_a'}]
        labels=['aggregate','duplicate-name','legacy-mixed','unknown-index','duplicate-identity']
        for label,bad in zip(labels,bads,strict=True):
            r=subprocess.run([str(runtime),'--config',str(worker)],env=bad,cwd='/',capture_output=True,timeout=10)
            diagnostic=(r.stderr+r.stdout).decode(errors='replace')
            diagnostic=re.sub(r'fixture-[a-zA-Z0-9_-]+-only|fixture-root-only|tensekai-runtime-ci-test-only','[redacted]',diagnostic)
            assert r.returncode!=0 and b'listening' not in r.stdout,f'invalid database config accepted: {label}'
            assert 'invalid native database pool configuration' in diagnostic.lower(),f'unexpected startup failure for {label}: {diagnostic[-1500:]}'
            print(f'DB_FIXTURE_INVALID_CONFIG_CASE_OK {label}',flush=True)
        print('DB_FIXTURE_INVALID_CONFIG_OK',flush=True)
        log=base/'master.log'
        def get(host,path='/all'):
            c=http.client.HTTPConnection('127.0.0.1',PORT,timeout=22)
            try:
                c.request('GET',path,headers={'Host':host});r=c.getresponse();b=r.read()
                assert r.status==200,(host,path,r.status,b[:300]);return json.loads(b)
            finally:c.close()
        def clean(obj,names):
            assert len(obj)==len(names)*2,obj
            for e in ('mysql','pg'):
                for n in names:
                    row=obj[e+n];assert row['db']==n and row['user']==n and row['clean'] is True,row
        def ids(obj):return {k:v['id'] for k,v in obj.items()}
        with log.open('wb') as output:
            process=subprocess.Popen([str(MASTER),'--config',str(cfg)],cwd='/',stdout=output,stderr=subprocess.STDOUT)
            try:
                wait(lambda:get('a.test','/ping')['pid'] and get('b.test','/ping')['pid'])
                assert sessions()==(0,0),'pool created physical sockets before request'
                print('DB_MULTI_LAZY_OK',flush=True)
                a=get('a.test');b=get('b.test');clean(a,('mp_a','mp_b'));clean(b,('mp_c',))
                assert sessions()==(3,3),sessions()
                print('DB_MULTI_FIRST_LEASES_OK',flush=True)
                assert ids(get('a.test','/dirty'))==ids(a)
                fresh=get('a.test');clean(fresh,('mp_a','mp_b'));assert ids(fresh)==ids(a)
                assert ids(get('b.test'))==ids(b)
                assert all(get('a.test','/bad').values())
                assert get('a.test','/grant')=={'mysql':True,'pg':True}
                print('DB_MULTI_RESET_AUTH_GRANTS_OK',flush=True)
                d1=get('a.test','/direct');d2=get('a.test','/direct')
                for e in ('mysql','pg'):
                    assert d1[e]['db']==d2[e]['db']=='mp_direct'
                    assert d1[e]['id']!=d2[e]['id'],'unmatched stock profile was pooled'
                limited=get('a.test','/saturate')
                assert limited['mysql'] and limited['pg'] and limited['held']==4 and 6<=limited['seconds']<15,limited
                print('DB_MULTI_SATURATION_DIRECT_OK',flush=True)
                # No new requests needed to evict inactive sockets.
                wait(lambda:sessions()==(0,0),12)
                next_a=get('a.test');next_b=get('b.test')
                clean(next_a,('mp_a','mp_b'));clean(next_b,('mp_c',))
                assert all(v!=ids(a)[k] for k,v in ids(next_a).items())
                assert all(v!=ids(b)[k] for k,v in ids(next_b).items())
                print('DB_MULTI_IDLE_EVICTION_OK',flush=True)
                # Publish an identical site config as a new generation.
                previous=get('a.test','/ping')['pid'];other=get('b.test','/ping')['pid']
                revision=base/'a-next.toml';shutil.copyfile(worker,revision);os.chown(revision,0,23321);revision.chmod(0o640)
                tmp=base/'publish.tmp';tmp.write_text(revision.name+'\n');tmp.chmod(0o600);tmp.replace(base/'a.test.marker')
                wait(lambda:get('a.test','/ping')['pid']!=previous)
                after=get('a.test');clean(after,('mp_a','mp_b'))
                assert all(v!=ids(next_a)[k] for k,v in ids(after).items())
                assert get('b.test','/ping')['pid']==other
                clean(get('b.test'),('mp_c',))
                assert process.poll() is None
            except Exception:
                print(log.read_text(errors='replace'),flush=True);raise
            finally:
                if process.poll() is None:process.send_signal(signal.SIGTERM)
                try:process.wait(timeout=25)
                except subprocess.TimeoutExpired:process.kill();process.wait()
        assert process.returncode==0
        wait(lambda:sessions()==(0,0),10)
        data=log.read_text(errors='replace')
        assert len(re.findall(r'MYSQL_NATIVE_STATS .*drained=true',data))>=3,data
        assert len(re.findall(r'POSTGRES_LIBPQ_POOL_STATS .*drained=true',data))>=3,data
        assert re.search(r'MYSQL_NATIVE_PROFILE index=\d+ expired=[1-9]\d*',data),data
        assert re.search(r'POSTGRES_LIBPQ_POOL_EXPIRED [1-9]\d*',data),data
        print('SERVER_DB_MULTI_POOL_OK cold-auth, lazy, simultaneous MySQL/PG, direct fallback, auth, grant, reset, saturation, eviction, isolated generation deploy and drain',flush=True)
    finally:
        if process is not None and process.poll() is None:process.kill();process.wait()
        for path in sorted(parent.rglob('*'),key=lambda p:len(p.parts),reverse=True):
            if path.is_dir():
                try:path.rmdir()
                except OSError:pass
        parent.rmdir()
