#!/usr/bin/env python3
"""Native HTTP vs classic: SAPI isolation and persistent bootstrap."""
import pathlib,tempfile,subprocess,time,http.client,json,os,signal,shutil
ROOT=pathlib.Path(__file__).resolve().parents[1]
OUT=ROOT/'benchmark-results/native-http';OUT.mkdir(parents=True,exist_ok=True)
with tempfile.TemporaryDirectory() as td:
    base=pathlib.Path(td);app=base/'app';(app/'public').mkdir(parents=True)
    shutil.copy(ROOT/'compat/tensekai.php',app/'compat.php')
    marker=app/'.tensekai-generation';marker.write_text('one')
    (app/'routes.php').write_text("<?php return 'route-one';")
    (app/'storage/logs').mkdir(parents=True)
    (app/'public/index.php').write_text(r'''<?php
require_once dirname(__DIR__).'/compat.php';
class FixtureOutputOwner { public mixed $stream; }
$native=(new ReflectionFunction('tensekai_run_once'))->isInternal();
foreach (['tensekai_run_once','tensekai_on_request'] as $name) {
    if ((new ReflectionFunction($name))->isInternal() !== $native) throw new RuntimeException('Tensekai API alias mismatch');
}
$state=tensekai_run_once(static fn()=>[bin2hex(random_bytes(8)),require dirname(__DIR__).'/routes.php']);
[$boot,$route]=$state;
tensekai_on_request(static function() use ($boot,$route) {
    $path=parse_url($_SERVER['REQUEST_URI'],PHP_URL_PATH);
    if ($path==='/failure') throw new RuntimeException('expected');
    if ($path==='/upload' || $path==='/move' || $path==='/retain-upload') {
        header('Content-Type: application/json');
        $f=$_FILES['file']??null;
        if (!is_array($f)||$f['error']!==UPLOAD_ERR_OK) {
            echo json_encode(['boot'=>$boot,'error'=>$f['error']??null,'files'=>$_FILES]);return;
        }
        $tmp=$f['tmp_name'];
        $valid=is_uploaded_file($tmp);
        $data=file_get_contents($tmp);
        if ($path==='/retain-upload') {
            $GLOBALS['retained_upload']=fopen($tmp,'rb');
        }
        $moved=false;
        if ($path==='/move') $moved=move_uploaded_file($tmp,dirname(__DIR__).'/storage/logs/moved-upload');
        echo json_encode(['boot'=>$boot,'tmp'=>$tmp,'valid'=>$valid,'data'=>$data,'moved'=>$moved,
            'name'=>$f['name'],'size'=>$f['size'],'field'=>$_POST['field']??null]);
        return;
    }
    if ($path==='/retain-output') {
        $GLOBALS['retained_output']=fopen('php://output','wb');
        $GLOBALS['retained_output_owner']=new FixtureOutputOwner();
        $GLOBALS['retained_output_owner']->stream=$GLOBALS['retained_output'];
        header('Content-Type: application/json');
        fwrite($GLOBALS['retained_output'],json_encode(['boot'=>$boot,'output'=>true]));
        return;
    }
    if ($path==='/retain-resource') {
        $GLOBALS['retained_stream']=fopen('php://temp','w+b');
        fwrite($GLOBALS['retained_stream'],'private');
        echo 'must not reuse';return;
    }
    if ($path==='/retain') {
        $GLOBALS['retained_input']=fopen('php://input','rb');
        echo 'must not reuse';return;
    }
    header('Content-Type: application/json');
    if (isset($_SERVER['HTTP_X_PRIVATE'])) {
        header('X-Private: '.$_SERVER['HTTP_X_PRIVATE']);
        setcookie('private','value');http_response_code(201);
    }
    $raw=file_get_contents('php://input');
    ob_start();
    echo json_encode(['boot'=>$boot,'route'=>$route,'get'=>$_GET,'post'=>$_POST,'cookie'=>$_COOKIE,
      'request'=>$_REQUEST,'files'=>$_FILES,'method'=>$_SERVER['REQUEST_METHOD'],
      'auth'=>$_SERVER['HTTP_AUTHORIZATION']??'','user'=>$_SERVER['PHP_AUTH_USER']??'',
      'password'=>$_SERVER['PHP_AUTH_PW']??'','body'=>$raw,
      'raw_again'=>file_get_contents('php://input'),'time'=>$_SERVER['REQUEST_TIME_FLOAT']]);
    ob_end_flush();
}, native_http: true);
''')
    env=dict(os.environ);env.pop('TENSEKAI_EXPERIMENTAL_PERSISTENT_BOOTSTRAP',None)
    for mode,port in [('native',18097),('classic',18098)]:
        cfg=base/(mode+'.toml')
        cfg.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=1\nmax_inflight=16\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ROOT/"php.ini"))}\npersistent={str(mode=="native").lower()}\n')
        with (OUT/(mode+'.log')).open('wb') as log:
            p=subprocess.Popen([str(ROOT/'target/release/tensekai-runtime'),'--config',str(cfg)],cwd=ROOT,env=env,stdout=log,stderr=subprocess.STDOUT)
            def req(path='/',method='GET',headers=None,body=None):
                conn=http.client.HTTPConnection('127.0.0.1',port,timeout=5)
                try:
                    conn.request(method,path,body=body,headers=headers or {})
                    r=conn.getresponse();data=r.read()
                    return r.status,r.headers,json.loads(data) if r.status in (200,201) else data
                finally:conn.close()
            try:
                for _ in range(100):
                    assert p.poll() is None,p.returncode
                    try:
                        s,h,a=req();assert s==200,(mode,s,a);break
                    except OSError:time.sleep(.1)
                else:raise RuntimeError('not ready')
                s,h,b=req('/?q[]=one&q[]=two','POST',{'Content-Type':'application/x-www-form-urlencoded','Cookie':'sid=one','Authorization':'Basic dXNlcjpwYXNz','X-Private':'one'},b'field=secret')
                assert s==201 and h['X-Private']=='one' and h['Set-Cookie'],(s,h,b)
                assert b['get']=={'q':['one','two']} and b['post']=={'field':'secret'} and b['cookie']=={'sid':'one'},b
                assert b['request']=={'q':['one','two'],'field':'secret'} and b['user']=='user' and b['password']=='pass',b
                assert b['body']==b['raw_again']=='field=secret' and b['method']=='POST',b
                assert (b['boot']==a['boot'])==(mode=='native'),b
                s,h,c=req()
                assert s==200 and not h['X-Private'] and not h['Set-Cookie'],(s,h,c)
                for k in ('get','post','cookie','request','files'):assert c[k]==[],c
                for k in ('auth','user','password','body','raw_again'):assert c[k]=='',c
                assert c['method']=='GET' and c['time']>=b['time'],c
                assert (c['boot']==b['boot'])==(mode=='native')
                s,h,d=req('/','PUT',{'Content-Type':'application/json'},b'{"private":1}')
                assert s==200 and d['body']==d['raw_again']=='{"private":1}' and d['post']==[],d
                multipart=b'--tensekai-fixture\r\nContent-Disposition: form-data; name="field"\r\n\r\nvalue\r\n--tensekai-fixture\r\nContent-Disposition: form-data; name="file"; filename="test.txt"\r\nContent-Type: text/plain\r\n\r\nprivate upload\r\n--tensekai-fixture--\r\n'
                upload_headers={'Content-Type':'multipart/form-data; boundary=tensekai-fixture'}
                s,h,u=req('/upload','POST',upload_headers,multipart)
                assert s==200 and u['valid'] and u['data']=='private upload' and u['field']=='value' and u['name']=='test.txt' and u['size']==14,(s,u)
                assert not pathlib.Path(u['tmp']).exists(),u
                assert (u['boot']==d['boot'])==(mode=='native'),u
                s,h,m=req('/move','POST',upload_headers,multipart)
                assert s==200 and m['valid'] and m['moved'] and not pathlib.Path(m['tmp']).exists(),m
                assert (app/'storage/logs/moved-upload').read_bytes()==b'private upload'
                s,h,clean=req()
                assert s==200 and clean['files']==[] and clean['post']==[] and clean['body']=='',clean
                assert (clean['boot']==m['boot']==u['boot'])==(mode=='native'),clean
                if mode=='native':
                    assert req('/retain-upload','POST',upload_headers,multipart)[0]==500
                    s,h,after=req();assert s==200 and after['boot']!=clean['boot'] and after['files']==[]
                    assert req('/retain-resource')[0]==500
                    s,h,after2=req();assert s==200 and after2['boot']!=after['boot']
                    s,h,output=req('/retain-output');assert s==200 and output['output'] and output['boot']==after2['boot']
                    s,h,after2=req();assert s==200 and after2['boot']!=output['boot']
                    assert req('/failure')[0]==500
                    s,h,e=req();assert s==200 and e['boot']!=after2['boot']
                    assert req('/retain','POST',{'Content-Type':'application/json'},b'private')[0]==500
                    s,h,f=req();assert s==200 and f['boot']!=e['boot'] and f['body']==''
                    # Real PHP dependency changes must reload without marker touch.
                    (app/'routes.php').write_text("<?php return 'route-two';")
                    for _ in range(100):
                        s,h,g=req()
                        if s==200 and g['route']=='route-two':break
                        time.sleep(.05)
                    else:raise AssertionError('automatic route reload missing')
                    assert g['boot']!=f['boot']
                    # Runtime log writes must not create a bootstrap loop.
                    (app/'storage/logs/app.log').write_text('runtime log')
                    time.sleep(.6)
                    s,h,hdata=req();assert s==200 and hdata['boot']==g['boot']
                    tmp=app/'new-marker';tmp.write_text('two');tmp.replace(marker)
                    for _ in range(100):
                        s,h,i=req()
                        if s==200 and i['boot']!=g['boot']:break
                        time.sleep(.05)
                    else:raise AssertionError('explicit marker reload missing')
                print('NATIVE_HTTP_MODE_OK',mode,flush=True)
            finally:
                if p.poll() is None:p.send_signal(signal.SIGINT)
                try:p.wait(timeout=20)
                except subprocess.TimeoutExpired:p.kill();p.wait()
                log.flush()
            assert p.returncode==0,p.returncode
        if mode=='native':
            assert 'TENSEKAI_NATIVE_OUTPUT_OWNER class=FixtureOutputOwner slot=0' in (OUT/(mode+'.log')).read_text()
print('TENSEKAI_NATIVE_HTTP_OK superglobals, SAPI, body, response, recycle and fallback',flush=True)
