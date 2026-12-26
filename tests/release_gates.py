#!/usr/bin/env python3
"""Classic hot deployment; host validation; resident deadlines and multiworker isolation."""
import concurrent.futures,http.client,json,os,pathlib,signal,subprocess,tempfile,time,shutil
ROOT=pathlib.Path(__file__).resolve().parents[1]
BIN=ROOT/'target/release/tensekai-runtime'
with tempfile.TemporaryDirectory() as td:
    base=pathlib.Path(td);app=base/'app';(app/'public').mkdir(parents=True)
    index=app/'public/index.php'
    ini=base/'php.ini';ini.write_text((ROOT/'php.ini').read_text().replace('max_execution_time=30','max_execution_time=1'))
    cfg=base/'app.toml'
    def config(persistent):
        cfg.write_text(f'[server]\nlisten="127.0.0.1:18107"\nphp_threads=4\nmax_inflight=64\nhosts=["fixture.test"]\n[application]\nroot="app"\n[php]\nini="php.ini"\npersistent={str(persistent).lower()}\n')
    def get(path='/',host='fixture.test',token=None):
        c=http.client.HTTPConnection('127.0.0.1',18107,timeout=8)
        try:
            headers={'Host':host}
            if token is not None:headers['Authorization']='Bearer '+token
            c.request('GET',path,headers=headers)
            r=c.getresponse();data=r.read()
            return r.status,data
        finally:c.close()
    def run(fn):
        assert subprocess.run([str(BIN),'--check-config',str(cfg)],capture_output=True,timeout=5).returncode==0
        with (base/'server.log').open('wb') as log:
            p=subprocess.Popen([str(BIN),'--config',str(cfg)],cwd=ROOT,stdout=log,stderr=subprocess.STDOUT)
            try:
                for _ in range(100):
                    if p.poll() is not None:raise RuntimeError((base/'server.log').read_text())
                    try:
                        assert get()[0]==200;break
                    except OSError:time.sleep(.1)
                else:raise RuntimeError('not ready')
                fn()
            finally:
                if p.poll() is None:p.send_signal(signal.SIGTERM)
                try:p.wait(timeout=25)
                except subprocess.TimeoutExpired:p.kill();p.wait()
            assert p.returncode==0,(p.returncode,(base/'server.log').read_text())
    index.write_text('<?php echo "before";')
    (app/'public/plain.css').write_text('body{}')
    config(False)
    def classic():
        assert get()==(200,b'before')
        assert get(host='unknown.test')[0]==421
        assert get('/plain.css',host='unknown.test')[0]==421
        # OPcache compares seconds, so ensure a different mtime.
        time.sleep(1.1)
        tmp=app/'public/index.new';tmp.write_text('<?php echo "after";');tmp.replace(index)
        assert get()==(200,b'after')
    run(classic)
    shutil.copy(ROOT/'compat/tensekai.php',app/'compat.php')
    (app/'.tensekai-generation').write_text('initial')
    index.write_text(r'''<?php
require dirname(__DIR__).'/compat.php';
$boot=tensekai_run_once(static fn()=>bin2hex(random_bytes(8)));
tensekai_on_request(static function(array $r) use($boot):array{
    if (parse_url($r['uri'], PHP_URL_PATH)==='/busy') {
        $end=hrtime(true)+35_000_000;
        while(hrtime(true)<$end){}
    }
    return ['status'=>200,'headers'=>['Content-Type: application/json'],
      'body'=>json_encode(['boot'=>$boot,'auth'=>$r['server']['HTTP_AUTHORIZATION']??'','query'=>$r['query']])];
});
''')
    config(True)
    def persistent():
        # Worker timeout must apply per callback, not accumulated CPU or idle time.
        time.sleep(1.2)
        def job(i):
            auth='canary-'+str(i) if i%2 else None
            status,body=get('/busy?i='+str(i),token=auth)
            assert status==200,(status,body)
            value=json.loads(body)
            assert value['auth']==('Bearer '+auth if auth else '') and value['query']=='i='+str(i),value
            return value['boot']
        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
            boots=set(pool.map(job,range(240)))
        assert 2<=len(boots)<=4,boots
        # Larger fast concurrent pass; all responses carry exactly their own input.
        def quick(i):
            status,body=get('/?i='+str(i),token='fast-'+str(i))
            assert status==200
            v=json.loads(body)
            assert v['query']=='i='+str(i) and v['auth']=='Bearer fast-'+str(i)
        with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:list(pool.map(quick,range(4000)))
        assert json.loads(get()[1])['auth']==''
    run(persistent)
    print('TENSEKAI_RELEASE_GATES_OK classic atomic hot deploy host allowlist multiworker deadline isolation 4240 requests')
