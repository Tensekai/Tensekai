#!/usr/bin/env python3
"""Same-runner native framework patch qualification with real registered Maseki."""
import ast,http.client,json,os,pathlib,re,shutil,socket,statistics,subprocess as sp,sys,tempfile,time
from php_patch_legacy_ini import locked_ini
baseline,candidate,source,load,out=map(lambda x:pathlib.Path(x).resolve(),sys.argv[1:6])
framework,mode=sys.argv[6:8]
assert framework in ('laravel','symfony') and mode in ('classic','isekai')
assert os.environ.get('GITHUB_ACTIONS')=='true'
out.mkdir(parents=True,exist_ok=True)
def version(runtime):
    return sp.check_output([str(runtime/'php-cli'),'-n','-r','echo PHP_VERSION;'],text=True).strip()
old_version,new_version=version(baseline),version(candidate)
assert old_version.split('.')[:2]==new_version.split('.')[:2] and tuple(map(int,old_version.split('.')))<tuple(map(int,new_version.split('.')))
# Reuse the literal fronts already qualified by real native sessions. The AST
# reads static string constants only; it never executes the other test.
source_code=ast.parse(pathlib.Path('tests/stage14-native-session.py').read_text())
fronts=[ast.literal_eval(node.value) for node in ast.walk(source_code) if isinstance(node,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='FRONT' for t in node.targets)]
assert len(fronts)==2
front=next(x for x in fronts if ('Adapters\\Laravel\\Laravel::serve' in x if framework=='laravel' else 'Adapters\\Symfony\\Symfony::serve' in x))
ini=next(ast.literal_eval(node.value) for node in source_code.body if isinstance(node,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='INI' for t in node.targets))
# Only immutable, neutral fixture prewarming precedes registration; no timed
# route is replaced with a synthetic response.
env={k:v for k,v in os.environ.items() if not k.startswith(('TENSEI_','TENSEKAI_','OCTANE_','CAIRO_')) and k!='GITHUB_ACTIONS'}
env.update(APP_ENV='testing' if framework=='laravel' else 'prod',APP_DEBUG='false' if framework=='laravel' else '0',APP_KEY='base64:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=',SESSION_DRIVER='array',CACHE_STORE='array',LOG_CHANNEL='stderr',TENSEKAI_FIXTURE_DB='1',TENSEKAI_FIXTURE_DB_ENGINE='postgres',PHP_INI_SCAN_DIR='',USE_ZEND_ALLOC='1',TENSEKAI_FIXTURE_LOCAL_APP='0')
env.update(TENSEKAI_DB_POOL_MAX_TOTAL='64',TENSEKAI_PG_POOL_COUNT='1',TENSEKAI_PG_POOL_1_NAME='framework',
    TENSEKAI_PG_POOL_1_MAX='64',TENSEKAI_PG_POOL_1_KEEPALIVE_SECONDS='0',
    TENSEKAI_PG_POOL_1_DSN='host=127.0.0.1 port=15432 dbname=tensekai_ci sslmode=disable connect_timeout=5 user=tensekai_ci password=tensekai-runtime-ci-test-only')
