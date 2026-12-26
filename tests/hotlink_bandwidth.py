#!/usr/bin/env python3
import http.client,json,pathlib,signal,subprocess,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1];RUNTIME=ROOT/'target/release/tensekai-runtime';PORT=18199
with tempfile.TemporaryDirectory(prefix='tensekai-hotlink-') as td:
    base=pathlib.Path(td);app=base/'app';pub=app/'public';pub.mkdir(parents=True);(pub/'index.html').write_text('public')
    (pub/'assets').mkdir();(pub/'assets'/'data.txt').write_bytes(b'x'*8192)
    cfg=base/'worker.toml';orig=f'[server]\nlisten="127.0.0.1:{PORT}"\n[application]\nroot={json.dumps(str(app))}\n'
    cfg.write_text(orig+'[access.hotlink]\nprefixes=["/assets/"]\nallowed_hosts=["example.test"]\nallow_missing=false\n[access.bandwidth]\nbytes_per_second=8192\n')
    def get(path='/',referer=None,method='GET'):
        c=http.client.HTTPConnection('127.0.0.1',PORT,timeout=5)
        try:
            c.request(method,path,headers={'Referer':referer} if referer else {});r=c.getresponse();return r.status,{k.lower():v for k,v in r.getheaders()},r.read()
        finally:c.close()
    log=base/'run.log'
    with log.open('wb') as out:
        proc=subprocess.Popen([str(RUNTIME),'--config',str(cfg)],cwd=ROOT,stdout=out,stderr=subprocess.STDOUT)
        try:
            for _ in range(200):
                if proc.poll() is not None:raise RuntimeError(log.read_text())
                try:
                    if get()[0]==200:break
                except OSError:pass
                time.sleep(.05)
            else:raise RuntimeError('readiness timeout')
            path='/assets/data.txt'
            for ref in (None,'https://evil.test/','https://example.test.evil.test/'):
                s,h,d=get(path,ref);assert s==403 and h['cache-control']=='no-store'
            start=time.monotonic()
            s,h,d=get(path,'https://example.test/page')
            assert s==200 and d==b'x'*8192 and h['content-length']=='8192' and h['cache-control']=='private, no-store'
            assert time.monotonic()-start>=.85
            s,h,d=get(path,'https://example.test/page','HEAD')
            assert s==200 and not d and h['content-length']=='8192'
        except Exception:print(log.read_text(),flush=True);raise
        finally:
            if proc.poll() is None:proc.send_signal(signal.SIGTERM)
            try:proc.wait(timeout=15)
            except subprocess.TimeoutExpired:proc.kill();proc.wait()
        assert proc.returncode==0,log.read_text()
    for extra in ['[access.hotlink]\nprefixes=["/assets"]\nallowed_hosts=["example.test"]','[access.hotlink]\nprefixes=["/assets/"]\nallowed_hosts=["*.test"]','[access.bandwidth]\nbytes_per_second=1']:
        cfg.write_text(orig+extra+'\n');assert subprocess.run([str(RUNTIME),'--check-config',str(cfg)],capture_output=True,timeout=10).returncode!=0,extra
print('TENSEKAI_HOTLINK_BANDWIDTH_OK',flush=True)
