#!/usr/bin/env python3
"""Actual embedded PHP HTTP semantics, independent of MySQL and framework code."""
import base64
import concurrent.futures
import hashlib
import http.client
import json
import pathlib
import shutil
import socket
import signal
import subprocess
import tempfile
import time

ROOT=pathlib.Path(__file__).resolve().parents[1]
OUT=ROOT/'benchmark-results/sapi-compat'
OUT.mkdir(parents=True,exist_ok=True)

def request(method,path,body=None,headers=(),version10=False):
    conn=http.client.HTTPConnection('127.0.0.1',18089,timeout=15)
    try:
        if version10:conn._http_vsn=10;conn._http_vsn_str='HTTP/1.0'
        conn.putrequest(method,path,skip_host=True,skip_accept_encoding=True)
        conn.putheader('Host','fixture.example:18089')
        for name,value in headers:conn.putheader(name,value)
        if body is not None:conn.putheader('Content-Length',str(len(body)))
        conn.endheaders(body)
        res=conn.getresponse()
        return res.status,res.headers,res.read()
    finally:conn.close()

def data(method,path,body=None,headers=(),version10=False):
    code,h,b=request(method,path,body,headers,version10)
    assert code==200,(method,path,code,b[:200])
    return h,json.loads(b)

def multipart(payload):
    boundary='TensekaiFixtureBoundary012345'
    body=(f'--{boundary}\r\nContent-Disposition: form-data; name="field"\r\n\r\nvalue\r\n'
          f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="test.bin"\r\n'
          'Content-Type: application/octet-stream\r\n\r\n').encode()+payload+f'\r\n--{boundary}--\r\n'.encode()
    return body,(('Content-Type','multipart/form-data; boundary='+boundary),)

