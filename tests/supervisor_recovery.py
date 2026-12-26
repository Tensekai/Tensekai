#!/usr/bin/env python3
"""Crash recovery, site independence, bounded restart and no stale routing."""
import http.client,json,os,pathlib,signal,subprocess,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
MASTER=ROOT/'target/master/release/tensekai-kami'
WORKER=ROOT/'target/release/tensekai-runtime'
PORT=18149
with tempfile.TemporaryDirectory() as td:
    base=pathlib.Path(td)
    config=f'listen="127.0.0.1:{PORT}"\nrestart_workers=true\n'
    for host in ('a.test','b.test'):
        app=base/host;(app/'public').mkdir(parents=True)
        (app/'public/index.php').write_text('<?php echo json_encode(["site"=>'+json.dumps(host)+',"pid"=>getmypid()]);')
        cfg=base/f'{host}.toml'
        cfg.write_text(f'[server]\nlisten="127.0.0.1:{PORT}"\nphp_threads=2\nmax_inflight=16\nhosts=["{host}"]\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ROOT/"php.ini"))}\n')
        config+=f'[[sites]]\nhosts=["{host}"]\nruntime={json.dumps(str(WORKER))}\nconfig={json.dumps(str(cfg))}\n'
    cfg=base/'master.toml';cfg.write_text(config)
    logfile=base/'master.log'
    def get(host):
        c=http.client.HTTPConnection('127.0.0.1',PORT,timeout=.5)
        try:
            c.request('GET','/',headers={'Host':host});r=c.getresponse()
            assert r.status==200
            d=json.loads(r.read());assert d['site']==host
            return d['pid']
        finally:c.close()
    with logfile.open('wb') as log:
        p=subprocess.Popen([str(MASTER),'--config',str(cfg)],cwd=ROOT,stdout=log,stderr=subprocess.STDOUT)
        seen=set()
        try:
            for _ in range(400):
                if p.poll() is not None:raise RuntimeError(logfile.read_text())
                if 'TENSEKAI_HANDOFF_READY' in logfile.read_text():break
                time.sleep(.05)
            else:raise RuntimeError('master readiness timeout')
            a=get('a.test');b=get('b.test');seen.update((a,b))
            for i in range(5):
                old=a;os.kill(old,signal.SIGKILL)
                deadline=time.monotonic()+15
                while time.monotonic()<deadline:
                    assert p.poll() is None and get('b.test')==b
                    try:
                        a=get('a.test')
                        if a!=old:break
                    except (OSError,http.client.HTTPException):pass
                    time.sleep(.05)
                else:raise RuntimeError('worker did not restart')
                seen.add(a)
                assert not pathlib.Path(f'/proc/{old}').exists()
            os.kill(a,signal.SIGKILL)
            time.sleep(1)
            for _ in range(20):
                assert get('b.test')==b
                try:
                    get('a.test')
                    raise AssertionError('unexpected sixth restart')
                except (OSError,http.client.HTTPException):pass
                time.sleep(.05)
            assert logfile.read_text().count('TENSEKAI_WORKER_RESTART pid=')==5,logfile.read_text()
        finally:
            if p.poll() is None:p.send_signal(signal.SIGTERM)
            try:p.wait(timeout=20)
            except subprocess.TimeoutExpired:p.kill();p.wait()
        assert p.returncode==0,logfile.read_text()
        for pid in seen:assert not pathlib.Path(f'/proc/{pid}').exists(),pid
    print('TENSEKAI_SUPERVISOR_RECOVERY_OK five readiness-gated restarts crash circuit breaker unaffected second site and graceful shutdown',flush=True)
