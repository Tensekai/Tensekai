#!/usr/bin/env python3
"""Runtime configuration isolation and retained DB logical handle recycle."""
import pathlib,tempfile,subprocess,time,http.client,json,os,signal,shutil,socket,sqlite3
ROOT=pathlib.Path(__file__).resolve().parents[1]
OUT=ROOT/'benchmark-results/native-runtime';OUT.mkdir(parents=True,exist_ok=True)
with tempfile.TemporaryDirectory() as td:
    base=pathlib.Path(td);app=base/'app';(app/'public').mkdir(parents=True)
    shutil.copy(ROOT/'compat/tensekai.php',app/'compat.php')
    (app/'.tensekai-generation').write_text('one')
    db=base/'state.sqlite'
    with sqlite3.connect(db) as conn:conn.execute('CREATE TABLE fixture(value TEXT)')
    (app/'public/index.php').write_text(r'''<?php
require_once dirname(__DIR__).'/compat.php';
$catalog=tensekai_run_once(static fn()=>['route'=>'original']);
function fixture_counter(bool $increment=false):int {
    static $count=0;
    if($increment)++$count;
    return $count;
}
function fixture_lazy_counter():int {
    static $count=0;
    return ++$count;
}
class FixtureDestructible {
    public string $identity='private';
    public function __destruct() {}
}
class FixtureState {
    private ?string $identity=null;
    public array $routes=['original'];
    public mixed $payload=null;
    public static ?string $staticIdentity=null;
    public static array $staticRoutes=['original'];
    public string $alias='original';
    public function setIdentity(string $identity):void {$this->identity=$identity;}
    public function identity():?string {return $this->identity;}
    public static function counter(bool $increment=false):int {
        static $count=0;
        if($increment)++$count;
        return $count;
    }
}
$state=tensekai_run_once(static fn()=>new FixtureState());
$opaque=tensekai_run_once(static fn()=>getenv('TENSEKAI_OPAQUE_FIXTURE')==='1' ? new DateTime('2020-01-01',new DateTimeZone('UTC')) : null);
$nested=tensekai_run_once(static function(){
    $child=(object)['value'=>'original'];
    $root=(object)['child'=>$child,'second'=>$child];
    $child->parent=$root;
    return $root;
});
$peer=tensekai_run_once(static fn()=>new FixtureState());
$closures=tensekai_run_once(static function(){
    $shared='original';
    return [
        static function(bool $increment=false):int {
            static $count=0;
            if($increment)++$count;
            return $count;
        },
        static function(?string $next=null) use(&$shared):string {
            if($next!==null)$shared=$next;
            return $shared;
        },
        static function() use(&$shared):string {return $shared;},
    ];
});
tensekai_run_once(static function(){
    FixtureState::$staticIdentity=null;
    FixtureState::$staticRoutes=['original'];
    fixture_counter();
    FixtureState::counter();
});
$boot=tensekai_run_once(static function(){
    ini_set('precision','12');
    date_default_timezone_set('UTC');
    return bin2hex(random_bytes(8));
});
tensekai_on_request(static function() use($boot,$state,$nested,$peer,$closures,$opaque){
    header('Content-Type: application/json');
    $path=parse_url($_SERVER['REQUEST_URI'],PHP_URL_PATH);
    if($path==='/mutate'){
        ini_set('precision','4');
        ini_set('serialize_precision','3');
        ini_set('default_mimetype','');
        Locale::setDefault('ja_JP');
        ini_set('error_log',getenv('TENSEKAI_STATE_LOG'));
        error_log('fixture-mutated-log');
        date_default_timezone_set('Asia/Tokyo');
        strtok('private:token',':');
    }
    if($path==='/log-clean') error_log('fixture-clean-log');
    if($path==='/unreviewed-ini') ini_set('default_socket_timeout','123');
    if($path==='/handler-safe') set_error_handler(static fn()=>true,E_USER_WARNING);
    if($path==='/handler-pair') {
        set_error_handler(static fn()=>true,E_USER_WARNING);
        set_exception_handler(static function(Throwable $e):void {});
    }
    if($path==='/exception-captured') {
        $private='private';
        set_exception_handler(static function(Throwable $e) use($private):void {});
    }
    if($path==='/exception-stack') {
        set_exception_handler(static function(Throwable $e):void {});
        set_exception_handler(static function(Throwable $e):void {});
    }
    if($path==='/handler') { $private='private'; set_error_handler(static fn()=>$private==='private'); }
    if($path==='/handler-stack') { set_error_handler(static fn()=>true); set_error_handler(static fn()=>false); }
    if($path==='/object') $state->setIdentity('private');
    if($path==='/object-array') $state->routes[]='private';
    if($path==='/object-graph') $state->payload=(object)['identity'=>'private'];
    if($path==='/object-destructor') $state->payload=new FixtureDestructible();
    if($path==='/object-closure') $state->payload=static fn()=>42;
    if($path==='/object-closure-captured') { $private='private'; $state->payload=static fn()=>$private; }
    if($path==='/object-closure-static') $state->payload=static function(){static $value=0;return ++$value;};
    if($path==='/object-opaque') $state->payload=new ArrayObject(['identity'=>'private']);
    if($path==='/opaque-mutate'&&$opaque!==null) $opaque->modify('+1 day');
    if($path==='/object-cycle') {
        $cycle=(object)['identity'=>'private'];
        $cycle->self=$cycle;
        $state->payload=$cycle;
    }
    if($path==='/function-static') fixture_counter(true);
    if($path==='/method-static') FixtureState::counter(true);
    if($path==='/closure-static') $closures[0](true);
    if($path==='/closure-shared') $closures[1]('private');
    if($path==='/existing-object') $state->payload=$peer;
    if($path==='/existing-array') $state->payload=[$peer,$state];
    if($path==='/static') FixtureState::$staticIdentity='private';
    if($path==='/static-array') FixtureState::$staticRoutes[]='private';
    if($path==='/object-alias') {
        $ref=&$state->alias;
        $ref='private';
        $state->payload=&$ref;
    }
    if($path==='/nested') $nested->child->value='private';
    if($path==='/dynamic') $nested->extra='private';
    if($path==='/dynamic-unset') unset($nested->child->value);
    if($path==='/graph-replace') $nested->child=(object)['value'=>'private'];
    if($path==='/extension-errors'){
        json_decode('{');
        preg_match('/./u',"\xff");
    }
    $json_error=json_last_error();
    $pcre_error=preg_last_error();
    if($path==='/global') $GLOBALS['private_fixture_identity']='private';
    if($path==='/catalog') $GLOBALS['catalog']['route']='mutated';
    if($path==='/unset-catalog') unset($GLOBALS['catalog']);
    if($path==='/db'){
        $pdo=new PDO('sqlite:'.getenv('TENSEKAI_STATE_DB'));
        $pdo->beginTransaction();
        $pdo->exec("INSERT INTO fixture VALUES ('uncommitted')");
        $GLOBALS['retained_database']=$pdo;
    }
    $payload=$state->payload instanceof Closure?'closure':null;
    $row=['boot'=>$boot,'precision'=>ini_get('precision'),'serialize'=>ini_get('serialize_precision'),
        'locale'=>Locale::getDefault(),'locale_ini'=>ini_get('intl.default_locale'),
        'has_handler'=>get_error_handler()!==null,
        'has_exception_handler'=>get_exception_handler()!==null,
        'error_log'=>ini_get('error_log'),
        'mime'=>ini_get('default_mimetype'),'socket_timeout'=>ini_get('default_socket_timeout'),
        'tz'=>date_default_timezone_get(),'token'=>$path==='/mutate'?null:strtok(':'),
        'retained'=>isset($GLOBALS['retained_database']),
        'global'=>isset($GLOBALS['private_fixture_identity']),
        'catalog'=>$GLOBALS['catalog']['route']??null,
        'identity'=>$state->identity(),'routes'=>$state->routes,
        'payload'=>$payload??(is_array($state->payload)?count($state->payload):($state->payload===$peer?'peer':($state->payload instanceof ArrayObject?['identity'=>$state->payload['identity']]:(is_object($state->payload)?['identity'=>$state->payload->identity]:$state->payload)))),'alias'=>$state->alias,
        'function_static'=>fixture_counter(),'method_static'=>FixtureState::counter(),'lazy_static'=>fixture_lazy_counter(),
        'closure_static'=>$closures[0](),'closure_shared'=>$closures[2](),
        'static'=>FixtureState::$staticIdentity,'static_routes'=>FixtureState::$staticRoutes,
        'nested'=>$nested->child->value??null,'dynamic'=>$nested->extra??null,
        'shared_graph'=>$nested->child===$nested->second,
        'cycle_graph'=>($nested->second->parent??null)===$nested,
        'json_error'=>$json_error,'pcre_error'=>$pcre_error,
        'opaque_date'=>$opaque?->format('Y-m-d'),'gc_collected'=>gc_status()['collected']];
    echo json_encode($row);
},native_http:true);
''')
    env=dict(os.environ,TENSEKAI_STATE_DB=str(db));env.pop('TENSEKAI_EXPERIMENTAL_PERSISTENT_BOOTSTRAP',None)
    for mode in ('classic','native','native-opaque'):
        log_target=base/(mode+'-request-error.log')
        env['TENSEKAI_STATE_LOG']=str(log_target)
        env['TENSEKAI_OPAQUE_FIXTURE']='1' if mode=='native-opaque' else '0'
        with socket.socket() as sk:
            sk.bind(('127.0.0.1',0));port=sk.getsockname()[1]
        cfg=base/(mode+'.toml')
        cfg.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=1\nmax_inflight=16\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ROOT/"php.ini"))}\npersistent={str(mode!="classic").lower()}\n')
        with (OUT/(mode+'.log')).open('wb') as log:
            proc=subprocess.Popen([str(ROOT/'target/release/tensekai-runtime'),'--config',str(cfg)],cwd=ROOT,env=env,stdout=log,stderr=subprocess.STDOUT)
            def req(path):
                conn=http.client.HTTPConnection('127.0.0.1',port,timeout=5)
                try:
                    conn.request('GET',path);r=conn.getresponse();b=r.read()
                    assert r.status==200,(mode,path,r.status,b)
                    return json.loads(b)
                finally:conn.close()
            try:
                for _ in range(100):
                    assert proc.poll() is None,(mode,proc.returncode)
                    try:first=req('/');break
                    except OSError:time.sleep(.1)
                else:raise AssertionError('server not ready')
                if mode=='native-opaque':
                    assert first['opaque_date']=='2020-01-01',first
                    dirty=req('/opaque-mutate')
                    clean=req('/')
                    assert dirty['opaque_date']=='2020-01-02' and clean['opaque_date']=='2020-01-01', (dirty,clean)
                    assert first['boot']!=dirty['boot'] and dirty['boot']!=clean['boot'],(first,dirty,clean)
                    print('TENSEKAI_OPAQUE_BOOTSTRAP_RECYCLE_OK',flush=True)
                    continue
                changed=req('/mutate')
                assert changed['precision']=='4' and changed['serialize']=='3' and changed['tz']=='Asia/Tokyo',changed
                clean=req('/')
                assert changed['locale']=='ja_JP' and changed['locale_ini']=='ja_JP',changed
                assert clean['locale']==first['locale'] and clean['locale_ini']==first['locale_ini'],(first,clean)
                assert changed['error_log']==str(log_target) and clean['error_log']==first['error_log'],(changed,clean)
                clean_log=req('/log-clean')
                assert clean_log['error_log']==first['error_log'],clean_log
                assert (clean_log['boot']==clean['boot'])==(mode=='native'),clean_log
                logged=log_target.read_text()
                assert 'fixture-mutated-log' in logged and 'fixture-clean-log' not in logged,logged
                assert changed['mime']=='' and clean['mime']==first['mime'],(changed,clean)
                assert clean['precision']=='12' and clean['serialize']==first['serialize'] and clean['tz']=='UTC' and clean['token'] is False,clean
                assert (clean['boot']==changed['boot']==first['boot'])==(mode=='native'),clean
                unreviewed=req('/unreviewed-ini');restored=req('/')
                assert unreviewed['socket_timeout']=='123' and restored['socket_timeout']==first['socket_timeout'],(unreviewed,restored)
                assert unreviewed['boot']!=restored['boot'],(unreviewed,restored)
                safe=req('/handler-safe');after_safe=req('/')
                assert safe['has_handler'] and not after_safe['has_handler'],(safe,after_safe)
                assert (safe['boot']==after_safe['boot'])==(mode=='native'),(safe,after_safe)
                pair=req('/handler-pair');after_pair=req('/')
                assert pair['has_handler'] and pair['has_exception_handler'],pair
                assert not after_pair['has_handler'] and not after_pair['has_exception_handler'],after_pair
                assert (pair['boot']==after_pair['boot']==after_safe['boot'])==(mode=='native'),after_pair
                for path in ('/exception-captured','/exception-stack'):
                    dirty=req(path);clean=req('/')
                    assert dirty['has_exception_handler'] and not clean['has_exception_handler'],(dirty,clean)
                    assert dirty['boot']!=clean['boot'],(dirty,clean)
                h=req('/handler');after=req('/')
                assert h['has_handler'] and not after['has_handler'],(h,after)
                assert h['boot']!=after['boot'],(h,after)
                if mode=='native':assert h['boot']==clean['boot'] and after_safe['boot']==restored['boot'],h
                stacked=req('/handler-stack');after_stack=req('/')
                assert stacked['has_handler'] and not after_stack['has_handler'] and stacked['boot']!=after_stack['boot'],(stacked,after_stack)
                for path,field,expected in (
                    ('/global','global',True),('/catalog','catalog','mutated'),
                    ('/unset-catalog','catalog',None)):
                    dirty=req(path);assert dirty[field]==expected,dirty
                    clean=req('/')
                    assert clean['boot']!=dirty['boot'] and not clean['global'] and clean['catalog']=='original',clean
                for path,field,expected,restore in (
                    ('/object','identity','private',True),('/object-array','routes',['original','private'],True),
                    ('/existing-object','payload','peer',True),('/existing-array','payload',2,True),
                    ('/static','static','private',True),('/static-array','static_routes',['original','private'],True),
                    ('/function-static','function_static',1,True),('/method-static','method_static',1,True),
                    ('/closure-static','closure_static',1,True),('/closure-shared','closure_shared','private',True),
                    ('/object-graph','payload',{'identity':'private'},True),
                    ('/object-destructor','payload',{'identity':'private'},False),
                    ('/object-cycle','payload',{'identity':'private'},True),
                    ('/object-closure','payload','closure',True),
                    ('/object-closure-captured','payload','closure',False),
                    ('/object-closure-static','payload','closure',False),
                    ('/object-opaque','payload',{'identity':'private'},False),
                    ('/object-alias','alias','private',False),
                    ('/nested','nested','private',True),('/dynamic','dynamic','private',True),
                    ('/dynamic-unset','nested',None,True),('/graph-replace','nested','private',True),
                    ('/extension-errors','json_error',4,True)):
                    dirty=req(path);assert dirty[field]==expected,dirty
                    if path=='/extension-errors':assert dirty['pcre_error']==4,dirty
                    clean=req('/')
                    if path=='/object-cycle' and mode=='native':
                        assert clean['gc_collected']>dirty['gc_collected'],(dirty,clean)
                    assert clean['shared_graph'] and clean['cycle_graph'] and clean['json_error']==0 and clean['pcre_error']==0,clean
                    assert (clean['boot']==dirty['boot'])==(mode=='native' and restore),(path,mode,dirty,clean)
                    assert clean['identity'] is None and clean['routes']==['original'] and clean['nested']=='original' and clean['dynamic'] is None and clean['payload'] is None and clean['alias']=='original' and clean['static'] is None and clean['static_routes']==['original'] and clean['closure_static']==0 and clean['closure_shared']=='original' and clean['function_static']==0 and clean['method_static']==0 and clean['lazy_static']==1 and dirty['lazy_static']==1,clean
                if mode=='native':
                    baseline=req('/')
                    for _ in range(32):
                        dirty=req('/object-cycle');clean=req('/')
                        assert dirty['boot']==clean['boot']==baseline['boot'],(dirty,clean)
                        assert clean['payload'] is None and clean['gc_collected']>dirty['gc_collected'],clean
                dirty=req('/db');assert dirty['retained'],dirty
                clean=req('/');assert not clean['retained'] and clean['boot']!=dirty['boot'],clean
                with sqlite3.connect(db,timeout=1) as conn:
                    assert conn.execute('SELECT count(*) FROM fixture').fetchone()[0]==0
                    conn.execute("INSERT INTO fixture VALUES ('committed')")
                    conn.execute('DELETE FROM fixture')
                print('TENSEKAI_RUNTIME_STATE_MODE_OK',mode,flush=True)
            finally:
                if proc.poll() is None:proc.send_signal(signal.SIGINT)
                try:proc.wait(timeout=20)
                except subprocess.TimeoutExpired:proc.kill();proc.wait()
                assert proc.returncode==0,(mode,proc.returncode)
        if mode=='native':
            diagnostics=(OUT/(mode+'.log')).read_text()
            assert 'TENSEKAI_NATIVE_INI_UNRESTORABLE reason=unreviewed name=default_socket_timeout\n' in diagnostics,diagnostics
            assert 'TENSEKAI_NATIVE_RUNTIME_UNRESTORABLE reason=error-handler\n' in diagnostics,diagnostics
            assert 'TENSEKAI_NATIVE_RUNTIME_UNRESTORABLE reason=exception-handler\n' in diagnostics,diagnostics
            assert 'TENSEKAI_NATIVE_RUNTIME_UNRESTORABLE reason=database-object\n' in diagnostics,diagnostics
print('TENSEKAI_NATIVE_RUNTIME_STATE_OK ini, timezone, tokenizer, handler/global recycle, plain property/class/function static and simple request-object restore, complex object recycle and rollback',flush=True)
