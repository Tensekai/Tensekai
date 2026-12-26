#!/usr/bin/env python3
"""Real connection transfer and per-request host isolation, trusted loopback only."""
import http.client,os,pathlib,socket,subprocess,signal,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
BIN=ROOT/'target/release/tensekai-runtime'
MASTER=ROOT/'target/master/release/tensekai-kami'
PORT=18141
def stop(p):
    if p.poll() is None:p.send_signal(signal.SIGTERM)
    try:p.wait(timeout=15)
    except subprocess.TimeoutExpired:p.kill();p.wait()
    assert p.returncode==0,p.returncode
with tempfile.TemporaryDirectory() as td:
    base=pathlib.Path(td); procs=[]; logs=[]; master_ends=[]; pairs=[]
    try:
        for i,host in enumerate(('a.test','b.test')):
            app=base/str(i);(app/'public').mkdir(parents=True)
            (app/'public/index.php').write_text('<?php echo json_encode(["site"=>"'+host+'","remote"=>$_SERVER["REMOTE_ADDR"],"port"=>$_SERVER["SERVER_PORT"],"body"=>file_get_contents("php://input")]);')
            cfg=base/f'{i}.toml';cfg.write_text(f'[server]\nlisten="127.0.0.1:{PORT}"\nphp_threads=2\nmax_inflight=16\nhosts=["{host}"]\n[application]\nroot="{app}"\n[php]\nini="{ROOT/"php.ini"}"\n')
            a,b=socket.socketpair(socket.AF_UNIX,socket.SOCK_DGRAM);pairs.extend((a,b));master_ends.append(a)
            log=(base/f'{i}.log').open('wb');logs.append(log)
            p=subprocess.Popen([str(BIN),'--handoff-fd',str(b.fileno()),'--config',str(cfg)],pass_fds=(b.fileno(),),cwd=ROOT,stdout=log,stderr=subprocess.STDOUT)
            procs.append(p);b.close()
        for i,p in enumerate(procs):
            for _ in range(150):
                if p.poll() is not None:raise RuntimeError((base/f'{i}.log').read_text())
                if 'TENSEKAI_HANDOFF_WORKER_READY' in (base/f'{i}.log').read_text():break
                time.sleep(.05)
            else:raise RuntimeError('worker readiness')
        log=(base/'master.log').open('wb');logs.append(log)
        p=subprocess.Popen([str(MASTER),'handoff-dispatch',f'127.0.0.1:{PORT}',*[f'{host}={s.fileno()}' for host,s in zip(('a.test','b.test'),master_ends)]],pass_fds=tuple(s.fileno() for s in master_ends),cwd=ROOT,stdout=log,stderr=subprocess.STDOUT)
        procs.append(p)
        for a in master_ends:a.close()
        for _ in range(150):
            assert p.poll() is None
            if 'TENSEKAI_HANDOFF_READY' in (base/'master.log').read_text():break
            time.sleep(.05)
        else:raise RuntimeError('master readiness')
        import json
        def request(conn,host,body=None):
            conn.request('POST' if body is not None else 'GET','/',body=body,headers={'Host':host})
            r=conn.getresponse();return r.status,r.read()
        for host in ('a.test','b.test'):
            c=http.client.HTTPConnection('127.0.0.1',PORT,timeout=4)
            try:
                for i in range(20):
                    status,body=request(c,host,b'payload' if i%2 else None)
                    assert status==200,(status,body)
                    assert json.loads(body)=={'site':host,'remote':'127.0.0.1','port':str(PORT),'body':'payload' if i%2 else ''}
                assert c.sock is not None
                status,body=request(c,'b.test' if host=='a.test' else 'a.test')
                assert status==421,(status,body)
            finally:c.close()
        # A fragmented header is classified without consuming its bytes.
        with socket.create_connection(('127.0.0.1',PORT),timeout=4) as c:
            c.sendall(b'GET / HTTP/1.1\r\nHo');time.sleep(.05);c.sendall(b'st: a.test\r\nConnection: close\r\n\r\n')
            data=b''
            while True:
                chunk=c.recv(4096)
                if not chunk:break
                data+=chunk
            assert b'200 OK' in data and b'"site":"a.test"' in data,data
        for raw in (b'GET / HTTP/1.1\r\nHost: unknown.test\r\n\r\n',b'GET / HTTP/1.1\r\nHost: a.test\r\nHost: b.test\r\n\r\n',b'GET http://a.test/ HTTP/1.1\r\nHost: a.test\r\n\r\n'):
            with socket.create_connection(('127.0.0.1',PORT),timeout=4) as c:
                c.sendall(raw)
                try:assert c.recv(4096)==b''
                except ConnectionResetError:pass
        # Once accepted, connection does not depend on the dispatch process.
        c=http.client.HTTPConnection('127.0.0.1',PORT,timeout=4)
        try:
            assert request(c,'a.test')[0]==200
            stop(procs.pop())
            assert request(c,'a.test')[0]==200
        finally:c.close()
        print('TENSEKAI_HANDOFF_OK two sites same connection host veto fragmented header original peer body master exit',flush=True)
    finally:
        for p in reversed(procs):
            try:stop(p)
            except AssertionError:print('process failed',p.returncode);raise
        for a in pairs:a.close()
        for log in logs:log.close()
