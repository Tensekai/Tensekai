#!/usr/bin/env python3
"""Same-runner comparisons of supported framework series on the exact same PGO runtime and adapter."""
import ast,http.client,json,os,pathlib,re,shutil,socket,statistics,subprocess as sp,sys,tempfile,time
runtime,adapter,out=map(lambda p:pathlib.Path(p).resolve(),sys.argv[1:4])
framework=sys.argv[4]
series_list=sys.argv[5].split()
repetitions=int(os.environ.get('TENSEKAI_FRAMEWORK_MATCHED_REPETITIONS','3'))
assert repetitions in (3,5)
loader=pathlib.Path(sys.argv[6]).resolve()
assert len(series_list)>=2 and len(set(series_list))==len(series_list) and all(re.fullmatch(r"\d+(?:\.\d+){0,2}",x) for x in series_list)
assert loader.is_file()
assert framework in ('laravel','symfony') and os.environ.get('GITHUB_ACTIONS')=='true'
out.mkdir(parents=True,exist_ok=True)
php=str(runtime/'php-cli')
version=sp.check_output([php,'-n','-r','echo PHP_VERSION;'],text=True).strip()
source=ast.parse(pathlib.Path('tests/stage14-native-session.py').read_text())
fronts=[ast.literal_eval(n.value) for n in ast.walk(source) if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='FRONT' for t in n.targets)]
front=next(x for x in fronts if ('Adapters\\Laravel\\Laravel::serve' in x if framework=='laravel' else 'Adapters\\Symfony\\Symfony::serve' in x))
ini_text=next(ast.literal_eval(n.value) for n in source.body if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id=='INI' for t in n.targets))
if (runtime/'opcache.so').is_file():ini_text='zend_extension='+json.dumps(str(runtime/'opcache.so'))+'\n'+ini_text
env={k:v for k,v in os.environ.items() if not k.startswith(('TENSEI_','TENSEKAI_','OCTANE_','CAIRO_')) and k!='GITHUB_ACTIONS'}
env.update(APP_ENV='testing' if framework=='laravel' else 'prod',APP_DEBUG='false' if framework=='laravel' else '0',APP_KEY='base64:AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=',SESSION_DRIVER='array',CACHE_STORE='array',LOG_CHANNEL='stderr',TENSEKAI_FIXTURE_DB='1',TENSEKAI_FIXTURE_DB_ENGINE='postgres',PHP_INI_SCAN_DIR='',USE_ZEND_ALLOC='1',TENSEKAI_FIXTURE_LOCAL_APP='0',TENSEKAI_DB_POOL_MAX_TOTAL='64',TENSEKAI_PG_POOL_COUNT='1',TENSEKAI_PG_POOL_1_NAME='framework',TENSEKAI_PG_POOL_1_MAX='64',TENSEKAI_PG_POOL_1_KEEPALIVE_SECONDS='0',TENSEKAI_PG_POOL_1_DSN='host=127.0.0.1 port=15432 dbname=tensekai_ci sslmode=disable connect_timeout=5 user=tensekai_ci password=tensekai-runtime-ci-test-only')
def prepare(root,label):
    exact=label if label.count('.')==2 else None
    series=('.'.join(label.split('.')[:1 if framework=='laravel' else 2]) if exact else label)
    evidence=out/label
    evidence.mkdir(exist_ok=True)
    name='tensekai/adapter-'+framework
    require={name:'dev-candidate'}
    if framework=='laravel':require['laravel/framework']=exact or series+'.*'
    else:
        for component in ('framework-bundle','http-foundation','http-kernel','routing','dependency-injection','console'):require['symfony/'+component]=series+'.*'
        require['doctrine/dbal']='^3.10 || ^4.3'
        if exact:require['symfony/framework-bundle']=exact
    deps=root/'deps';deps.mkdir(parents=True)
    (deps/'composer.json').write_text(json.dumps({'name':'tensekai/qualification-fixture','require':require,'repositories':[{'type':'path','url':str(adapter),'options':{'symlink':False,'versions':{name:'dev-candidate'}}}]}))
    composer=shutil.which('composer');assert composer
    for args in (['install','--no-dev','--no-interaction','--no-plugins','--no-scripts','--prefer-dist'],['check-platform-reqs','--no-dev']):
        sp.run([php,'-n',composer,'--working-dir='+str(deps),*args],check=True,timeout=180,env=env)
    shutil.copy2(deps/'composer.lock',evidence/'composer.lock')
    installed=json.loads((deps/'vendor/composer/installed.json').read_text())['packages']
    primary='laravel/framework' if framework=='laravel' else 'symfony/framework-bundle'
    chosen=next(x['version'].lstrip('v') for x in installed if x['name']==primary)
    if exact:assert chosen==exact,(chosen,exact)
    (evidence/'framework-version.txt').write_text(chosen+'\n')
    assert any(x['name']==name and x.get('extra',{}).get('tensekai',{}).get('snapshot-abi')==1 for x in installed)
    assert (deps/'vendor'/name/'src/SnapshotDispatcher.php').read_bytes()==(adapter/'src/SnapshotDispatcher.php').read_bytes()
    template=root/'template'
    sp.run([sys.executable,f'tests/{framework}_native_lifecycle.py','--vendor',str(deps/'vendor'),'--export-app',str(template),'--output',str(evidence),'--official-only','--framework-series',series],check=True,env=env)
    return template

