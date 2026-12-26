#!/usr/bin/env python3
"""Check real late include/ParseError recovery against an immutable native artifact."""
import concurrent.futures,http.client,json,os,pathlib,shutil,socket,subprocess as sp,sys,tempfile,time
runtime,adapter,out=map(lambda x:pathlib.Path(x).resolve(),sys.argv[1:4])
jit=sys.argv[4]=="jit";kage=sys.argv[5]=="kage"
out.mkdir(parents=True,exist_ok=True)
FRONT=r"""<?php
declare(strict_types=1);
use Tensekai\Adapters\Php\Php;
use Tensekai\Adapters\Php\Request;
use Tensekai\Adapters\Php\Response;
require_once dirname(__DIR__).'/vendor/autoload.php';
if(Php::serve(static fn()=>(object)['identity'=>null],static function($app,Request $r):Response{
    if($app->identity!==null||isset($GLOBALS['fixture_private']))throw new RuntimeException('Prior request state');
    if($r->path()==='/probe')return Response::text('ok');
    $app->identity=$r->header('x-identity');
    $GLOBALS['fixture_private']=$app->identity;
    if($r->path()==='/parse'){
        try{require dirname(__DIR__).'/malformed.inc.php';}
        catch(ParseError $e){return Response::text('caught');}
        throw new RuntimeException('Expected parse error');
    }
    if($r->path()==='/late'){
        if(class_exists('TensekaiLateFixture',false))throw new RuntimeException('Class leaked into baseline');
        require dirname(__DIR__).'/late.inc.php';
        $value=new TensekaiLateFixture($app->identity);
        if($value->identity!==$app->identity)throw new RuntimeException('Wrong identity');
        return Response::text('late-ok');
    }
    return Response::text('not-found',404);
}))return;
"""
with tempfile.TemporaryDirectory(prefix='tensekai-late-probe-',dir=os.environ['RUNNER_TEMP']) as tmp:
    root=pathlib.Path(tmp);app=root/'app';app.mkdir()
    (app/'composer.json').write_text(json.dumps({'name':'tensekai/late-include-test','require':{'tensekai/adapter-php':'dev-candidate'},
       'repositories':[{'type':'path','url':str(adapter),'options':{'symlink':False,'versions':{'tensekai/adapter-php':'dev-candidate'}}}]}))
    sp.run([str(runtime/'php-cli'),'-n',shutil.which('composer'),'--working-dir='+str(app),'install','--no-dev','--no-interaction','--no-scripts','--prefer-dist'],check=True,timeout=120)
    assert (app/'vendor/tensekai/adapter-php/src/Php.php').read_bytes()==(adapter/'src/Php.php').read_bytes()
    (app/'public').mkdir();(app/'public/index.php').write_text(FRONT)
    (app/'malformed.inc.php').write_text('<?php function broken( {')
    (app/'late.inc.php').write_text('<?php final class TensekaiLateFixture { public function __construct(public ?string $identity){} }')
    (app/'Madosho').write_text('isekai=true\nkage='+str(kage).lower()+'\n')
    ini=root/'php.ini';ini.write_text('display_errors=0\nlog_errors=1\nvariables_order=GPCS\nrequest_order=GP\nopcache.enable=1\nopcache.enable_cli=1\n'+('opcache.jit=tracing\nopcache.jit_buffer_size=64M\n' if jit else 'opcache.jit=disable\nopcache.jit_buffer_size=0\n'))
    with socket.socket() as s:s.bind(('127.0.0.1',0));p=s.getsockname()[1]
    cfg=out/'server.toml';cfg.write_text(f'[server]\nlisten="127.0.0.1:{p}"\nphp_threads=4\nmax_inflight=128\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\npersistent=false\n')
    env={k:v for k,v in os.environ.items() if not k.startswith(('TENSEI_','TENSEKAI_'))};env.update(PHP_INI_SCAN_DIR='',USE_ZEND_ALLOC='1')
    def call(path,identity=None):
        c=http.client.HTTPConnection('127.0.0.1',p,timeout=15)
        try:
            c.request('GET',path,headers={'Connection':'close',**({'X-Identity':identity} if identity is not None else {})})
            res=c.getresponse();return res.status,res.read(),dict((k.lower(),v) for k,v in res.getheaders())
        finally:c.close()
    logpath=out/'runtime.log'
    with logpath.open('wb') as log:
        proc=sp.Popen([str(runtime/'tensekai-runtime'),'--config',str(cfg)],env=env,stdout=log,stderr=sp.STDOUT)
        try:
            deadline=time.monotonic()+120
            while time.monotonic()<deadline:
                assert proc.poll() is None,proc.returncode
                try:
                    st,b,h=call('/probe')
                    if st==200 and b==b'ok':break
                except (OSError,http.client.HTTPException):pass
                time.sleep(.1)
            else:raise RuntimeError('readiness')
            assert 'x-tensei-world'in h
            def test(i):
                kind=('/parse','/late','/probe')[i%3];expected={'/parse':b'caught','/late':b'late-ok','/probe':b'ok'}[kind]
                st,b,h=call(kind,'private-'+str(i));assert(st,b)==(200,expected),(kind,st,b)
                assert 'x-tensei-world'in h
            for i in range(192):test(i)
            with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:list(pool.map(test,range(192,384)))
            print(json.dumps({'jit':jit,'kage':kage,'requests':384,'parse_errors_caught':128,'late_classes':128,'identity_clean':True}),flush=True)
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:proc.wait(timeout=45)
                except sp.TimeoutExpired:proc.kill();proc.wait()
            print(logpath.read_text()[-25000:],flush=True)
        assert proc.returncode==0,proc.returncode
