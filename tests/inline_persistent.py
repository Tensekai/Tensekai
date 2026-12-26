#!/usr/bin/env python3
"""Same public index on persistent Tensekai, classic Tensekai and stock PHP."""
import pathlib,tempfile,subprocess,time,http.client,json,os,signal,shutil
ROOT=pathlib.Path(__file__).resolve().parents[1]
OUT=ROOT/'benchmark-results/inline-persistent';OUT.mkdir(parents=True,exist_ok=True)
with tempfile.TemporaryDirectory() as td:
    base=pathlib.Path(td);app=base/'app';(app/'public').mkdir(parents=True)
    shutil.copy(ROOT/'compat/tensekai.php',app/'compat.php')
    marker=app/'.tensekai-generation';marker.write_text('one')
    (app/'public/index.php').write_text(r'''<?php
require_once dirname(__DIR__).'/compat.php';
$state=tensekai_run_once(static fn()=>[
    'boot'=>bin2hex(random_bytes(8)),
    'generation'=>file_get_contents(dirname(__DIR__).'/.tensekai-generation'),
]);
tensekai_on_request(static function(array $r) use ($state):array {
    if ($r['uri']==='/failure') throw new RuntimeException('expected');
    $q=[];parse_str($r['query'],$q);
    return ['status'=>200,'headers'=>['Content-Type: application/json','X-Request: '.($r['server']['HTTP_X_REQUEST']??'none')],
      'body'=>json_encode($state+['auth'=>$r['server']['HTTP_AUTHORIZATION']??'','query'=>$q,'body'=>$r['body']])];
});
''')
    env=dict(os.environ)
    env.pop('TENSEKAI_EXPERIMENTAL_PERSISTENT_BOOTSTRAP',None)
    for mode,port in [('inline',18094),('classic',18095),('stock',18096)]:
        cfg=base/(mode+'.toml')
        cfg.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=1\nmax_inflight=16\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ROOT/"php.ini"))}\npersistent={str(mode=="inline").lower()}\n')
        args=[str(ROOT/'target/release/tensekai-runtime'),'--config',str(cfg)]
        if mode=='stock':
            args=[str(ROOT/'.build/php/bin/php'),'-n','-S',f'127.0.0.1:{port}','-t',str(app/'public'),str(app/'public/index.php')]
        with (OUT/(mode+'.log')).open('wb') as log:
            p=subprocess.Popen(args,cwd=ROOT,env=env,stdout=log,stderr=subprocess.STDOUT)
            def get(path,headers=None,body=None):
                c=http.client.HTTPConnection('127.0.0.1',port,timeout=5)
                try:
                    c.request('POST' if body is not None else 'GET',path,body=body,headers=headers or {})
                    r=c.getresponse();data=r.read()
                    return r.status,r.headers,json.loads(data) if r.status==200 else data
                finally:c.close()
            try:
                for _ in range(100):
                    assert p.poll() is None,p.returncode
                    try:
                        s,h,a=get('/');assert s==200,(mode,s,a);break
                    except OSError:time.sleep(.1)
                else:raise RuntimeError('not ready')
                s,h,b=get('/?secret=one',{'Authorization':'Bearer secret','X-Request':'one'},b'body')
                assert s==200 and b['auth']=='Bearer secret' and b['query']=={'secret':'one'} and b['body']=='body',b
                assert h['X-Request']=='one'
                assert (b['boot']==a['boot'])==(mode=='inline'),(mode,a,b)
                s,h,c=get('/')
                assert s==200 and c['auth']=='' and c['query']==[] and c['body']=='' and h['X-Request']=='none'
                assert (c['boot']==b['boot'])==(mode=='inline')
                if mode=='inline':
                    new=app/'new-marker';new.write_text('two');new.replace(marker)
                    for _ in range(100):
                        s,h,d=get('/')
                        if s==200 and d['boot']!=c['boot'] and d['generation']=='two':break
                        time.sleep(.05)
                    else:raise AssertionError('background marker reload missing')
                    assert get('/failure')[0]==500
                    s,h,e=get('/')
                    assert s==200 and e['boot']!=d['boot']
                print('INLINE_PERSISTENT_MODE_OK',mode,flush=True)
            finally:
                if p.poll() is None:p.send_signal(signal.SIGINT)
                try:p.wait(timeout=20)
                except subprocess.TimeoutExpired:p.kill();p.wait()
            if mode!='stock':assert p.returncode==0,p.returncode
print('TENSEKAI_INLINE_PERSISTENT_OK same index native and portable fallback',flush=True)
