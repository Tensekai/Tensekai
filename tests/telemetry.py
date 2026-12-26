#!/usr/bin/env python3
"""Request IDs, redaction, effective client, body bytes and status logging."""
import fcntl,http.client,json,os,pathlib,signal,socket,subprocess,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1];BIN=ROOT/'target/release/tensekai-runtime';PORT=18201
with tempfile.TemporaryDirectory(prefix='tensekai-log-') as td:
    base=pathlib.Path(td);app=base/'app';pub=app/'public';pub.mkdir(parents=True);logs=base/'logs';logs.mkdir(mode=0o700)
    (pub/'index.html').write_text('public')
    cfg=base/'site.toml';cfg.write_text(f'[server]\nlisten="127.0.0.1:{PORT}"\n[application]\nroot={json.dumps(str(app))}\n[access]\ntrusted_proxies=["127.0.0.1"]\nforwarded="x_forwarded_for"\ndeny=["192.0.2.99"]\n[logging]\ndirectory={json.dumps(str(logs))}\nqueue_capacity=64\nmax_file_mib=1\nkeep_files=2\nslow_ms=1\nmetrics=true\n')
    def get(path,headers=None,method='GET'):
        c=http.client.HTTPConnection('127.0.0.1',PORT,timeout=3)
        try:
            c.request(method,path,headers=headers or {});r=c.getresponse();return r.status,r.getheader('X-Request-ID'),r.read()
        finally:c.close()
    diagnostic=base/'diagnostic'
    with diagnostic.open('wb') as out:
        p=subprocess.Popen([str(BIN),'--config',str(cfg)],cwd=ROOT,stdout=out,stderr=subprocess.STDOUT)
        try:
            headers={'X-Forwarded-For':'192.0.2.7','Authorization':'Bearer SECRET-AUTH','Cookie':'token=SECRET-COOKIE','X-Request-ID':'SECRET-ID'}
            for _ in range(200):
                if p.poll() is not None:raise RuntimeError(diagnostic.read_text())
                try:
                    if get('/',headers)[0]==200:break
                except OSError:pass
                time.sleep(.05)
            else:raise AssertionError('readiness')
            s,id1,d=get('/?token=SECRET-QUERY',headers);assert s==200 and d==b'public' and id1!='SECRET-ID'
            s,id2,d=get('/SECRET-PATH',headers);assert s==404 and id1!=id2
            s,id3,d=get('/',headers,'HEAD');assert s==200 and not d and id3 not in (id1,id2)
            endpoints=list(logs.glob('m-*.sock'));assert len(endpoints)==1 and endpoints[0].stat().st_mode&0o077==0
            with socket.socket(socket.AF_UNIX,socket.SOCK_STREAM) as sock:
                sock.settimeout(3);sock.connect(str(endpoints[0]));sock.sendall(b'GET /metrics HTTP/1.1\r\nHost: local\r\n\r\n');data=b''
                while True:
                    chunk=sock.recv(8192)
                    if not chunk:break
                    data+=chunk
            assert b'200 OK' in data and b'tensekai_requests_started_total ' in data and b'tensekai_request_duration_seconds_bucket' in data and b'192.0.2.7' not in data
            assert get('/metrics',headers)[0]==404
            s,denied_id,d=get('/',{**headers,'X-Forwarded-For':'192.0.2.99'});assert s==403
        finally:
            if p.poll() is None:p.send_signal(signal.SIGTERM)
            p.wait(timeout=15)
        assert p.returncode==0,diagnostic.read_text()
    assert not list(logs.glob('m-*.sock'))
    data=''.join(x.read_text() for x in logs.glob('*.jsonl'))
    for secret in ('SECRET-AUTH','SECRET-COOKIE','SECRET-ID','SECRET-QUERY','SECRET-PATH'):assert secret not in data
    events=list(map(json.loads,data.splitlines()))
    rows={r['request_id']:r for r in events if 'status' in r}
    assert {'worker_started','worker_stopped'}<=set(r['event'] for r in events if r.get('kind')=='runtime')
    assert rows[id1]['status']==200 and rows[id1]['body_bytes']==6 and rows[id1]['effective_ip']=='192.0.2.7'
    assert rows[denied_id]['status']==403 and rows[denied_id]['effective_ip']=='192.0.2.99'
    assert rows[id2]['status']==404 and rows[id3]['outcome']=='complete' and rows[id3]['body_bytes']==0 and rows[id1]['outcome']=='complete'
    assert all(x.stat().st_mode&0o077==0 for x in logs.glob('*.jsonl'))
    # Metric-only generation must not create new JSONL files.
    before=set(logs.glob('*.jsonl'))
    cfg.write_text(cfg.read_text()+'access_log=false\n')
    with diagnostic.open('wb') as out:
        p=subprocess.Popen([str(BIN),'--config',str(cfg)],cwd=ROOT,stdout=out,stderr=subprocess.STDOUT)
        try:
            for _ in range(200):
                if p.poll() is not None:raise RuntimeError(diagnostic.read_text())
                try:
                    if get('/',headers)[0]==200:break
                except OSError:pass
                time.sleep(.05)
            else:raise AssertionError('metrics-only readiness')
            assert len(list(logs.glob('m-*.sock')))==1
            assert set(logs.glob('*.jsonl'))==before
        finally:
            if p.poll() is None:p.send_signal(signal.SIGTERM)
            p.wait(timeout=15)
        assert p.returncode==0,diagnostic.read_text()
    # Retention must not delete active files, foreign names or symlinks.
    cfg.write_text(cfg.read_text().replace('access_log=false\n','')+'history_files=1\n')
    old=[]
    for i in range(4):
        name=logs/f'access-999-{"a"*32}-{i}.jsonl'
        name.write_text('{}\n');name.chmod(0o600);os.utime(name,(100+i,100+i));old.append(name)
    foreign=logs/'unrelated.jsonl';foreign.write_text('keep')
    link=logs/f'access-999-{"b"*32}-0.jsonl';link.symlink_to(foreign)
    locked=old[0].open('rb');fcntl.flock(locked,fcntl.LOCK_EX|fcntl.LOCK_NB)
    with diagnostic.open('wb') as out:
        p=subprocess.Popen([str(BIN),'--config',str(cfg)],cwd=ROOT,stdout=out,stderr=subprocess.STDOUT)
        try:
            for _ in range(200):
                if p.poll() is not None:raise RuntimeError(diagnostic.read_text())
                try:
                    if get('/',headers)[0]==200:break
                except OSError:pass
                time.sleep(.05)
            else:raise AssertionError('retention readiness')
            assert old[0].exists() and not any(x.exists() for x in old[1:]) and foreign.exists() and link.is_symlink()
        finally:
            if p.poll() is None:p.send_signal(signal.SIGTERM)
            p.wait(timeout=15);locked.close()
        assert p.returncode==0,diagnostic.read_text()
    # PHP SAPI diagnostics are correlated without storing raw message text.
    php_logs=base/'php-logs';php_logs.mkdir(mode=0o700)
    (pub/'index.html').unlink()
    (pub/'index.php').write_text('<?php error_log("SECRET-PHP-DIAGNOSTIC"); echo $_SERVER["TENSEKAI_REQUEST_ID"];')
    cfg.write_text(cfg.read_text().replace(str(logs),str(php_logs))+f'[php]\nini={json.dumps(str(ROOT/"php.ini"))}\n')
    with diagnostic.open('wb') as out:
        p=subprocess.Popen([str(BIN),'--config',str(cfg)],cwd=ROOT,stdout=out,stderr=subprocess.STDOUT)
        try:
            for _ in range(200):
                if p.poll() is not None:raise RuntimeError(diagnostic.read_text())
                try:
                    s,rid,body=get('/',headers)
                    if s==200:break
                except OSError:pass
                time.sleep(.05)
            else:raise AssertionError('PHP logging readiness')
            assert body.decode()==rid
        finally:
            if p.poll() is None:p.send_signal(signal.SIGTERM)
            p.wait(timeout=15)
        assert p.returncode==0,diagnostic.read_text()
    data=''.join(x.read_text() for x in php_logs.glob('*.jsonl'))
    assert 'SECRET-PHP-DIAGNOSTIC' not in data
    assert any(e.get('event')=='php_diagnostic' and e.get('request_id')==rid for e in map(json.loads,data.splitlines())),data
    assert 'SECRET-PHP-DIAGNOSTIC' not in diagnostic.read_text()
    cfg.write_text(cfg.read_text().replace(str(php_logs),str(logs)))
    logs.chmod(0o755)
    assert subprocess.run([str(BIN),'--check-config',str(cfg)],capture_output=True,timeout=10).returncode!=0
print('TENSEKAI_TELEMETRY_OK',flush=True)
