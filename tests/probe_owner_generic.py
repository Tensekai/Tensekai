#!/usr/bin/env python3
"""Real PHP front-controller registration on the historical product owner."""
import collections
import concurrent.futures
import http.client
import json
import os
import pathlib
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time

root=pathlib.Path(__file__).resolve().parents[1]
binary=pathlib.Path(sys.argv[1]).resolve()
out=pathlib.Path(sys.argv[2]).resolve()
out.mkdir(parents=True,exist_ok=True)

for split in (False,True):
    with tempfile.TemporaryDirectory() as td:
        td=pathlib.Path(td)
        app=td/'app'
        (app/'public').mkdir(parents=True)
        # Bootstrap the actual configured front controller, not a separate
        # benchmark-only entrypoint. No framework or generated worker.
        runtime=root/'adapters/runtime/src/Runtime.php'
        handler=root/'tests/fixtures/probe-generic/handler.php'
        fixture=(root/'tests/fixtures/probe-generic/index.php').read_text()
        fixture=fixture.replace("dirname(__DIR__,3).'/adapters/runtime/src/Runtime.php'",repr(str(runtime)))
        fixture=fixture.replace("__DIR__.'/handler.php'",repr(str(handler)))
        index=app/'public/index.php'
        index.write_text(fixture)
        (app/'.phrunner-generation').write_text('1\n')
        ini=td/'php.ini'
        ini.write_text('precision=14\nopcache.enable=1\nopcache.enable_cli=1\nopcache.validate_timestamps=0\nopcache.memory_consumption=128\nopcache.jit=tracing\nopcache.jit_buffer_size=128M\nrealpath_cache_size=4M\nrealpath_cache_ttl=120\nsession.auto_start=0\nvariables_order=GPCS\nrequest_order=GP\ndisplay_errors=0\nlog_errors=1\n')
        env=dict(os.environ,TENSEI_APP=str(app),TENSEI_BOOTSTRAP=str(index),
                 TENSEKAI_CI_PROBE_OWNER='1',TENSEI_BUFFERED_ENTRYPOINT='1',
                 TENSEI_RESET_MODE='tracked-verified',TENSEI_TRACKED_EPOCH='128',
                 TENSEI_NATIVE_PREFIX='all',TENSEI_SCAN_VEC='128',TENSEI_MAP_COPY='block256',
                 PHP_INI_SCAN_DIR='',USE_ZEND_ALLOC='1',GENERIC_SPLIT=str(int(split)))
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
        conf=td/'server.toml'
        conf.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=4\nmax_inflight=128\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\npersistent=true\n')
        def call(path,method='GET',body=None,headers=None):
            conn=http.client.HTTPConnection('127.0.0.1',port,timeout=20)
            try:
                conn.request(method,path,body,headers or {})
                result=conn.getresponse()
                data=result.read()
                return result.status,result.headers,data
            finally:
                conn.close()
        log=out/f'generic-{int(split)}.log'
        with log.open('w') as stream:
            p=subprocess.Popen([str(binary),'--config',str(conf)],cwd=app,env=env,
                               stdout=stream,stderr=subprocess.STDOUT)
            try:
                until=time.monotonic()+100
                while 'PHrunner listening on' not in log.read_text():
                    assert p.poll() is None and time.monotonic()<until,log.read_text()[-8000:]
                    time.sleep(.1)
                def canary(i):
                    token=f'identity-{i}' if i%2==0 else None
                    req_headers={'X-Identity':token,'Cookie':f'identity={token}'} if token else {}
                    req_headers.update({'Request-Scheme':'evil','Server-Protocol':'spoof'})
                    status,h,raw=call('/identity?x=1',headers=req_headers)
                    assert status==200,(status,raw)
                    d=json.loads(raw)
                    assert d['count']==1 and d['previous'] is None and d['static'] is None and d['global'] is None,d
                    assert d['identity']==token and d['get']=={'x':'1'} and d['cookie']==({'identity':token} if token else []),d
                    assert d['server']['REQUEST_SCHEME']=='http' and d['server']['SERVER_PROTOCOL']=='HTTP/1.1',d
                    assert d['method']=='GET' and d['uri']=='/identity?x=1' and d['registering'] is False,d
                    return h['X-Tensei-Owner'],d['boot']
                owners=collections.defaultdict(set);counts=collections.Counter()
                with concurrent.futures.ThreadPoolExecutor(max_workers=16) as pool:
                    for batch in range(12):
                        for owner,boot in pool.map(canary,range(batch*256,(batch+1)*256)):
                            owners[owner].add(boot);counts[owner]+=1
                        if len(counts)==4 and min(counts.values())>=386:break
                assert set(counts)=={'0','1','2','3'} and min(counts.values())>=386,counts
                assert all(len(v)==1 for v in owners.values()) and len(set.union(*owners.values()))==4,owners
                for method in ('POST','PUT','PATCH','DELETE','OPTIONS'):
                    status,h,raw=call('/method?q=z',method,'a=b',{'Content-Type':'application/x-www-form-urlencoded'})
                    d=json.loads(raw)
                    assert status==200 and d['method']==method and d['body']=='a=b' and d['post']==({'a':'b'} if method=='POST' else []),d
                    assert d['server']['CONTENT_LENGTH']=='3' and d['server']['QUERY_STRING']=='q=z',d
                for path in ('/error','/oversize','/badheader','/echo','/duplicate'):
                    status,h,raw=call(path)
                    assert status==500 and raw==b'Internal Server Error',(path,status,raw)
                    canary(1)
                status,h,raw=call('/probe','HEAD')
                assert status==200 and raw==b'',(status,raw)
                status,h,raw=call('/empty')
                assert status==204 and raw==b'',(status,raw)
                status,h,raw=call('/cookies')
                assert status==200 and h.get_all('Set-Cookie')==['first=1','second=2'],(status,h)
                status,h,raw=call('/probe','POST',b'x'*65537)
                assert status==413,(status,raw)
                status,h,raw=call('/probe','POST','example',{'Content-Type':'multipart/form-data; boundary=x'})
                assert status==415,(status,raw)
                print('PRODUCT_GENERIC_BUFFERED',split,dict(counts),flush=True)
            finally:
                if p.poll() is None:p.send_signal(signal.SIGTERM)
                try:p.wait(timeout=60)
                except subprocess.TimeoutExpired:p.kill();p.wait();raise
                print(log.read_text()[-8000:],flush=True)
        assert p.returncode==0 and log.read_text().count('TENSEI_HTTP_OWNER_DRAINED')==4
        assert re.search(r'TENSEI_EPOCH_PROFILE K=128',log.read_text())
