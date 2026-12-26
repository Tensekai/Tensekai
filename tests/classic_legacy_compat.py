#!/usr/bin/env python3
"""Unmodified multi-entrypoint PHP: stock and default Tensekai isolation."""
import concurrent.futures,http.client,json,os,pathlib,signal,socket,subprocess,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
OUT=ROOT/'benchmark-results/native-legacy-compat';OUT.mkdir(parents=True,exist_ok=True)
with tempfile.TemporaryDirectory() as td:
    base=pathlib.Path(td);app=base/'app';public=app/'public'
    public.mkdir(parents=True)
    (app/'common.php').write_text(r'''<?php
$boot=bin2hex(random_bytes(12));
$identity=$_SERVER['HTTP_X_IDENTITY']??null;
function legacy_counter():int {static $count=0;return ++$count;}
class LegacyState {
    public static ?string $identity=null;
}
if($identity!==null) LegacyState::$identity=$identity;
$date=new DateTime('2020-01-01',new DateTimeZone('UTC'));
if($identity!==null) $date->modify('+1 day');
function legacy_response(string $entry):void {
    global $boot,$identity,$date;
    if($_SERVER['REQUEST_METHOD']==='POST'){
        $token=file_get_contents('php://input');
        if(!preg_match('/^[a-z0-9]+$/D',$token)){http_response_code(400);return;}
        if(file_put_contents(getenv('TENSEKAI_LEGACY_EFFECTS'),$token."\n",FILE_APPEND|LOCK_EX)===false){
            http_response_code(500);return;
        }
    }
    header('Content-Type: application/json');
    if($identity!==null) setcookie('identity',$identity);
    echo json_encode(['entry'=>$entry,'boot'=>$boot,'identity'=>$identity,
        'static'=>LegacyState::$identity,'counter'=>legacy_counter(),
        'date'=>$date->format('Y-m-d'),'cookie'=>$_COOKIE['identity']??null]);
}
''')
    for script in ('index','other'):
        (public/(script+'.php')).write_text("<?php require_once dirname(__DIR__).'/common.php'; require_once dirname(__DIR__).'/common.php'; legacy_response('"+script+"');")
    for mode in ('stock','tensekai'):
        with socket.socket() as s:s.bind(('127.0.0.1',0));port=s.getsockname()[1]
        effects=base/(mode+'.effects')
        env=dict(os.environ,TENSEKAI_LEGACY_EFFECTS=str(effects))
        env.pop('TENSEKAI_EXPERIMENTAL_PERSISTENT_BOOTSTRAP',None)
        cfg=base/(mode+'.toml')
        # Deliberately omit php.persistent: default must be classic.
        cfg.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=2\nmax_inflight=16\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ROOT/"php.ini"))}\nentrypoints=["/index.php","/other.php"]\n')
        argv=[str(ROOT/'target/release/tensekai-runtime'),'--config',str(cfg)]
        if mode=='stock':argv=[str(ROOT/'.build/php/bin/php'),'-n','-S',f'127.0.0.1:{port}','-t',str(public)]
        with (OUT/(mode+'.log')).open('wb') as log:
            p=subprocess.Popen(argv,cwd=ROOT,env=env,stdout=log,stderr=subprocess.STDOUT)
            def request(entry,identity=None,token=None):
                c=http.client.HTTPConnection('127.0.0.1',port,timeout=10)
                try:
                    headers={} if identity is None else {'X-Identity':identity,'Cookie':'identity='+identity}
                    c.request('POST' if token is not None else 'GET','/'+entry+'.php',body=token,headers=headers)
                    r=c.getresponse();body=r.read()
                    assert r.status==200,(mode,entry,r.status,body[:300])
                    row=json.loads(body)
                    assert row['entry']==entry and row['identity']==row['static']==row['cookie']==identity,row
                    assert row['counter']==1 and row['date']==('2020-01-02' if identity else '2020-01-01'),row
                    assert bool(r.getheader('Set-Cookie'))==(identity is not None),r.headers
                    return row['boot']
                finally:c.close()
            try:
                for _ in range(100):
                    assert p.poll() is None,(mode,p.returncode)
                    try:first=request('index');break
                    except OSError:time.sleep(.1)
                else:raise AssertionError('server not ready')
                jobs=[('index' if i%3 else 'other',f'user{i}' if i%2 else None,f'write{i}' if i%4==0 else None) for i in range(32)]
                with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                    boots=list(pool.map(lambda args:request(*args),jobs))
                assert len(set(boots+[first]))==len(boots)+1,(mode,boots)
                assert sorted(effects.read_text().splitlines())==sorted(token for _,_,token in jobs if token is not None)
                print('TENSEKAI_LEGACY_COMPAT_OK',mode,flush=True)
            finally:
                if p.poll() is None:p.send_signal(signal.SIGINT)
                try:p.wait(timeout=20)
                except subprocess.TimeoutExpired:p.kill();p.wait()
            if mode=='tensekai':assert p.returncode==0,p.returncode
print('TENSEKAI_DEFAULT_CLASSIC_LEGACY_OK multiple entrypoints, no adapters, isolation, exact-once effects',flush=True)
