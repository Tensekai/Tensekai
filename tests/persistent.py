#!/usr/bin/env python3
"""Explicit callback contract, persistent boot, isolation and generation recycle."""
import pathlib,tempfile,subprocess,time,http.client,json,os,signal
ROOT=pathlib.Path(__file__).resolve().parents[1]
OUT=ROOT/'benchmark-results/persistent';OUT.mkdir(parents=True,exist_ok=True)
with tempfile.TemporaryDirectory() as td:
    app=pathlib.Path(td);(app/'public').mkdir()
    (app/'public/index.php').write_text('<?php throw new RuntimeException("classic path");')
    marker=app/'.tensekai-generation';marker.write_text('one')
    (app/'bootstrap.php').write_text("""<?php
$generation=file_get_contents(__DIR__.'/.tensekai-generation');
$boot=bin2hex(random_bytes(8));
return static function(array $r) use ($boot,$generation):array {
    $_SERVER=$r['server'];
    $_GET=[];parse_str($r['query'],$_GET);
    $_POST=$_COOKIE=$_FILES=$_REQUEST=$_SESSION=[];
    try {
        if ($r['uri']==='/failure') throw new RuntimeException('expected');
        header('X-Request: '.($_SERVER['HTTP_X_REQUEST']??'none'));
        return ['status'=>200,'headers'=>array_merge(['Content-Type: application/json'],headers_list()),
          'body'=>json_encode(['boot'=>$boot,'generation'=>$generation,'auth'=>$_SERVER['HTTP_AUTHORIZATION']??'','query'=>$_GET,'body'=>$r['body']])];
    } finally {
        $_SERVER=$_GET=$_POST=$_COOKIE=$_FILES=$_REQUEST=$_SESSION=[];
        header_remove();
    }
};
""")
    config=app.parent / (app.name+'-persistent.toml')
    config.write_text('[server]\nlisten="127.0.0.1:18093"\nphp_threads=1\nmax_inflight=16\n[application]\nroot='+json.dumps(str(app))+'\n[php]\nini='+json.dumps(str(ROOT/'php.ini'))+'\npersistent_bootstrap="bootstrap.php"\n')
    env=dict(os.environ)
    env.pop('TENSEKAI_EXPERIMENTAL_PERSISTENT_BOOTSTRAP',None)
    with (OUT/'server.log').open('wb') as log:
        p=subprocess.Popen([str(ROOT/'target/release/tensekai-runtime'),'--config',str(config)],cwd=ROOT,env=env,stdout=log,stderr=subprocess.STDOUT)
        def get(path,headers=None,body=None):
            c=http.client.HTTPConnection('127.0.0.1',18093,timeout=5)
            try:
                c.request('POST' if body is not None else 'GET',path,body=body,headers=headers or {})
                r=c.getresponse();data=r.read()
                return r.status,r.headers,json.loads(data) if r.status==200 else data
            finally:c.close()
        try:
            for _ in range(100):
                assert p.poll() is None,p.returncode
                try:
                    s,h,a=get('/');assert s==200,(s,a);break
                except OSError:time.sleep(.1)
            else:raise RuntimeError('not ready')
            s,h,b=get('/?secret=one',{'Authorization':'Bearer secret','X-Request':'one'},b'body')
            assert s==200 and b['boot']==a['boot'] and b['auth']=='Bearer secret' and b['query']=={'secret':'one'} and b['body']=='body'
            assert h['X-Request']=='one'
            s,h,c=get('/')
            assert s==200 and c['boot']==a['boot'] and c['auth']=='' and c['query']==[] and c['body']=='' and h['X-Request']=='none'
            new=app/'generation-new';new.write_text('two');new.replace(marker)
            for _ in range(100):
                s,h,d=get('/')
                if s==200 and d['boot']!=c['boot'] and d['generation']=='two':break
                time.sleep(.05)
            else:raise AssertionError('background marker reload missing')
            assert get('/failure')[0]==500
            s,h,e=get('/')
            assert s==200 and e['boot']!=d['boot'] and e['auth']==''
            print('TENSEKAI_PERSISTENT_OK boot-once isolation generation-reload exception-recycle',flush=True)
        finally:
            if p.poll() is None:p.send_signal(signal.SIGINT)
            try:p.wait(timeout=20)
            except subprocess.TimeoutExpired:p.kill();p.wait()
        assert p.returncode==0,p.returncode
    config.unlink()
