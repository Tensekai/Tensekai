#!/usr/bin/env python3
"""Real exit/die and shutdown callbacks on repeated HTTP requests."""
import pathlib,tempfile,subprocess,time,http.client,json,os,signal,shutil,socket
ROOT=pathlib.Path(__file__).resolve().parents[1]
OUT=ROOT/'benchmark-results/native-termination';OUT.mkdir(parents=True,exist_ok=True)
with tempfile.TemporaryDirectory() as td:
    base=pathlib.Path(td);app=base/'app';(app/'public').mkdir(parents=True)
    shutil.copy(ROOT/'compat/tensekai.php',app/'compat.php')
    (app/'.tensekai-generation').write_text('one')
    (app/'public/index.php').write_text(r'''<?php
require_once dirname(__DIR__).'/compat.php';
$boot=tensekai_run_once(static function(){
    register_shutdown_function(static function(){
        echo '|boot-shutdown:'.($_GET['id']??'none');
    });
    return bin2hex(random_bytes(8));
});
tensekai_on_request(static function() use($boot){
    header('X-Boot: '.$boot);
    $path=parse_url($_SERVER['REQUEST_URI'],PHP_URL_PATH);
    if ($path==='/exit'){
        register_shutdown_function(static fn($v)=>print('|request-shutdown:'.$v),$_GET['id']??'none');
        http_response_code(202);
        try { exit('exit-body'); } catch(Throwable $e){echo 'caught';}
        echo 'unreachable';
    }
    if ($path==='/die') {echo 'die-body';die();}
    if ($path==='/numeric-exit') {echo 'numeric-body';exit(7);}
    if ($path==='/shutdown-exit'){
        register_shutdown_function(static function(){exit('|shutdown-exit');});
        register_shutdown_function(static fn()=>print('|unreachable'));
        echo 'body';return;
    }
    if ($path==='/append'){
        register_shutdown_function(static function(){
            echo '|first';
            register_shutdown_function(static fn()=>print('|second'));
        });
        echo 'body';return;
    }
    if ($path==='/warning'){
        @trigger_error('private warning',E_USER_WARNING);
        echo error_get_last()['message']??'missing';
        return;
    }
    if ($path==='/failure') throw new RuntimeException('fixture failure');
    echo error_get_last()===null?'clean':'dirty';
},native_http:true);
''')
    env=dict(os.environ);env.pop('TENSEKAI_EXPERIMENTAL_PERSISTENT_BOOTSTRAP',None)
    for mode in ('classic','native'):
        with socket.socket() as sk:
            sk.bind(('127.0.0.1',0));port=sk.getsockname()[1]
        cfg=base/(mode+'.toml')
        cfg.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=1\nmax_inflight=16\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ROOT/"php.ini"))}\npersistent={str(mode=="native").lower()}\n')
        with (OUT/(mode+'.log')).open('wb') as log:
            proc=subprocess.Popen([str(ROOT/'target/release/tensekai-runtime'),'--config',str(cfg)],cwd=ROOT,env=env,stdout=log,stderr=subprocess.STDOUT)
            def req(path):
                conn=http.client.HTTPConnection('127.0.0.1',port,timeout=5)
                try:
                    conn.request('GET',path);r=conn.getresponse()
                    return r.status,r.getheader('X-Boot'),r.read().decode()
                finally:conn.close()
            try:
                for _ in range(100):
                    assert proc.poll() is None,(mode,proc.returncode)
                    try:s,boot,b=req('/');assert (s,b)==(200,'clean|boot-shutdown:none');break
                    except OSError:time.sleep(.1)
                else:raise AssertionError('server not ready')
                checks=[('/exit?id=alpha',202,'exit-body|boot-shutdown:alpha|request-shutdown:alpha'),
                    ('/die',200,'die-body|boot-shutdown:none'),('/shutdown-exit',200,'body|boot-shutdown:none|shutdown-exit'),
                    ('/append',200,'body|boot-shutdown:none|first|second'),('/warning',200,'private warning|boot-shutdown:none'),
                    ('/',200,'clean|boot-shutdown:none'),('/exit?id=beta',202,'exit-body|boot-shutdown:beta|request-shutdown:beta'),
                    ('/',200,'clean|boot-shutdown:none')]
                for path,status,body in checks:
                    s,k,b=req(path);assert (s,b)==(status,body),(mode,path,s,b)
                    assert (k==boot)==(mode=='native'),(mode,path,k,boot)
                if mode=='native':
                    s,k,b=req('/numeric-exit');assert (s,k,b)==(200,boot,'numeric-body|boot-shutdown:none'),(s,k,b)
                    assert req('/failure')[0]==500
                    s,k,b=req('/');assert s==200 and k!=boot and b=='clean|boot-shutdown:none',(s,k,b)
                print('TENSEKAI_NATIVE_TERMINATION_MODE_OK',mode,flush=True)
            finally:
                if proc.poll() is None:proc.send_signal(signal.SIGINT)
                try:proc.wait(timeout=20)
                except subprocess.TimeoutExpired:proc.kill();proc.wait()
            assert proc.returncode==0,(mode,proc.returncode)
print('TENSEKAI_NATIVE_TERMINATION_OK exit, die, shutdown order, dynamic callbacks and error isolation',flush=True)
