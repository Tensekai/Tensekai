#!/usr/bin/env python3
"""Engineering qualification: official Maseki, one exact downloaded runtime, real Composer and PostgreSQL."""
import ast,concurrent.futures,http.client,json,re,os,pathlib,shutil,socket,subprocess as sp,sys,tempfile,time
runtime,adapter,out=map(lambda p:pathlib.Path(p).resolve(),sys.argv[1:4])
framework,series=sys.argv[4:6]
exact=sys.argv[6] if len(sys.argv)==7 else None
assert len(sys.argv) in (6,7)
if exact:
    assert re.fullmatch(r'\d+\.\d+\.\d+',exact) and exact.startswith(series+'.'),(series,exact)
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
name='tensekai/adapter-'+framework
require={name:'dev-candidate'}
if framework=='laravel':require['laravel/framework']=exact or series+'.*'
else:
    for component in ('framework-bundle','http-foundation','http-kernel','routing','dependency-injection','console'):require['symfony/'+component]=series+'.*'
    require['doctrine/dbal']='^3.10 || ^4.3'
    if exact:require['symfony/framework-bundle']=exact
with tempfile.TemporaryDirectory(prefix='tensekai-native-framework-',dir=os.environ['RUNNER_TEMP']) as tmp:
    root=pathlib.Path(tmp);deps=root/'deps';deps.mkdir()
    (deps/'composer.json').write_text(json.dumps({'name':'tensekai/qualification-fixture','require':require,'repositories':[{'type':'path','url':str(adapter),'options':{'symlink':False,'versions':{name:'dev-candidate'}}}]}))
    composer=shutil.which('composer');assert composer
    for args in (['install','--no-dev','--no-interaction','--no-plugins','--no-scripts','--prefer-dist'],['check-platform-reqs','--no-dev']):
        sp.run([php,'-n',composer,'--working-dir='+str(deps),*args],check=True,timeout=180,env=env)
    shutil.copy2(deps/'composer.lock',out/'composer.lock')
    installed=json.loads((deps/'vendor/composer/installed.json').read_text())['packages']
    primary='laravel/framework' if framework=='laravel' else 'symfony/framework-bundle'
    chosen=next(x['version'].lstrip('v') for x in installed if x['name']==primary)
    if exact:assert chosen==exact,(chosen,exact)
    assert any(x['name']==name and x.get('extra',{}).get('tensekai',{}).get('snapshot-abi')==1 for x in installed)
    assert (deps/'vendor'/name/'src/SnapshotDispatcher.php').read_bytes()==(adapter/'src/SnapshotDispatcher.php').read_bytes()
    template=root/'template'
    sp.run([sys.executable,f'tests/{framework}_native_lifecycle.py','--vendor',str(deps/'vendor'),'--export-app',str(template),'--output',str(out),'--official-only','--framework-series',series],check=True,env=env)
    for mode in ('classic','isekai'):
        app=root/mode;shutil.copytree(template,app)
        (app/'public/index.php').write_text(front)
        (app/'Madosho').write_text('isekai='+('true' if mode=='isekai' else 'false')+'\n')
        (app/'.tensekai-generation').unlink(missing_ok=True)
        ini=root/(mode+'.ini');ini.write_text(ini_text)
        # Generate the same normal deploy metadata before the server observes files.
        if framework=='laravel':
            # Existing native fixtures intentionally use dynamic canaries; the
            # separately verified compiled routes remain a stock package gate.
            bootstrap=r"""require 'vendor/autoload.php'; $app=require 'bootstrap/app.php'; $app->instance('request',\Illuminate\Http\Request::create('/')); $app->make(\Illuminate\Contracts\Http\Kernel::class)->bootstrap();"""
            sp.run([php,'-c',str(ini),'-r',bootstrap],cwd=app,env=env,check=True,timeout=90)
        with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
        cfg=root/(mode+'.toml');cfg.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=1\nmax_inflight=32\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\npersistent=false\n')
        data=out/(mode+'.log')
        with data.open('wb') as log:
            p=sp.Popen([str(runtime/'tensekai-runtime'),'--config',str(cfg)],cwd=app,env=env,stdout=log,stderr=sp.STDOUT)
            def call(path,identity=None):
                c=http.client.HTTPConnection('127.0.0.1',port,timeout=15)
                try:
                    hdr={'X-Fixture-Identity':identity,'Cookie':'fixture='+identity} if identity else {}
                    c.request('GET',path,headers=hdr);r=c.getresponse();body=r.read()
                    assert r.status==200,(path,r.status,body[:500])
                    world=r.getheader('x-tensei-world')
                    assert (world is not None)==(mode=='isekai'),(mode,path,r.getheaders())
                    return json.loads(body),world
                finally:c.close()
            try:
                deadline=time.monotonic()+180
                while True:
                    assert p.poll() is None and time.monotonic()<deadline,(mode,p.returncode)
                    try:
                        d,_=call('/probe?bench=1');break
                    except OSError:time.sleep(.15)
                def check(i):
                    identity='canary-'+str(i) if i%2 else None
                    d,w=call('/probe?bench=1',identity)
                    expect={'identity':identity,'header':identity,'cookie':identity,'boot':None,'autoload':None}
                    if framework=='laravel':expect['scope']=identity
                    assert d==expect,(i,d,expect)
                    d,w=call('/__sandbox/check',identity)
                    if framework=='laravel':
                        assert d['previous_config'] is None and d['previous_binding'] is None and d['identity']==identity and d['scope']==identity and d['request_binding'] and d['application_binding'],d
                    else:assert d['previous'] is None and d['identity']==identity and d['kernel_binding'],d
                    return w,d['boot']
                with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:rows=list(pool.map(check,range(256)))
                worlds={}
                for w,b in rows:worlds.setdefault(w,set()).add(b)
                if mode=='isekai':assert all(len(v)==1 for v in worlds.values()),worlds
                else:assert len(worlds[None])==len(rows)
                for i in range(20):
                    d,_=call('/db/user');assert d=={'id':42,'name':'Author 42'},d
                d,_=call('/__jit');assert d['opcache'] and d['jit']['enabled'] and d['jit']['on'],d
            finally:
                if p.poll() is None:p.terminate()
                try:p.wait(timeout=60)
                except sp.TimeoutExpired:p.kill();p.wait();raise
                print(data.read_text()[-18000:],flush=True)
            evidence=data.read_text()
            assert p.returncode==0 and 'ISEKAI_MEMORY_FAIL' not in evidence and 'zend_mm_heap corrupted' not in evidence
            assert ('TENSEKAI_CORE_DEFAULT_ACTIVE source=registered-snapshot' in evidence)==(mode=='isekai')
            print('FRAMEWORK_NATIVE_MINOR_OK',framework,series,chosen,version,mode,flush=True)
(out/'summary.json').write_text(json.dumps({'php':version,'framework':framework,'series':series,'framework_version':chosen,'modes':['classic','isekai'],'requests_per_mode':532,'errors':0},indent=2))
