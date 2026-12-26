#!/usr/bin/env python3
"""Real HTTP streaming before PHP completion, ordinary buffering, failure and cleanup."""
import http.client,pathlib,signal,subprocess,tempfile,time,shutil,statistics
ROOT=pathlib.Path(__file__).resolve().parents[1]
OUT=ROOT/'benchmark-results/sapi-compat';OUT.mkdir(parents=True,exist_ok=True)
with tempfile.TemporaryDirectory() as td:
    app=pathlib.Path(td)/'app';(app/'public').mkdir(parents=True)
    (app/'public'/'index.php').write_text("""<?php
$path=parse_url($_SERVER['REQUEST_URI'],PHP_URL_PATH);
if ($path==='/stream' || $path==='/fatal' || $path==='/disconnect') {
    while(ob_get_level()>0) ob_end_flush();
    header('Content-Type: text/event-stream');
    header('X-Stream: yes');
    echo "data: first\\n\\n"; flush();
    if ($path==='/fatal') {throw new RuntimeException('stream test failure');}
    if ($path==='/disconnect') {
        for($i=0;$i<128;$i++) {echo str_repeat('x',65536);flush();}
        file_put_contents(dirname(__DIR__).'/disconnected','done');return;
    }
    // Client writes a private gate only AFTER receiving the first SSE event.
    $gate=dirname(__DIR__).'/gate';
    for($i=0;$i<100&&!is_file($gate);$i++){usleep(50000);clearstatcache(true,$gate);}
    if (!is_file($gate)) {throw new RuntimeException('client did not receive first event');}
    echo "data: second\\n\\n";flush();
    register_shutdown_function(function(){echo "data: shutdown\\n\\n";});
} elseif ($path==='/tiny-flush') {
    header('Content-Type: application/json');echo '{"ok":true}';flush();
} elseif ($path==='/head') {
    header('X-Head: yes');echo 'hello';flush();
} elseif ($path==='/204') {
    http_response_code(204);echo 'hidden';flush();
} else {
    header('Content-Type: application/json');echo '{"ok":true}';
}
""")
    def connect(path,method='GET'):
        conn=http.client.HTTPConnection('127.0.0.1',18091,timeout=12)
        conn.request(method,path);return conn,conn.getresponse()
    with (OUT/'stream-server.log').open('wb') as log:
        p=subprocess.Popen([str(ROOT/'target/release/tensekai-runtime'),str(app),'18091','2','16'],cwd=ROOT,stdout=log,stderr=subprocess.STDOUT)
        try:
            for _ in range(100):
                assert p.poll() is None
                try:
                    conn,r=connect('/');assert r.read()==b'{"ok":true}';assert r.getheader('Content-Length')=='11';conn.close();break
                except OSError:time.sleep(.1)
            else:raise RuntimeError('not ready')
            # Same socket, repeated small explicit flushes: a missing TCP_NODELAY
            # previously incurred an approximately 40 ms delayed ACK penalty.
            def tiny_samples(path):
                conn=http.client.HTTPConnection('127.0.0.1',18091,timeout=5)
                samples=[]
                try:
                    for i in range(32):
                        start=time.perf_counter_ns()
                        conn.request('GET',path)
                        response=conn.getresponse()
                        assert response.status==200 and response.read()==b'{"ok":true}'
                        assert conn.sock is not None,'keepalive unexpectedly closed'
                        if i>=4:samples.append((time.perf_counter_ns()-start)/1e6)
                finally:conn.close()
                return statistics.median(samples)
            buffered=tiny_samples('/')
            flushed=tiny_samples('/tiny-flush')
            print(f'HTTP_KEEPALIVE_LATENCY buffered_ms={buffered:.3f} flushed_ms={flushed:.3f}',flush=True)
            assert flushed < max(15.0,buffered*4), (buffered,flushed)
            conn,r=connect('/stream')
            try:
                assert r.status==200 and r.getheader('X-Stream')=='yes'
                assert r.getheader('Content-Length') is None
                assert r.read(len(b'data: first\n\n'))==b'data: first\n\n'
                (app/'gate').touch()
                assert r.read()==b'data: second\n\ndata: shutdown\n\n'
            finally:conn.close()
            conn,r=connect('/fatal')
            try:
                assert r.status==200
                try:
                    r.read()
                    raise AssertionError('committed fatal must not look like successful EOF')
                except (http.client.IncompleteRead,ConnectionError):pass
            finally:conn.close()
            conn,r=connect('/disconnect')
            r.read(len(b'data: first\n\n'));r.close();conn.close()
            for _ in range(100):
                if (app/'disconnected').exists():break
                time.sleep(.1)
            else:raise RuntimeError('PHP worker did not finish after disconnect')
            for path,method,code in [('/head','HEAD',200),('/204','GET',204)]:
                conn,r=connect(path,method)
                assert r.status==code and r.read()==b'';conn.close()
            conn,r=connect('/');assert r.status==200 and r.read()==b'{"ok":true}' and r.getheader('Content-Length')=='11';conn.close()
            print('TENSEKAI_STREAM_OK explicit flush first event before completion shutdown output fatal truncation disconnect buffered response',flush=True)
        finally:
            if p.poll() is None:p.send_signal(signal.SIGINT)
            try:p.wait(timeout=15)
            except subprocess.TimeoutExpired:p.kill();p.wait()
        assert p.returncode==0,p.returncode
