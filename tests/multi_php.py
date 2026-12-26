#!/usr/bin/env python3
"""Exercise config-driven PHP-free master with two real native PHP children."""
import http.client,json,os,pathlib,signal,subprocess,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
MASTER=ROOT/'target/master/release/tensekai-kami'
RUNTIME=ROOT/'target/release/tensekai-runtime'
SECOND=ROOT/'target/php84/release/tensekai-runtime'
PORT=18143
with tempfile.TemporaryDirectory() as td:
    base=pathlib.Path(td)
    version=subprocess.check_output([str(RUNTIME),'--php-version'],text=True).strip()
    assert version=='8.5.13',version
    second=subprocess.check_output([str(SECOND),'--php-version'],text=True).strip()
    assert second=='8.4.28',second
    text=f'listen="127.0.0.1:{PORT}"\n[runtimes.php85]\nbinary={json.dumps(str(RUNTIME))}\nphp_version="{version}"\n[runtimes.php84]\nbinary={json.dumps(str(SECOND))}\nphp_version="{second}"\n'
    for host in ('one.test','two.test'):
        runtime_id='php85' if host=='one.test' else 'php84'
        ini=base/(host+'.ini');ini.write_text((ROOT/'php.ini').read_text()+'\nmemory_limit='+('96M' if host=='one.test' else '192M')+'\n')
        app=base/host;(app/'public').mkdir(parents=True)
        (app/'public/index.php').write_text('<?php echo json_encode(["pid"=>getmypid(),"version"=>PHP_VERSION,"memory"=>ini_get("memory_limit"),"site"=>getenv("TENSEKAI_TEST_SITE"),"master_secret"=>getenv("TENSEKAI_TEST_MASTER_ONLY")]);')
        cfg=base/f'{host}.toml'
        cfg.write_text(f'[server]\nlisten="127.0.0.1:{PORT}"\nphp_threads=2\nmax_inflight=16\nhosts=["{host}"]\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\n')
        text+=f'[[sites]]\nhosts=["{host}"]\nruntime_id="{runtime_id}"\nconfig={json.dumps(str(cfg))}\n[sites.env]\nTENSEKAI_TEST_SITE="{host}"\n'
    cfg=base/'master.toml';cfg.write_text(text)
    bad=base/'invalid.toml';bad.write_text(text.replace('hosts=["two.test"]','hosts=["one.test"]'))
    invalid=subprocess.run([str(MASTER),'--config',str(bad)],capture_output=True,timeout=8)
    assert invalid.returncode!=0 and b'duplicate site host' in invalid.stderr,invalid.stderr
    for bad_text,expected in [(text.replace('runtime_id="php85"','runtime_id="unknown"'),b'unknown PHP runtime id'),(text.replace('runtime_id="php85"','runtime_id="php85"\nruntime='+json.dumps(str(RUNTIME))),b'choose runtime or runtime_id'),(text.replace('TENSEKAI_TEST_SITE="one.test"','TENSEKAI_EXPECTED_PHP_VERSION="8.5.13"'),b'invalid worker env key')]:
        bad.write_text(bad_text)
        invalid=subprocess.run([str(MASTER),'--config',str(bad)],capture_output=True,timeout=8)
        assert invalid.returncode!=0 and expected in invalid.stderr,invalid.stderr
    bad.write_text(text.replace('php_version="'+version+'"','php_version="8.0.1"'))
    invalid=subprocess.run([str(MASTER),'--config',str(bad)],capture_output=True,timeout=20)
    assert invalid.returncode!=0 and b'embedded PHP version does not match registered runtime' in invalid.stderr,invalid.stderr
    logpath=base/'master.log'
    with logpath.open('wb') as log:
        p=subprocess.Popen([str(MASTER),'--config',str(cfg)],env=dict(os.environ,TENSEKAI_TEST_MASTER_ONLY='not-for-workers'),cwd=ROOT,stdout=log,stderr=subprocess.STDOUT)
        pids=[]
        try:
            for _ in range(300):
                if p.poll() is not None:raise RuntimeError(logpath.read_text())
                if 'TENSEKAI_HANDOFF_READY' in logpath.read_text():break
                time.sleep(.05)
            else:raise RuntimeError('master readiness timeout')
            assert 'TENSEKAI_MASTER_WORKERS_READY count=2' in logpath.read_text()
            for host in ('one.test','two.test'):
                c=http.client.HTTPConnection('127.0.0.1',PORT,timeout=5)
                try:
                    for _ in range(10):
                        c.request('GET','/',headers={'Host':host});r=c.getresponse()
                        assert r.status==200
                        d=json.loads(r.read())
                        assert d['site']==host and d['master_secret'] is False and d['version']==(version if host=='one.test' else second) and d['memory']==('96M' if host=='one.test' else '192M'),d
                        if not _:pids.append(d['pid'])
                        assert d['pid']==pids[-1] and d['pid']!=p.pid
                    c.request('GET','/',headers={'Host':'two.test' if host=='one.test' else 'one.test'})
                    r=c.getresponse();assert r.status==421;r.read()
                finally:c.close()
            assert len(set(pids))==2,pids
        finally:
            if p.poll() is None:p.send_signal(signal.SIGTERM)
            try:p.wait(timeout=20)
            except subprocess.TimeoutExpired:p.kill();p.wait()
        assert p.returncode==0,logpath.read_text()
        for pid in pids:assert not pathlib.Path(f'/proc/{pid}').exists(),pid
    print('TENSEKAI_REAL_MULTI_PHP_OK named runtime selection actual PHP version mismatch unknown id conflicting path reserved env distinct children',flush=True)
    print('TENSEKAI_TWO_VERSIONS_OK two supervised native workers config validation per-site env host veto graceful process cleanup',flush=True)