with tempfile.TemporaryDirectory() as temp:
    app=pathlib.Path(temp)/'app'
    shutil.copytree(ROOT/'applications/sapi-test',app)
    (app/'sessions').mkdir(mode=0o700)
    (app/'uploads').mkdir(mode=0o700)
    (app/'public'/'asset.css').write_bytes(b'body{}')
    (app/'public'/'hello world.css').write_bytes(b'encoded')
    (app/'public'/'日本.css').write_bytes(b'utf8')
    (app/'public'/'secret.php.css').write_bytes(b'protected')
    (app/'public'/'vendor').mkdir()
    (app/'public'/'vendor'/'private.css').write_bytes(b'protected')
    (app/'outside.css').write_bytes(b'protected')
    (app/'public'/'escape.css').symlink_to(app/'outside.css')
    (app/'public'/'alias.css').symlink_to(app/'public'/'vendor'/'private.css')
    (app/'public'/'ordinary-link.css').symlink_to(app/'public'/'asset.css')
    # This fixture tests an explicit limit, not the streaming server default.
    static_limit_mib=16
    static_limit_bytes=static_limit_mib*1024*1024
    for name,size in [('at-limit.css',static_limit_bytes),('big.css',static_limit_bytes+1)]:
        with (app/'public'/name).open('wb') as asset:
            asset.truncate(size)
    cfg=pathlib.Path(temp)/'server.toml'
    cfg.write_text(
        '[server]\nlisten="127.0.0.1:18089"\nphp_threads=4\nmax_inflight=128\n'
        '[application]\nroot="app"\n'
        f'[php]\nini={json.dumps(str(ROOT/"php.ini"),ensure_ascii=False)}\n'
        f'[static]\nmax_file_mib={static_limit_mib}\n',
        encoding='utf-8',
    )
    import os
    os.mkfifo(app/'public'/'fifo.css')
    with (OUT/'server.log').open('wb') as log:
        proc=subprocess.Popen([str(ROOT/'target/release/tensekai-runtime'),'--config',str(cfg)],
                              cwd=ROOT,stdout=log,stderr=subprocess.STDOUT)
        try:
            for _ in range(100):
                if proc.poll() is not None:raise RuntimeError('SAPI fixture server exited')
                try:
                    if data('GET','/')[1]=={'ok':True}:break
                except OSError:time.sleep(.1)
            else:raise RuntimeError('SAPI fixture not ready')
            auth='Basic '+base64.b64encode(b'fixture:secret').decode()
            h,b=data('GET','/meta?a=hello%20world&x%5B%5D=1&x%5B%5D=2',
                     headers=(('Authorization',auth),('X-Repeat','a'),('X-Repeat','b'),
                              ('X-Test','dash'),('X_Test','underscore'),('Connection','X-Hop'),
                              ('X-Hop','hidden'),('Cookie','first=one'),('Cookie','second=two')))
            assert b['query']=={'a':'hello world','x':['1','2']},b
            assert b['name']=='fixture.example' and b['host']=='fixture.example:18089',b
            assert b['protocol']=='HTTP/1.1' and b['remote']=='127.0.0.1' and b['scheme']=='http' and b['port']=='18089',b
            assert b['repeat']=='a, b' and b['dash']=='dash' and b['hop'] is None,b
            assert b['user']=='fixture' and b['password']=='secret' and b['authorization']==auth,b
            assert b['cookie']=={'first':'one','second':'two'},b
            assert request('GET','/meta',headers=(('Connection','Authorization'),))[0]==400
            # Direct listener never derives peer address/scheme from forwarded headers.
            _,b=data('GET','/meta',headers=(('X-Forwarded-For','203.0.113.7'),('X-Forwarded-Proto','https')),version10=True)
            assert b['protocol']=='HTTP/1.0' and b['remote']=='127.0.0.1' and b['scheme']=='http',b
            assert b['user'] is None and b['password'] is None and b['cookie']==[],b
            payload=b'a\x00b\xff'*8192
            for method in ('POST','PUT','PATCH','DELETE'):
                _,b=data(method,'/meta',payload,(('Content-Type','application/octet-stream'),))
                assert b['method']==method and base64.b64decode(b['body'])==payload and b['length']==str(len(payload)),b['method']
            _,b=data('POST','/meta',b'a=one&b%5B%5D=two',(('Content-Type','application/x-www-form-urlencoded'),))
            assert b['post']=={'a':'one','b':['two']},b
            _,b=data('PATCH','/parse',b'a=one',(('Content-Type','application/x-www-form-urlencoded'),))
            assert b=={'post':{'a':'one'},'files':[]},b
            body,headers=multipart(payload)
            _,b=data('POST','/upload',body,headers)
            assert b=={'name':'test.bin','size':len(payload),'hash':hashlib.sha256(payload).hexdigest(),'field':'value'},b
            assert data('POST','/upload-cleanup',body,headers)[1]=={'ok':True}
            assert data('GET','/cleanup-check')[1]=={'removed':True}
            # Filesystem-backed sessions: two clients, then concurrent increments on one ID.
            h,b=data('GET','/session');assert b=={'counter':1}
            cookie=h.get_all('Set-Cookie')[0].split(';',1)[0]
            h,b=data('GET','/session');assert b=={'counter':1}
            other=h.get_all('Set-Cookie')[0].split(';',1)[0]
            assert cookie!=other
            def increment(_):return data('GET','/session',headers=(('Cookie',cookie),))[1]['counter']
            with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
                assert sorted(ex.map(increment,range(16)))==list(range(2,18))
            assert data('GET','/session',headers=(('Cookie',other),))[1]=={'counter':2}
            code,h,b=request('GET','/response')
            assert code==200 and b==b'a\x00b\xff' and h.get_all('X-Multi')==['first','second'] and 'X-Internal' not in h
            code,h,b=request('HEAD','/head');assert code==200 and b==b'' and h['X-Head']=='yes'
            code,h,b=request('HEAD','/asset.css');assert code==200 and b==b'' and h['Content-Length']=='6'
            for path,expected in [('/no-content',204),('/not-modified',304)]:
                code,h,b=request('GET',path);assert code==expected and b==b''
            code,h,b=request('GET','/redirect');assert code==303 and h['Location']=='/meta'
            assert request('GET','/fatal')[0]==500
            assert data('GET','/exit')[1]=={'ok':True}
            assert data('GET','/')[1]=={'ok':True}
            # Chunked input is decoded by Hyper, not exposed as CGI transfer encoding.
            conn=http.client.HTTPConnection('127.0.0.1',18089,timeout=15)
            try:
                conn.request('POST','/meta',body=iter([b'abc',b'def']),headers={'Content-Type':'application/octet-stream'},encode_chunked=True)
                res=conn.getresponse();assert res.status==200
                b=json.loads(res.read());assert base64.b64decode(b['body'])==b'abcdef' and b['length']=='6'
            finally:conn.close()
            # Canonical path policy shared by future rewrite routing; original URI stays encoded.
            assert request('GET','/hello%20world.css')[2]==b'encoded'
            assert request('GET','/%E6%97%A5%E6%9C%AC.css')[2]==b'utf8'
            assert request('GET','/%69ndex.php')[0]==200
            for path in ['/../outside.css','/%2e%2e/outside.css','/%252e%252e/outside.css',
                         '/a%2fb.css','/a%5cb.css','/a%00b.css','/a%ff.css','/a%25b.css',
                         '/a//b.css','//other/path','/secret.php.css','/secret%2ephp.css',
                         '/vendor/private.css','/%76endor/private.css','/escape.css','/alias.css',
                         '/ordinary-link.css','/big.css','/fifo.css','/TensekaiFile','/TensekaiFile.errors.log']:
                status,_,_=request('GET',path)
                assert status==404,(path,status)
            code,h,b=request('HEAD','/at-limit.css')
            assert code==200 and b==b'' and h['Content-Length']==str(static_limit_bytes),(code,h)
            assert request('HEAD','/big.css')[0]==404
            # Oversize and truncated uploads must never reach PHP.
            assert data('GET','/body-guard-check')[1]=={'dispatched':False}
            conn=http.client.HTTPConnection('127.0.0.1',18089,timeout=15)
            try:
                conn.putrequest('POST','/body-guard')
                conn.putheader('Content-Length',str(8*1024*1024+1))
                conn.putheader('Content-Type','application/octet-stream')
                conn.endheaders()
                res=conn.getresponse()
                assert res.status==413,res.status
                res.read()
            finally:conn.close()
            with socket.create_connection(('127.0.0.1',18089),timeout=5) as sock:
                sock.sendall(b'POST /body-guard HTTP/1.1\r\nHost: fixture.example\r\nContent-Type: multipart/form-data; boundary=abc\r\nContent-Length: 65536\r\n\r\n--abc\r\n')
                sock.shutdown(socket.SHUT_WR)
                # EOF or an HTTP error is acceptable; dispatch is not.
                while sock.recv(4096):pass
            assert data('GET','/body-guard-check')[1]=={'dispatched':False}
            assert request('GET','/response-limit')[0]==500
            assert data('GET','/')[1]=={'ok':True}
            assert proc.poll() is None
            print('TENSEKAI_SAPI_PATH_LIMITS_OK normalized utf8 protected paths no symlinks bounded static upload and response limits',flush=True)
            print('TENSEKAI_SAPI_COMPAT_OK headers auth metadata binary multipart cleanup sessions methods chunked status isolation',flush=True)
        finally:
            if proc.poll() is None:proc.send_signal(signal.SIGINT)
            try:proc.wait(timeout=15)
            except subprocess.TimeoutExpired:proc.kill();proc.wait()
        assert proc.returncode==0
