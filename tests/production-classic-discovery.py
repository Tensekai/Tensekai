#!/usr/bin/env python3
"""Madosho true without a qualified adapter must execute only as Classic."""
import http.client,json,os,pathlib,socket,subprocess,time,tempfile,sys
runtime=pathlib.Path(sys.argv[1]).resolve()
with tempfile.TemporaryDirectory(prefix='classic-discovery-',dir=os.environ['RUNNER_TEMP']) as td:
    private=pathlib.Path(td)
    root=private/'app';root.mkdir()
    (root/'public').mkdir()
    (root/'Madosho').write_text('isekai=true\n')
    (root/'public/index.php').write_text("<?php file_put_contents(dirname(__DIR__).'/calls','x',FILE_APPEND); echo 'classic';")
    ini=private/'php.ini';ini.write_text('variables_order=GPCS\nlog_errors=1\nopcache.enable=0\n')
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
    cfg=private/'server.toml';cfg.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=1\nmax_inflight=32\n[application]\nroot={json.dumps(str(root))}\n[php]\nini={json.dumps(str(ini))}\npersistent=false\n')
    env={k:v for k,v in os.environ.items() if not k.startswith(('TENSEI_','TENSEKAI_CI_','TENSEKAI_PROBE_','TENSEKAI_','TENSEKAI_EXPERIMENTAL_')) and k!='GITHUB_ACTIONS'}
    env['PHP_INI_SCAN_DIR']=''
    with (root/'server.log').open('wb') as log:
        proc=subprocess.Popen([str(runtime/'tensekai-runtime'),'--config',str(cfg)],env=env,stdout=log,stderr=subprocess.STDOUT)
        try:
            for _ in range(300):
                assert proc.poll() is None,(proc.returncode,(root/'server.log').read_text()[-5000:])
                try:
                    with socket.create_connection(('127.0.0.1',port),timeout=.2):break
                except OSError:time.sleep(.1)
            else:raise AssertionError('Classic fallback readiness')
            assert not (root/'calls').exists(),'entrypoint executed before real request'
            c=http.client.HTTPConnection('127.0.0.1',port,timeout=10)
            c.request('GET','/index.php');r=c.getresponse();body=r.read()
            assert r.status==200 and body==b'classic' and r.getheader('x-tensei-owner') is None,(r.status,body,r.getheaders())
            c.close()
            assert (root/'calls').read_text()=='x','entrypoint was replayed'
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:proc.wait(timeout=20)
                except subprocess.TimeoutExpired:proc.kill();proc.wait()
            print((root/'server.log').read_text()[-12000:])
        assert proc.returncode==0,proc.returncode
        assert 'TENSEKAI_CORE_DEFAULT_ACTIVE source=registered-snapshot' not in (root/'server.log').read_text()
print('TENSEKAI_CLASSIC_WITHOUT_ADAPTER_OK',flush=True)
