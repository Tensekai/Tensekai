#!/usr/bin/env python3
"""Automatic promotion: real POST discovery, declaration-only resident setup,
same-entrypoint reuse, classic/conditional fallback, generation eviction."""
import http.client,json,os,pathlib,signal,subprocess,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
OUT=ROOT/'benchmark-results/auto-registration';OUT.mkdir(parents=True,exist_ok=True)
with tempfile.TemporaryDirectory() as tmp:
    base=pathlib.Path(tmp);app=base/'app';pub=app/'public';pub.mkdir(parents=True)
    logdir=app/'storage/logs';logdir.mkdir(parents=True)
    script=pub/'index.php'
    source=r'''<?php
tensekai_on_request(static function(){
    $token=$_POST['token']??'';
    if($token!=='')file_put_contents(dirname(__DIR__).'/storage/logs/effects.txt',$token."\n",FILE_APPEND|LOCK_EX);
    header('Content-Type: application/json');
    echo json_encode(['token'=>$token,'filtered'=>filter_input(INPUT_POST,'token'),'auth'=>$_SERVER['HTTP_AUTHORIZATION']??null,'version'=>1]);
},true);
'''
    script.write_text(source)
    (pub/'classic.php').write_text('<?php function counter(){static $n=0;return ++$n;} echo json_encode(["count"=>counter()]);')
    (pub/'conditional.php').write_text(r'''<?php
if(isset($_GET['register'])){
    $captured=$_SERVER['HTTP_AUTHORIZATION']??null;
    tensekai_on_request(static function() use($captured){echo json_encode(['captured'=>$captured]);},true);
}else echo '{"mode":"classic"}';
''')
    (pub/'redirect.php').write_text(r"""<?php
tensekai_on_request(static function(){
    $token=$_POST['token']??'';
    file_put_contents(dirname(__DIR__).'/storage/logs/redirect-effects.txt',$token."\n",FILE_APPEND|LOCK_EX);
    header('Content-Type: application/json');
    if($token==='redirect'){
        header('Location: /classic.php',true,302);
    }
    echo json_encode(['token'=>$token]);
},true);
""")
    cfg=base/'auto.toml'
    cfg.write_text(f'[server]\nlisten="127.0.0.1:18135"\nphp_threads=1\nmax_inflight=16\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ROOT/"php.ini"))}\nentrypoints=["/index.php","/classic.php","/conditional.php","/redirect.php"]\npersistent_auto=true\n')
    env=dict(os.environ);env.pop('TENSEKAI_EXPERIMENTAL_PERSISTENT_BOOTSTRAP',None)
    logfile=OUT/'promotion.log'
    with logfile.open('wb') as log:
        proc=subprocess.Popen([str(ROOT/'target/release/tensekai-runtime'),'--config',str(cfg)],cwd=ROOT,env=env,stdout=log,stderr=subprocess.STDOUT)
        def req(path,token=None,auth=None,status=200):
            c=http.client.HTTPConnection('127.0.0.1',18135,timeout=15)
            try:
                headers={}
                if auth:headers['Authorization']=auth
                if token is not None:headers['Content-Type']='application/x-www-form-urlencoded'
                c.request('POST' if token is not None else 'GET',path,body=None if token is None else 'token='+token,headers=headers)
                res=c.getresponse();data=res.read()
                assert res.status==status,(res.status,data[:300])
                return json.loads(data)
            finally:c.close()
        def logs():return logfile.read_text(errors='replace')
        try:
            for _ in range(150):
                assert proc.poll() is None
                try:
                    assert req('/classic.php')=={'count':1};break
                except OSError:time.sleep(.1)
            else:raise AssertionError('not ready')
            assert req('/index.php','first','Bearer first')=={'token':'first','filtered':'first','auth':'Bearer first','version':1}
            assert 'TENSEKAI_AUTO_PROMOTED' not in logs()
            assert req('/index.php','second')=={'token':'second','filtered':'second','auth':None,'version':1}
            assert req('/index.php','third')=={'token':'third','filtered':'third','auth':None,'version':1}
            assert logs().count('TENSEKAI_AUTO_PROMOTED')==1 and 'TENSEKAI_AUTO_REUSED' in logs(),logs()[-4000:]
            assert req('/index.php')=={'token':'','filtered':None,'auth':None,'version':1}
            # Switching to ordinary code must tear down the resident context.
            assert req('/classic.php')=={'count':1}
            assert req('/classic.php')=={'count':1}
            assert 'TENSEKAI_AUTO_EVICT' in logs()
            assert req('/conditional.php?register=1',auth='Bearer conditional')=={'captured':'Bearer conditional'}
            assert req('/conditional.php')=={'mode':'classic'}
            assert req('/conditional.php?register=1')=={'captured':None}
            assert logs().count('TENSEKAI_AUTO_PROMOTED')==1
            for token in ('fourth','fifth','sixth'):
                assert req('/index.php',token)['token']==token
            assert logs().count('TENSEKAI_AUTO_PROMOTED')==2
            script.write_text(source.replace("'version'=>1","'version'=>2"))
            for _ in range(100):
                if 'TENSEKAI_PERSISTENT_GENERATION epoch=' in logs():break
                time.sleep(.05)
            else:raise AssertionError('observer did not invalidate generation')
            assert req('/index.php','seventh')['version']==2
            assert req('/index.php','eighth')['version']==2
            assert req('/index.php','ninth')['version']==2
            assert logs().count('TENSEKAI_AUTO_PROMOTED')==3
            assert (logdir/'effects.txt').read_text().splitlines()==['first','second','third','fourth','fifth','sixth','seventh','eighth','ninth'],'missing or replayed POST'
            promotions=logs().count('TENSEKAI_AUTO_PROMOTED')
            assert req('/redirect.php','redirect',status=302)=={'token':'redirect'}
            assert req('/redirect.php','eligible')=={'token':'eligible'}
            assert logs().count('TENSEKAI_AUTO_PROMOTED')==promotions, 'redirect qualified for legacy reuse'
            assert req('/redirect.php','resumed')=={'token':'resumed'}
            assert logs().count('TENSEKAI_AUTO_PROMOTED')==promotions+1
            assert 'TENSEKAI_AUTO_PROMOTED engine=legacy' in logs()
            assert (logdir/'redirect-effects.txt').read_text().splitlines()==['redirect','eligible','resumed']
        finally:
            if proc.poll() is None:proc.send_signal(signal.SIGINT)
            try:proc.wait(timeout=20)
            except subprocess.TimeoutExpired:proc.kill();proc.wait()
            log.flush();print(logs()[-6000:],flush=True)
        assert proc.returncode==0,proc.returncode
print('TENSEKAI_AUTO_PROMOTION_OK real POST once, resident reuse, classic/conditional eviction, reload',flush=True)