cpus=sorted(os.sched_getaffinity(0));service=','.join(map(str,cpus[:min(4,len(cpus)-2)] if len(cpus)>=4 else cpus))
loadcpu=str(cpus[-2]) if len(cpus)>=4 else ','.join(map(str,cpus))
dbcpu=str(cpus[-1]) if len(cpus)>=4 else ','.join(map(str,cpus))
sp.run(['docker','update','--cpuset-cpus='+dbcpu,'tensekai-fixture-db'],check=True)
probe={'identity':None,'scope':None,'cookie':None,'header':None,'boot':None,'autoload':None} if framework=='laravel' else {'identity':None,'header':None,'cookie':None,'boot':None,'autoload':None}
cases=[('/probe?bench=1',json.dumps(probe,separators=(',',':'))),('/db/user','{"id":42,"name":"Author 42"}')]
rows=[]
for path,expected in cases:
    pair={'framework':framework,'mode':mode,'route':path,'baseline':[],'candidate':[]}
    for repetition in range(5):
        order=[('baseline',baseline),('candidate',candidate)]
        if repetition%2:order.reverse()
        for arm,runtime in order:
            with tempfile.TemporaryDirectory(prefix='php-framework-patch-',dir=os.environ['RUNNER_TEMP']) as tmp:
                root=pathlib.Path(tmp);app=root/'app';shutil.copytree(source,app)
                (app/'public/index.php').write_text(front)
                (app/'Madosho').write_text('isekai='+('true' if mode=='isekai' else 'false')+'\n')
                (app/'.tensekai-generation').unlink(missing_ok=True)
                inip=root/'php.ini';inip.write_text(locked_ini(runtime,version(runtime),ini))
                if framework=='laravel' and mode=='isekai':
                    # Package/service manifests are deploy-time metadata. The
                    # exact qualified fixture already prepares these before
                    # Observer starts; no controller dispatch or route caching.
                    neutral=r"""require 'vendor/autoload.php';
$app=require 'bootstrap/app.php';
$app->instance('request',\Illuminate\Http\Request::create('/'));
$app->make(\Illuminate\Contracts\Http\Kernel::class)->bootstrap();"""
                    sp.run([str(runtime/'php-cli'),'-c',str(inip),'-r',neutral],cwd=app,env=env,check=True,timeout=90)
                    assert all((app/'bootstrap/cache'/f).is_file() for f in ('packages.php','services.php'))
                    assert not list((app/'bootstrap/cache').glob('routes*.php'))
                with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
                cfg=root/'server.toml';cfg.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=4\nmax_inflight=128\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(inip))}\npersistent=false\n')
                data=out/f'{framework}-{mode}-{path.split("/")[-1].split("?")[0]}-{arm}-{repetition}.log'
                with data.open('wb') as log:
                    p=sp.Popen(['taskset','-c',service,str(runtime/'tensekai-runtime'),'--config',str(cfg)],cwd=app,env=env,stdout=log,stderr=sp.STDOUT)
                    try:
                        until=time.monotonic()+180
                        while True:
                            assert p.poll() is None and time.monotonic()<until,(arm,path,p.returncode)
                            try:
                                c=http.client.HTTPConnection('127.0.0.1',port,timeout=10)
                                c.request('GET',path);r=c.getresponse();body=r.read()
                                assert (r.status,body.decode())==(200,expected),(arm,path,r.status,body[:300])
                                assert (r.getheader('x-tensei-world') is not None)==(mode=='isekai'),(arm,mode,path)
                                c.close();break
                            except OSError:time.sleep(.15)
                        url=f'http://127.0.0.1:{port}{path}'
                        cmd=['taskset','-c',loadcpu,str(load),url,'GET',expected,'64']
                        warm=sp.check_output([*cmd,'3'],text=True,timeout=30)
                        assert re.search(r'bad=0\b',warm),warm
                        result=sp.check_output([*cmd,'10'],text=True,timeout=60)
                        values={k:int(v) for k,v in re.findall(r'(\w+)=(\d+)',result)}
                        assert values['bad']==0 and values['requests']==values['checked'] and values['requests']>0,result
                        values['rps']=values['requests']*1e6/values['duration_us'];pair[arm].append(values)
                    finally:
                        if p.poll() is None:p.terminate()
                        try:p.wait(timeout=45)
                        except sp.TimeoutExpired:p.kill();p.wait();raise
                if p.returncode!=0:print(data.read_text()[-12000:],flush=True)
                assert p.returncode==0 and 'zend_mm_heap corrupted' not in data.read_text() and 'ISEKAI_MEMORY_FAIL' not in data.read_text(),data
    pair['rps_ratio']=statistics.median(b['rps']/a['rps'] for a,b in zip(pair['baseline'],pair['candidate']))
    pair['p99_ratio']=statistics.median(b['p99_us']/max(1,a['p99_us']) for a,b in zip(pair['baseline'],pair['candidate']))
    pair['passed']=pair['rps_ratio']>=.99 and pair['p99_ratio']<=1.10
    print(json.dumps(pair),flush=True);rows.append(pair)
result={'baseline_php':old_version,'candidate_php':new_version,'framework':framework,'mode':mode,'service_cpus':service,'load_cpus':loadcpu,'db_cpus':dbcpu,'repetitions':5,'measurement_seconds':10,'cases':rows}
(out/'framework-patch-matched.json').write_text(json.dumps(result,indent=2))
assert len(rows)==2 and all(x['passed'] for x in rows),'Matched framework patch performance failed'
