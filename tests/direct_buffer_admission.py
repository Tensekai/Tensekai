#!/usr/bin/env python3
"""Direct origin admission must follow buffered response ownership."""
import http.client,pathlib,signal,socket,subprocess,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
BIN=ROOT/'target/release/tensekai-runtime'
SIZE=12*1024*1024
PORT=18126
with tempfile.TemporaryDirectory() as td:
    base=pathlib.Path(td);app=base/'app';public=app/'public';public.mkdir(parents=True)
    (public/'index.php').write_text('<?php if ($_SERVER["REQUEST_URI"]==="/large") {echo str_repeat("x",12*1024*1024);} else {echo "ok";}')
    (public/'large.css').write_bytes(b'x'*SIZE)
    log=base/'server.log'
    with log.open('wb') as out:
        p=subprocess.Popen([str(BIN),str(app),str(PORT),'1','1'],cwd=ROOT,stdout=out,stderr=subprocess.STDOUT)
    def get(path='/'):
        c=http.client.HTTPConnection('127.0.0.1',PORT,timeout=8)
        try:
            c.request('GET',path);r=c.getresponse();return r.status,r.read()
        finally:c.close()
    def ready():
        for _ in range(100):
            assert p.poll() is None,log.read_text()[-2000:]
            try:
                if get()==(200,b'ok'):return
            except OSError:pass
            time.sleep(.05)
        raise AssertionError('origin admission did not recover')
    try:
        ready()
        for path in ('/large','/large.css'):
            with socket.socket() as slow:
                slow.setsockopt(socket.SOL_SOCKET,socket.SO_RCVBUF,4096)
                slow.settimeout(8);slow.connect(('127.0.0.1',PORT))
                slow.sendall(f'GET {path} HTTP/1.1\r\nHost: localhost\r\nConnection: close\r\n\r\n'.encode())
                header=b''
                while b'\r\n\r\n' not in header:
                    chunk=slow.recv(1024)
                    assert chunk,'premature EOF'
                    header+=chunk
                    assert len(header)<65536
                assert header.startswith(b'HTTP/1.1 200'),header[:200]
                for _ in range(3):
                    assert get()[0]==503,(path,'permit escaped during downstream write')
                    time.sleep(.05)
            ready()
            status,data=get(path)
            assert status==200 and data==b'x'*SIZE,(path,status,len(data))
            ready()
        print('TENSEKAI_DIRECT_BUFFER_ADMISSION_OK PHP static slow reader full response disconnect recovery',flush=True)
    finally:
        if p.poll() is None:p.send_signal(signal.SIGTERM)
        try:p.wait(timeout=35)
        except subprocess.TimeoutExpired:p.kill();p.wait()
        print(log.read_text(errors='replace')[-2000:],flush=True)
        assert p.returncode==0,p.returncode
