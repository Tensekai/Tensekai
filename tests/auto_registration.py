#!/usr/bin/env python3
"""Real-request registration checkpoint: classic lifecycle, no reuse yet."""
import concurrent.futures,http.client,json,os,pathlib,signal,subprocess,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
OUT=ROOT/'benchmark-results/auto-registration';OUT.mkdir(parents=True,exist_ok=True)
with tempfile.TemporaryDirectory() as tmp:
    app=pathlib.Path(tmp)/'app';pub=app/'public';pub.mkdir(parents=True)
    effects=app/'effects.txt'
    (pub/'index.php').write_text(r'''<?php
$boot=tensekai_run_once(static fn()=>['boot'=>bin2hex(random_bytes(8)), 'native'=>(new ReflectionFunction('tensekai_on_request'))->isInternal()]);
tensekai_on_request(static function() use($boot){
    $token=$_POST['token']??'';
    if($token!=='') file_put_contents(dirname(__DIR__).'/effects.txt',$token."\n",FILE_APPEND|LOCK_EX);
    header('Content-Type: application/json');
    echo json_encode($boot+['token'=>$token,'uri'=>$_SERVER['REQUEST_URI'],'auth'=>$_SERVER['HTTP_AUTHORIZATION']??null]);
},true);
''')
    (pub/'value.php').write_text(r'''<?php
$boot=tensekai_run_once(static fn()=>bin2hex(random_bytes(8)));
tensekai_on_request(static function(array $r) use($boot){
    return ['status'=>201,'headers'=>['Content-Type: application/json','X-Value: yes','Set-Cookie: one=1','Set-Cookie: two=2'],
        'body'=>json_encode(['boot'=>$boot,'method'=>$r['method'],'body'=>$r['body'],'uri'=>$r['uri']])];
});
''')
    (app/'split-bootstrap.php').write_text(r"""<?php
return \Tensekai\Runtime::runOnce(static fn()=>bin2hex(random_bytes(8)));
""")
    (app/'split-request.php').write_text(r"""<?php
\Tensekai\Runtime::request(static function($method,$uri,$body,$headers) use($boot){
    $token=json_decode($body,true,512,JSON_THROW_ON_ERROR)['token'];
    file_put_contents(__DIR__.'/effects.txt',$token."\n",FILE_APPEND|LOCK_EX);
    return [201,[['Content-Type','application/json']],json_encode([$boot,$token,$method,$uri],JSON_THROW_ON_ERROR)];
});
""")
    (pub/'split.php').write_text(r"""<?php
require dirname(__DIR__).'/Runtime.php';
$boot=require dirname(__DIR__).'/split-bootstrap.php';
require dirname(__DIR__).'/split-request.php';
""")
    (app/'Runtime.php').write_bytes((ROOT/'adapters/runtime/src/Runtime.php').read_bytes())
    (pub/'classic.php').write_text(r'''<?php
function localCount(){static $n=0;return ++$n;}
header('Content-Type: application/json');
echo json_encode(['count'=>localCount(),'auth'=>$_SERVER['HTTP_AUTHORIZATION']??null]);
''')
    (pub/'conditional.php').write_text(r'''<?php
header('Content-Type: application/json');
if(isset($_GET['callback'])){
    tensekai_on_request(static fn()=>print('{"mode":"callback"}'),true);
}else echo '{"mode":"classic"}';
''')
    (pub/'duplicate.php').write_text(r'''<?php
tensekai_on_request(static function(){},true);
try { tensekai_on_request(static function(){file_put_contents(dirname(__DIR__).'/effects.txt',"duplicate\n",FILE_APPEND|LOCK_EX);},true); }
catch(Error $e){http_response_code(409);echo '{"rejected":true}';}
''')
    cfg=pathlib.Path(tmp)/'auto.toml'
    cfg.write_text(f'[server]\nlisten="127.0.0.1:18134"\nphp_threads=4\nmax_inflight=32\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ROOT/"php.ini"))}\nentrypoints=["/index.php","/classic.php","/value.php","/conditional.php","/duplicate.php","/split.php"]\npersistent_auto=true\n')
    env=dict(os.environ);env.pop('TENSEKAI_EXPERIMENTAL_PERSISTENT_BOOTSTRAP',None)
    env.pop('TENSEKAI_RUNTIME_MODE',None)
    with (OUT/'auto.log').open('wb') as log:
        proc=subprocess.Popen([str(ROOT/'target/release/tensekai-runtime'),'--config',str(cfg)],cwd=ROOT,env=env,stdout=log,stderr=subprocess.STDOUT)
        def req(path,body=None,headers=None):
            c=http.client.HTTPConnection('127.0.0.1',18134,timeout=15)
            try:
                c.request('POST' if body is not None else 'GET',path,body=body,headers=headers or {})
                res=c.getresponse();data=res.read()
                return res.status,res.getheaders(),json.loads(data)
            finally:c.close()
        try:
            for _ in range(150):
                assert proc.poll() is None,proc.returncode
                try:
                    status,_,body=req('/classic.php')
                    assert status==200 and body['count']==1
                    break
                except OSError:time.sleep(.1)
            else:raise AssertionError('server not ready')
            status,_,first=req('/index.php?first=1','token=first',{'Content-Type':'application/x-www-form-urlencoded','Authorization':'Bearer first'})
            assert status==200 and first['native'] and first['token']=='first' and first['uri']=='/index.php?first=1' and first['auth']=='Bearer first',first
            status,headers,value=req('/value.php','raw-body',{'Content-Type':'text/plain'})
            assert status==201 and value['method']=='POST' and value['body']=='raw-body' and value['uri']=='/value.php',value
            assert any(k.lower()=='x-value' and v=='yes' for k,v in headers)
            assert sorted(v for k,v in headers if k.lower()=='set-cookie')==['one=1','two=2']
            assert req('/conditional.php')[2]=={'mode':'classic'}
            assert req('/conditional.php?callback=1')[2]=={'mode':'callback'}
            assert req('/conditional.php')[2]=={'mode':'classic'}
            assert req('/duplicate.php')[0]==409
            split_boots=[]
            log_path=OUT/'auto.log'
            markers=log_path.read_text().count('TENSEKAI_CLASSIC_LIFECYCLE_OBSERVED source=gateway')
            for token in ('split-first','split-second'):
                status,_,payload=req('/split.php',json.dumps({'token':token}),{
                    'Content-Type':'application/json','X-Runtime-Mode':'isekai'})
                assert status==201 and payload[1:]==[token,'POST','/split.php'],(status,payload)
                split_boots.append(payload[0])
                assert req('/classic.php')[2]=={'count':1,'auth':None}
            assert len(set(split_boots))==2,'unqualified included facade retained bootstrap'
            assert log_path.read_text().count('TENSEKAI_CLASSIC_LIFECYCLE_OBSERVED source=gateway')==markers+2, 'both split POSTs must be observed by the native lifecycle'
            assert 'TENSEKAI_AUTO_PROMOTED' not in log_path.read_text(), 'facade observation is not legacy or ISEKAI admission'

            def check(i):
                token='t'+str(i)
                status,_,v=req('/index.php','token='+token,{'Content-Type':'application/x-www-form-urlencoded'})
                assert status==200 and v['native'] and v['token']==token and v['auth'] is None,v
                assert req('/classic.php')[2]=={'count':1,'auth':None}
                return v['boot']
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
                boots=list(ex.map(check,range(32)))
            assert len(set(boots+[first['boot']]))==33,'unexpected retention in checkpoint'
            assert sorted(effects.read_text().splitlines())==sorted(['first','split-first','split-second']+['t'+str(i) for i in range(32)]),'replayed/missing request effect'
        finally:
            if proc.poll() is None:proc.send_signal(signal.SIGINT)
            try:proc.wait(timeout=20)
            except subprocess.TimeoutExpired:proc.kill();proc.wait()
            log.flush()
            print((OUT/'auto.log').read_text(errors='replace')[-5000:],flush=True)
        assert proc.returncode==0,proc.returncode
print('TENSEKAI_AUTO_REAL_REQUEST_OK multiple entrypoints, POST exactly once, conditional/duplicate registration, no retained context',flush=True)
