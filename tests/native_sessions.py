#!/usr/bin/env python3
"""PHP native files sessions: identity, cookies, lock release, INI reset."""
import pathlib,tempfile,subprocess,time,http.client,json,os,signal,shutil,socket
ROOT=pathlib.Path(__file__).resolve().parents[1]
OUT=ROOT/'benchmark-results/native-sessions';OUT.mkdir(parents=True,exist_ok=True)
with tempfile.TemporaryDirectory() as td:
    base=pathlib.Path(td);app=base/'app';(app/'public').mkdir(parents=True)
    sessions=base/'sessions';sessions.mkdir()
    shutil.copy(ROOT/'compat/tensekai.php',app/'compat.php')
    (app/'.tensekai-generation').write_text('one')
    (app/'public/index.php').write_text(r'''<?php
require_once dirname(__DIR__).'/compat.php';
$boot=tensekai_run_once(static fn()=>bin2hex(random_bytes(8)));
tensekai_on_request(static function() use($boot){
    $path=parse_url($_SERVER['REQUEST_URI'],PHP_URL_PATH);
    header('Content-Type: application/json');
    if ($path==='/probe') {
        echo json_encode(['boot'=>$boot,'id'=>session_id(),'name'=>session_name(),
            'status'=>session_status(),'session'=>$_SESSION??null,'secure'=>ini_get('session.cookie_secure')]);return;
    }
    if ($path==='/custom') session_name('CUSTOM');
    if ($path==='/secure') session_set_cookie_params(['secure'=>true,'httponly'=>true]);
    if (!session_start()) throw new RuntimeException('session start failed');
    if ($path==='/set'||$path==='/secure'||$path==='/custom') $_SESSION['identity']=$_GET['identity']??'';
    if ($path==='/regenerate') {
        if(!session_regenerate_id(true)) throw new RuntimeException('regenerate failed');
    }
    if ($path==='/failure') {$_SESSION['identity']='not-committed';throw new RuntimeException('expected failure');}
    $row=['boot'=>$boot,'id'=>session_id(),'identity'=>$_SESSION['identity']??null,'name'=>session_name()];
    if ($path==='/close') session_write_close();
    if ($path==='/abort') {$_SESSION['identity']='aborted';session_abort();}
    if ($path==='/destroy') session_destroy();
    echo json_encode($row);
},native_http:true);
''')
    ini=base/'php.ini'
    ini.write_text((ROOT/'php.ini').read_text()+f'\nsession.save_handler=files\nsession.save_path="{sessions}"\nsession.use_only_cookies=1\nsession.use_strict_mode=1\nsession.use_trans_sid=0\nsession.auto_start=0\nsession.cookie_secure=0\nsession.gc_probability=0\n')
    env=dict(os.environ);env.pop('TENSEKAI_EXPERIMENTAL_PERSISTENT_BOOTSTRAP',None)
    for mode in ('classic','native'):
        with socket.socket() as sk:
            sk.bind(('127.0.0.1',0));port=sk.getsockname()[1]
        cfg=base/(mode+'.toml')
        cfg.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=1\nmax_inflight=16\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\npersistent={str(mode=="native").lower()}\n')
        with (OUT/(mode+'.log')).open('wb') as log:
            proc=subprocess.Popen([str(ROOT/'target/release/tensekai-runtime'),'--config',str(cfg)],cwd=ROOT,env=env,stdout=log,stderr=subprocess.STDOUT)
            def req(path,cookie=None):
                conn=http.client.HTTPConnection('127.0.0.1',port,timeout=5)
                try:
                    conn.request('GET',path,headers={'Cookie':cookie} if cookie else {})
                    r=conn.getresponse();data=r.read()
                    return r.status,r.headers,json.loads(data) if r.status==200 else data
                finally:conn.close()
            def ok(path,cookie=None):
                s,h,d=req(path,cookie);assert s==200,(mode,s,d);return h,d
            def sid(h):
                v=h.get('Set-Cookie');assert v,v;return v.split(';',1)[0]
            try:
                for _ in range(100):
                    assert proc.poll() is None,(mode,proc.returncode)
                    try:_,p=ok('/probe');break
                    except OSError:time.sleep(.1)
                else:raise AssertionError('server not ready')
                ha,a=ok('/set?identity=alpha');ca=sid(ha)
                hb,b=ok('/set?identity=beta');cb=sid(hb)
                assert a['id']!=b['id'] and ca!=cb,(a,b)
                for cookie,identity in ((ca,'alpha'),(cb,'beta'),(ca,'alpha')):
                    _,r=ok('/close',cookie);assert r['identity']==identity,r
                    if mode=='native':assert r['boot']==p['boot'],r
                _,anon=ok('/read');assert anon['identity'] is None,anon
                _,clean=ok('/probe');assert clean['id']=='' and clean['session'] is None and clean['status']==1 and clean['name']=='PHPSESSID',clean
                hc,c=ok('/custom?identity=custom');assert sid(hc).startswith('CUSTOM='),hc
                hs,s=ok('/secure?identity=secure');assert 'secure' in hs.get('Set-Cookie').lower(),hs
                _,clean=ok('/probe');assert clean['name']=='PHPSESSID' and clean['secure'] in ('0',''),clean
                ok('/abort',ca);_,r=ok('/read',ca);assert r['identity']=='alpha',r
                hr,r=ok('/regenerate',ca);new=sid(hr);assert new!=ca and r['identity']=='alpha',r
                _,r=ok('/read',new);assert r['identity']=='alpha',r
                _,r=ok('/read',ca);assert r['identity'] is None,r
                if mode=='native':
                    assert req('/failure',new)[0]==500
                    _,r=ok('/read',new);assert r['identity']=='alpha' and r['boot']!=p['boot'],r
                ok('/destroy',new);_,r=ok('/read',new);assert r['identity'] is None,r
                _,r=ok('/read',cb);assert r['identity']=='beta',r
                print('TENSEKAI_NATIVE_SESSION_MODE_OK',mode,flush=True)
            finally:
                if proc.poll() is None:proc.send_signal(signal.SIGINT)
                try:proc.wait(timeout=20)
                except subprocess.TimeoutExpired:proc.kill();proc.wait()
            assert proc.returncode==0,(mode,proc.returncode)
print('TENSEKAI_NATIVE_SESSIONS_OK files, cookie isolation, save/close/abort/regenerate/destroy, INI restore',flush=True)