cpus=sorted(os.sched_getaffinity(0))
service=','.join(map(str,cpus[:2] if len(cpus)>=4 else cpus))
client=str(cpus[-2]) if len(cpus)>=4 else service
db=str(cpus[-1]) if len(cpus)>=4 else service
sp.run(['docker','update','--cpuset-cpus='+db,'tensekai-fixture-db'],check=True)
expected_probe={'identity':None,'header':None,'cookie':None,'boot':None,'autoload':None}
if framework=='laravel':expected_probe['scope']=None
cases=[('/probe?bench=1',expected_probe),('/db/user',{'id':42,'name':'Author 42'})]
def pss(pid):
    for line in pathlib.Path(f'/proc/{pid}/smaps_rollup').read_text().splitlines():
        if line.startswith('Pss:'):return int(line.split()[1])
    raise RuntimeError('PSS unavailable')
def run_sample(root,template,series,mode,rep):
    app=root/'app'
    shutil.copytree(template,app)
    (app/'public/index.php').write_text(front)
    (app/'Madosho').write_text('isekai='+('true' if mode=='isekai' else 'false')+'\n')
    (app/'.tensekai-generation').unlink(missing_ok=True)
    ini=root/'php.ini';ini.write_text(ini_text)
    if framework=='laravel':
        neutral=r"""require 'vendor/autoload.php'; $app=require 'bootstrap/app.php'; $app->instance('request',\Illuminate\Http\Request::create('/')); $app->make(\Illuminate\Contracts\Http\Kernel::class)->bootstrap();"""
        sp.run([php,'-c',str(ini),'-r',neutral],cwd=app,env=env,check=True,timeout=90)
    with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
    config=root/'site.toml';config.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=1\nmax_inflight=128\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\npersistent=false\n')
    logfile=out/series/f'{mode}-{rep}.log'
    rows=[]
    with logfile.open('wb') as log:
        p=sp.Popen(['taskset','-c',service,str(runtime/'tensekai-runtime'),'--config',str(config)],cwd=app,env=env,stdout=log,stderr=sp.STDOUT)
        def fetch(path):
            c=http.client.HTTPConnection('127.0.0.1',port,timeout=15)
            try:
                c.request('GET',path);r=c.getresponse();raw=r.read()
                assert r.status==200,(series,mode,path,r.status,raw[:300])
                assert (r.getheader('x-tensei-world') is not None)==(mode=='isekai'),(series,mode,path,r.getheaders())
                return raw
            finally:c.close()
        try:
            end=time.monotonic()+180
            while True:
                assert p.poll() is None and time.monotonic()<end,(series,mode,p.returncode)
                try:fetch('/probe?bench=1');break
                except OSError:time.sleep(.15)
            jit=json.loads(fetch('/__jit'));assert jit['opcache'] and jit['jit']['enabled'] and jit['jit']['on'],jit
            order=cases if rep%2==0 else list(reversed(cases))
            for path,expected in order:
                raw=fetch(path);assert json.loads(raw)==expected,(series,mode,path,raw)
                target=root/'body.expected';target.write_bytes(raw)
                cmd=['taskset','-c',client,str(loader),'--expected-file',f'http://127.0.0.1:{port}{path}','GET',str(target),'32']
                for seconds in ('2','5'):
                    result=sp.check_output([*cmd,seconds],text=True,timeout=40)
                    values={k:int(v) for k,v in re.findall(r'(\w+)=(\d+)',result)}
                    assert values['bad']==0 and values['requests']==values['checked'] and values['requests']>0,result
                values['rps']=values['requests']*1e6/values['duration_us']
                values['pss_kib']=pss(p.pid)
                values.update(series=series,mode=mode,repetition=rep,route=path)
                print('FRAMEWORK_SERIES_SAMPLE',json.dumps(values),flush=True)
                rows.append(values)
        finally:
            if p.poll() is None:p.terminate()
            try:p.wait(timeout=60)
            except sp.TimeoutExpired:p.kill();p.wait();raise
    evidence=logfile.read_text()
    if p.returncode!=0:print(evidence[-12000:],flush=True)
    assert p.returncode==0 and 'ISEKAI_MEMORY_FAIL' not in evidence and 'zend_mm_heap corrupted' not in evidence
    assert ('TENSEKAI_CORE_DEFAULT_ACTIVE source=registered-snapshot' in evidence)==(mode=='isekai')
    return rows
samples=[]
with tempfile.TemporaryDirectory(prefix='framework-series-',dir=os.environ['RUNNER_TEMP']) as td:
    root=pathlib.Path(td)
    templates={series:prepare(root/series,series) for series in series_list}
    for rep in range(repetitions):
        offset=rep%len(series_list);order=series_list[offset:]+series_list[:offset]
        for series in order:
            modes=('classic','isekai') if rep%2==0 else ('isekai','classic')
            for mode in modes:
                with tempfile.TemporaryDirectory(dir=root) as temp:
                    samples.extend(run_sample(pathlib.Path(temp),templates[series],series,mode,rep))
                (out/'samples.json').write_text(json.dumps(samples,indent=2))
summary=[]
for series in series_list:
    for route,_ in cases:
        row={'series':series,'route':route}
        for mode in ('classic','isekai'):
            selected=[s for s in samples if (s['series'],s['route'],s['mode'])==(series,route,mode)]
            assert len(selected)==repetitions
            row[mode]={key:statistics.median(x[key] for x in selected) for key in ('rps','p50_us','p95_us','p99_us','pss_kib')}
        row['isekai_vs_classic']=row['isekai']['rps']/row['classic']['rps']
        summary.append(row)
report=dict(php=version,framework=framework,core=json.loads((runtime/'release-manifest.json').read_text())['release'],service_cpus=service,load_cpus=client,db_cpus=db,concurrency=32,max_inflight=128,repetitions=repetitions,php_threads=1,summary=summary)
(out/'framework-series-matched.json').write_text(json.dumps(report,indent=2))
print('FRAMEWORK_SERIES_MATCHED',json.dumps(report),flush=True)
