#!/usr/bin/env python3
"""Exercise real public admission, warmed request state, and PHP version in both modes."""
import concurrent.futures, http.client, json, os, pathlib, shutil, socket, subprocess, sys, tempfile, time
runtime=pathlib.Path(sys.argv[1]).resolve()
version=sys.argv[2]
out=pathlib.Path(sys.argv[3]).resolve()
adapter=pathlib.Path(sys.argv[4]).resolve()
out.mkdir(parents=True,exist_ok=True)
expected=subprocess.check_output([str(runtime/'php-cli'),'-n','-r','echo PHP_VERSION;'],text=True).strip()
assert expected==version
opcache=runtime/'opcache.so'
assert opcache.is_file()==(int(version.split('.')[1])<5),opcache
env={k:v for k,v in os.environ.items() if not k.startswith(('TENSEI_','TENSEKAI_')) and k!='GITHUB_ACTIONS'}
env.update(PHP_INI_SCAN_DIR='',USE_ZEND_ALLOC='1')
front=r"""<?php
declare(strict_types=1);
require_once dirname(__DIR__).'/vendor/autoload.php';
$bootstrap=static function(){return (object)['identity'=>null,'boot'=>bin2hex(random_bytes(12))];};
$handler=static function($state,\Tensekai\Adapters\Php\Request $request) {
        $opcache=function_exists('opcache_get_status')?opcache_get_status(false):false;
        if(!is_array($opcache)||!($opcache['opcache_enabled']??false)||!($opcache['jit']['enabled']??false)||!($opcache['jit']['on']??false)){
            error_log('MINOR_FIXTURE_ACCELERATOR_FAILURE sapi='.PHP_SAPI.' status='.json_encode(['loaded'=>extension_loaded('Zend OPcache'),'enabled'=>$opcache['opcache_enabled']??false,'jit'=>$opcache['jit']??false]));
            throw new \RuntimeException('OPcache and tracing JIT must be active');
        }
        if(PHP_VERSION_ID<80500&&PHP_SAPI!=='tensekai')throw new \RuntimeException('Legacy product SAPI identity mismatch');
        $prior=$state->identity;
        $jsonPrior=json_last_error();$jsonMessage=json_last_error_msg();
        $global=$GLOBALS['minor_fixture_identity']??null;
        $identity=$request->header('X-Fixture-Identity');
        if($identity!==($_SERVER['HTTP_X_FIXTURE_IDENTITY']??null)){error_log('MINOR_FIXTURE_METADATA_FAILURE');throw new \RuntimeException('request metadata mismatch');}
        $state->identity=$identity;
        $GLOBALS['minor_fixture_identity']=$identity;
        if ($identity!==null) json_decode('{invalid');
        return [200,[['Content-Type','application/json']],json_encode([
            'version'=>PHP_VERSION,'zts'=>PHP_ZTS,'prior'=>$prior,'global'=>$global,
            'identity'=>$identity,'boot'=>$state->boot,'method'=>$request->method,'json_prior'=>$jsonPrior,'json_message'=>$jsonMessage
        ],JSON_THROW_ON_ERROR)];
    };
if(\Tensekai\Adapters\Php\Php::serve($bootstrap,$handler))return;
"""
summary={}
for mode in ('classic','isekai'):
    with tempfile.TemporaryDirectory() as temp:
        private=pathlib.Path(temp)
        app=private/'app';app.mkdir();(app/'public').mkdir()
        (app/'composer.json').write_text(json.dumps({'name':'tensekai/minor-qualification',
           'require':{'tensekai/adapter-php':'dev-candidate'},
           'repositories':[{'type':'path','url':str(adapter),'options':{'symlink':False,'versions':{'tensekai/adapter-php':'dev-candidate'}}}]}))
        composer=shutil.which('composer')
        assert composer,'Composer is required'
        for args in (['install','--no-dev','--no-interaction','--no-scripts','--prefer-dist'],['check-platform-reqs','--no-dev']):
            subprocess.run([str(runtime/'php-cli'),'-n',composer,'--working-dir='+str(app),*args],check=True,timeout=120)
        installed=json.loads((app/'vendor/composer/installed.json').read_text())
        assert any(p['name']=='tensekai/adapter-php' and p.get('extra',{}).get('tensekai',{}).get('snapshot-abi')==1 for p in installed['packages'])
        assert (app/'vendor/tensekai/adapter-php/src/Php.php').read_bytes()==(adapter/'src/Php.php').read_bytes()
        shutil.copy2(app/'composer.lock',out/f'{mode}-composer.lock')
        (app/'Madosho').write_text('isekai='+('true' if mode=='isekai' else 'false')+'\n')
        (app/'public/index.php').write_text(front)
        ini=private/'php.ini';ini.write_text('variables_order=GPCS\ndisplay_errors=0\nlog_errors=1\nopcache.enable=1\nopcache.enable_cli=1\nopcache.jit=tracing\nopcache.jit_buffer_size=128M\n')
        if opcache.is_file():ini.write_text('zend_extension='+json.dumps(str(opcache))+'\n'+ini.read_text())
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
        cfg=private/'config.toml';cfg.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=1\nmax_inflight=32\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\npersistent=false\n')
        logpath=out/f'{mode}.log'
        with logpath.open('w') as log:
            p=subprocess.Popen([str(runtime/'tensekai-runtime'),'--config',str(cfg)],cwd=app,env=env,stdout=log,stderr=subprocess.STDOUT)
            def call(i):
                token=f'fixture-{i}' if i%2 else None
                c=http.client.HTTPConnection('127.0.0.1',port,timeout=15)
                try:
                    c.request('GET','/index.php',headers={'X-Fixture-Identity':token} if token else {})
                    r=c.getresponse();raw=r.read()
                    assert r.status==200,(mode,i,r.status,raw[:300])
                    data=json.loads(raw)
                    assert data['version']==version and data['zts']==1 and data['method']=='GET',data
                    assert data['identity']==token and data['prior'] is None and data['global'] is None and data['json_prior']==0 and data['json_message']=='No error',data
                    world=r.getheader('X-Tensei-World')
                    assert (world is not None)==(mode=='isekai'),(mode,r.getheaders())
                    return world,data['boot']
                finally:c.close()
            try:
                until=time.monotonic()+180
                while True:
                    assert p.poll() is None and time.monotonic()<until,logpath.read_text()[-8000:]
                    try: call(0);break
                    except OSError:time.sleep(.15)
                with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
                    rows=list(pool.map(call,range(1,2049)))
                worlds={}
                for world,boot in rows:worlds.setdefault(world,set()).add(boot)
                if mode=='isekai':assert all(len(b)==1 for b in worlds.values()),worlds
                else:assert len(worlds[None])==len(rows),len(worlds[None])
                summary[mode]={'requests':len(rows),'errors':0,'worlds':len(worlds)}
            finally:
                if p.poll() is None:p.terminate()
                try:p.wait(timeout=60)
                except subprocess.TimeoutExpired:p.kill();p.wait();raise
                print(logpath.read_text()[-12000:],flush=True)
            evidence=logpath.read_text()
            assert p.returncode==0 and 'zend_mm_heap corrupted' not in evidence and 'ISEKAI_MEMORY_FAIL' not in evidence
            assert ('TENSEKAI_CORE_DEFAULT_ACTIVE source=registered-snapshot' in evidence)==(mode=='isekai')
            if mode=='isekai':assert 'TENSEKAI_SNAPSHOT_DECLARED adapter=php' in evidence
(out/'summary.json').write_text(json.dumps({'php_version':version,'modes':summary},indent=2))
print('PHP_MINOR_PRODUCTION_SMOKE_OK',version,summary,flush=True)
