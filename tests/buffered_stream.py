#!/usr/bin/env python3
"""Same-owner streamed response, slow socket, disconnect and verified restore."""
import http.client
import concurrent.futures
import json
import os
import pathlib
import signal
import shutil
import ssl
import socket
import struct
import subprocess
import sys
import time

root=pathlib.Path(__file__).resolve().parents[1]
binary,framework,vendor,out=sys.argv[1:]
binary=pathlib.Path(binary).resolve()
out=pathlib.Path(out).resolve()
out.mkdir(parents=True,exist_ok=True)
app=out/'app'
subprocess.run([sys.executable,str(root/'tests'/f'{framework}_native_lifecycle.py'),
                '--vendor',vendor,'--export-app',str(app),'--output',str(out/'fixture')],check=True)
fixture=root/'tests/buffered_stream_fixture.php'
if framework=='laravel':
    path=app/'bootstrap/app.php'
    source=path.read_text()
    anchor="        // Dedicated correctness probes;"
    assert source.count(anchor)==1
    source=source.replace(anchor,r"""
        Route::get('/_tensekai_neutral',static function(){snapshotStreamEvent('neutral-app','handle');throw new \RuntimeException('Application route invoked by neutral warmup');});
        Route::match(['GET','POST'],'/metadata',static fn()=>snapshotStreamMetadata(request()));
        Route::get('/lifecycle/{id}',static function(string $id) {
            app()->terminating(static fn()=>snapshotStreamEvent($id,'terminate'));
            return snapshotLifecycleResponse(request(),$id);
        });
        Route::post('/upload/{id}',static function(string $id) {
            app()->terminating(static fn()=>snapshotStreamEvent($id,'terminate'));
            return snapshotStreamUpload(request(),$id);
        });
        Route::get('/stream/{id}',static function(string $id) {
            if($id!=='state')app()->terminating(static fn()=>snapshotStreamEvent($id,'terminate'));
            return snapshotStreamResponse($id);
        });
"""+anchor)
    registration=r"""if (!\Tensekai\Adapters\Laravel\Laravel::serve(static function () use ($root) {
    $app=require $root.'/bootstrap/app.php';
    $app->instance('fixture.boot',bin2hex(random_bytes(8)));
    $app->instance('fixture.autoload',bin2hex(random_bytes(8)));
    $app->scoped('fixture.scope',static fn()=>request()->header('X-Fixture-Identity'));
    return $app;
})) throw new RuntimeException('Official Laravel registration failed');"""
else:
    path=app/'Kernel.php'
    source=path.read_text()
    anchor="        $routes->add('probe'"
    assert source.count(anchor)==1
    source=source.replace(anchor,"        $routes->add('neutral-app','/_tensekai_neutral')->controller('snapshotNeutralAppTrap');\n        $routes->add('metadata','/metadata')->controller('snapshotStreamMetadata')->methods(['GET','POST']);\n        $routes->add('upload','/upload/{id}')->controller('snapshotStreamUpload')->methods(['POST']);\n        $routes->add('lifecycle','/lifecycle/{id}')->controller('snapshotLifecycleResponse')->methods(['GET']);\n        $routes->add('stream','/stream/{id}')->controller('snapshotStreamResponse')->methods(['GET']);\n"+anchor)
    anchor='    public function getProjectDir()'
    assert source.count(anchor)==1
    source=source.replace(anchor,r"""
    public function terminate(\Symfony\Component\HttpFoundation\Request $request,\Symfony\Component\HttpFoundation\Response $response):void {
        try {parent::terminate($request,$response);}
        finally {
            $id=$request->attributes->get('id');
            if(is_string($id)&&$id!=='state')snapshotStreamEvent($id,'terminate');
        }
    }
"""+anchor)
    registration=r"""require $root.'/Kernel.php';
if (!\Tensekai\Adapters\Symfony\Symfony::serve(static fn()=>new FixtureKernel(bin2hex(random_bytes(8)))))
    throw new RuntimeException('Official Symfony registration failed');"""
path.write_text(source)
bootstrap=app/'public/index.php'
source=f"<?php\ndeclare(strict_types=1);\n$root=dirname(__DIR__);\nrequire $root.'/vendor/autoload.php';\nrequire {json.dumps(str(fixture))};\n"+r'''register_shutdown_function(static function():void {if(isset($_GET['lifecycle']))echo '|boot:'.$_GET['lifecycle'];});'''+'\n'+registration+"\nunset($root);\n"
bootstrap.write_text(source)
(app/'.phrunner-generation').write_text('1\n')
# Only explicitly declared dynamic streaming endpoints may start transport.
streaming_routes=[{'method':'GET','path':path,'type':'stream'} for path in
    ('/stream/slow','/stream/file','/stream/range','/stream/disconnect','/lifecycle/session-stream','/lifecycle/session-stream-ok')]
streaming_routes.extend([{'method':'POST','path':'/upload/upload-disconnect','type':'stream'},
                         {'method':'HEAD','path':'/stream/head','type':'file'}])
(app/'Madosho').write_text('isekai=true\n[streaming]\nroutes=['+','.join(
    '{method='+json.dumps(r['method'])+',path='+json.dumps(r['path'])+',type='+json.dumps(r['type'])+'}' for r in streaming_routes)+']\n')

events=out/'events.log'
events.write_text('')
file=out/'download.bin'
file.write_bytes(bytes(range(256))*4096)
sessions=out/'sessions';sessions.mkdir()
ini=out/'php.ini'
ini.write_text('max_execution_time=0\nmax_input_time=-1\noutput_buffering=0\nopcache.enable=1\nopcache.enable_cli=1\nopcache.validate_timestamps=0\nopcache.file_update_protection=0\nopcache.jit=tracing\nopcache.jit_buffer_size=128M\nrealpath_cache_size=4M\nsession.auto_start=0\nsession.save_handler=files\nsession.use_only_cookies=1\nsession.use_strict_mode=1\nsession.use_trans_sid=0\nsession.cookie_secure=0\nsession.gc_probability=0\ndisplay_errors=0\nlog_errors=1\n')
with ini.open('a') as f:f.write(f'session.save_path={json.dumps(str(sessions))}\n')
with socket.socket() as sock:
    sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
config=out/'server.toml'
config.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=1\nmax_inflight=32\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\npersistent=true\n')
env={k:v for k,v in os.environ.items() if not k.startswith(('TENSEKAI_CI_','TENSEKAI_PROBE_','TENSEI_','SAKER_EXPERIMENTAL_')) and k!='GITHUB_ACTIONS'}
env.update(PHP_INI_SCAN_DIR='',USE_ZEND_ALLOC='1',SAKER_FIXTURE_DB='0',
           BUFFERED_STREAM_EVENTS=str(events),BUFFERED_STREAM_FILE=str(file),PHRUNNER_DB_POOL_MAX_TOTAL='4')
driver=os.environ.get('BUFFERED_STREAM_DB_DRIVER','postgres')
if driver=='mysql':
    # Copy the public key as a file rather than carrying docker exec's raw
    # output in a process environment. Canonicalize and validate the actual
    # server key before supplying it to the native authentication driver.
    keyfile=out/'mysql-public-key.pem'
    subprocess.run(['docker','cp',os.environ['BUFFERED_STREAM_MYSQL_SERVICE']+':/var/lib/mysql/public_key.pem',str(keyfile)],check=True)
    rsa=subprocess.check_output(['openssl','pkey','-pubin','-in',str(keyfile),'-pubout'],text=True).strip()
    assert rsa.startswith('-----BEGIN PUBLIC KEY-----') and rsa.endswith('-----END PUBLIC KEY-----') and '\0' not in rsa, 'invalid MySQL public key fixture'
    env.update(BUFFERED_STREAM_DB_DRIVER='mysql',PHRUNNER_MYSQL_POOL_COUNT='1',PHRUNNER_MYSQL_POOL_1_NAME='stream',
               PHRUNNER_MYSQL_POOL_1_MAX='4',PHRUNNER_MYSQL_POOL_1_KEEPALIVE_SECONDS='0',PHRUNNER_MYSQL_POOL_1_RSA_PUBLIC_KEY=rsa,
               PHRUNNER_MYSQL_POOL_1_UPSTREAM='127.0.0.1:3306',PHRUNNER_MYSQL_POOL_1_USER='stream',
               PHRUNNER_MYSQL_POOL_1_DB='stream',PHRUNNER_MYSQL_POOL_1_PASSWORD='stream-ci-only')
else:
    assert driver=='postgres'
    env.update(PHRUNNER_PG_POOL_COUNT='1',PHRUNNER_PG_POOL_1_NAME='stream',PHRUNNER_PG_POOL_1_MAX='4',
               PHRUNNER_PG_POOL_1_KEEPALIVE_SECONDS='0',
               PHRUNNER_PG_POOL_1_DSN='host=127.0.0.1 port=5432 dbname=stream sslmode=disable client_encoding=UTF8 connect_timeout=3 user=stream password=stream-ci-only')
# Materialize Laravel's generated manifests before the filesystem observer starts.
# Otherwise the first boot creates packages.php/services.php and invalidates
# the fixture generation before its first request is admitted.
if framework=='laravel':
    preboot=r'require getenv("TENSEI_APP")."/vendor/autoload.php"; $app=require getenv("TENSEI_APP")."/bootstrap/app.php"; $app->instance("request",\Illuminate\Http\Request::create("/")); $app->make(\Illuminate\Contracts\Http\Kernel::class)->bootstrap();'
    subprocess.run([str(binary.parent/'php'),'-c',str(ini),'-r',preboot],cwd=app,env=dict(env,TENSEI_APP=str(app)),check=True)
    assert (app/'bootstrap/cache/packages.php').is_file() and (app/'bootstrap/cache/services.php').is_file()
log=out/'server.log'
with log.open('w') as stream:
    process=subprocess.Popen([str(binary),'--config',str(config)],cwd=app,env=env,stdout=stream,stderr=subprocess.STDOUT)
    def wait(predicate,timeout=15):
        until=time.monotonic()+timeout
        while not predicate():
            assert process.poll() is None and time.monotonic()<until,log.read_text()[-8000:]
            time.sleep(.02)
    def request(id,slow=False,method='GET',headers=None):
        conn=http.client.HTTPConnection('127.0.0.1',port,timeout=20)
        conn.connect()
        if slow:conn.sock.setsockopt(socket.SOL_SOCKET,socket.SO_RCVBUF,32768)
        conn.request(method,'/stream/'+id,headers=headers or {})
        return conn,conn.getresponse()
    def state():
        conn,response=request('state')
        try:
            assert response.status==200 and json.loads(response.read())=={'previous':None}
        finally:conn.close()
    def one(id,event):
        return events.read_text().splitlines().count(f'{id} {event}')==1
    second=None
    second_log=None
    try:
        wait(lambda:'PHrunner listening on' in log.read_text(),240)
        assert 'TENSEKAI_PRODUCTION_BUFFERED_READY owner=0 worlds=32' in log.read_text()
        conn=http.client.HTTPConnection('127.0.0.1',port,timeout=15)
        form='item=a%2Bb&row%5B0%5D=one'
        conn.putrequest('POST','/metadata?q=x%2By',skip_host=True)
        conn.putheader('Host',f'localhost:{port}')
        conn.putheader('X-Multiple','first')
        conn.putheader('X-Multiple','second')
        conn.putheader('Cookie','identity=a+b')
        conn.putheader('Cookie','identity=ignored; other=two')
        conn.putheader('Content-Type','application/x-www-form-urlencoded')
        conn.putheader('Content-Length',str(len(form)))
        conn.endheaders(form.encode())
        response=conn.getresponse()
        assert response.status==200,(response.status,response.read())
        row=json.loads(response.read())
        assert row=={'host':'localhost','port':port,'scheme':'http','protocol':'HTTP/1.1','remote':'127.0.0.1',
            'uri':'/metadata?q=x%2By','query':{'q':'x+y'},'form':{'item':'a+b','row':['one']},
            'headers':['first','second'],'cookies':{'identity':'a+b','other':'two'},'raw':form,'native_raw':form,
            'global_query':{'q':'x+y'},'global_form':{'item':'a+b','row':['one']},
            'global_cookie':{'identity':'a+b','other':'two'}},row
        conn.close()
        conn=http.client.HTTPConnection('127.0.0.1',port,timeout=10)
        conn.request('POST','/metadata',body='invalid',headers={'Content-Type':'multipart/form-data'})
        response=conn.getresponse()
        assert response.status==400,(response.status,response.read())
        response.read();conn.close()
        assert one('metadata','handle')
        import hashlib
        payload=bytes(range(256))*512
        multipart=(b'--gate\r\nContent-Disposition: form-data; name="field"\r\n\r\nvalue\r\n'
                   b'--gate\r\nContent-Disposition: form-data; name="upload"; filename="payload.bin"\r\n'
                   b'Content-Type: application/octet-stream\r\n\r\n'+payload+b'\r\n--gate--\r\n')
        for id in ('remove','move'):
            conn=http.client.HTTPConnection('127.0.0.1',port,timeout=15)
            conn.request('POST','/upload/'+id,body=multipart,headers={'Content-Type':'multipart/form-data; boundary=gate'})
            response=conn.getresponse()
            assert response.status==200,(id,response.status,response.read())
            row=json.loads(response.read());conn.close()
            assert row['digest']==hashlib.sha256(payload).hexdigest() and row['name']=='payload.bin' and row['field']=='value',row
            assert not pathlib.Path(row['path']).exists()
            assert one(id,'handle') and one(id,'terminate')
        assert (out/'moved.bin').read_bytes()==payload
        conn=http.client.HTTPConnection('127.0.0.1',port,timeout=15)
        conn.connect();conn.sock.setsockopt(socket.SOL_SOCKET,socket.SO_RCVBUF,32768)
        conn.request('POST','/upload/upload-disconnect',body=multipart,headers={'Content-Type':'multipart/form-data; boundary=gate'})
        response=conn.getresponse()
        assert response.status==200 and response.read(65536)==b'U'*65536
        upload_path=pathlib.Path((out/'events.log.upload-disconnect').read_text())
        assert upload_path.is_file()
        conn.sock.setsockopt(socket.SOL_SOCKET,socket.SO_LINGER,struct.pack('ii',1,0))
        conn.sock.close();response.close();conn.close()
        wait(lambda:one('upload-disconnect','terminate') and not upload_path.exists())
        assert one('upload-disconnect','handle') and one('upload-disconnect','content-end')
        state()
        def lifecycle(id,cookie=None,query='',slow=False):
            c=http.client.HTTPConnection('127.0.0.1',port,timeout=15)
            c.connect()
            if slow:c.sock.setsockopt(socket.SOL_SOCKET,socket.SO_RCVBUF,32768)
            c.request('GET','/lifecycle/'+id+query,headers={'Cookie':cookie} if cookie else {})
            return c,c.getresponse()
        def session_call(id,cookie=None,query=''):
            c,r=lifecycle(id,cookie,query)
            try:
                assert r.status==200,(id,r.status,r.read())
                return json.loads(r.read()),r.getheaders()
            finally:c.close()
        alpha,headers=session_call('close',query='?value=alpha')
        cookie=next(v.split(';',1)[0] for k,v in headers if k.lower()=='set-cookie' and v.startswith('PHPSESSID='))
        assert cookie=='PHPSESSID='+alpha['id']
        beta,beta_headers=session_call('close',query='?value=beta')
        beta_cookie=next(v.split(';',1)[0] for k,v in beta_headers if k.lower()=='set-cookie' and v.startswith('PHPSESSID='))
        assert beta['id']!=alpha['id'] and beta_cookie!='PHPSESSID='+alpha['id']
        assert session_call('read',cookie)[0]['identity']=='alpha'
        assert session_call('abort',cookie)[0]['identity']=='alpha'
        assert session_call('read',cookie)[0]['identity']=='alpha'
        assert session_call('read',beta_cookie)[0]['identity']=='beta'
        custom,custom_headers=session_call('custom',query='?value=custom')
        assert custom['name']=='CUSTOM' and any(k.lower()=='set-cookie' and v.startswith('CUSTOM=') and 'secure' in v.lower() for k,v in custom_headers)
        clean,_=session_call('lifecycle-state')
        assert clean=={'id':'','status':1,'name':'PHPSESSID','secure':'0','session':None},clean
        c,r=lifecycle('session-stream-ok')
        streamed_cookie=next(v.split(';',1)[0] for k,v in r.getheaders() if k.lower()=='set-cookie' and v.startswith('PHPSESSID='))
        assert r.status==200 and r.read()==b'first|shutdown'
        c.close()
        assert one('session-stream-ok','handle') and one('session-stream-ok','terminate') and one('session-stream-ok','shutdown')
        assert session_call('read',streamed_cookie)[0]['identity']=='streamed'
        old_cookie=cookie
        rotated,rotate_headers=session_call('regenerate',cookie)
        cookie=next(v.split(';',1)[0] for k,v in rotate_headers if k.lower()=='set-cookie' and v.startswith('PHPSESSID='))
        assert cookie!=old_cookie and rotated['identity']=='alpha'
        # Contended files lock must yield the same owner. On disconnect the
        # uncommitted session mutation is aborted and the waiter sees alpha.
        c,r=lifecycle('session-stream',cookie,slow=True)
        assert r.status==200 and r.read(65536)==b'S'*65536
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
            pending=executor.submit(session_call,'read',cookie)
            state()
            assert not pending.done(),'contended session returned before lock release'
            c.sock.setsockopt(socket.SOL_SOCKET,socket.SO_LINGER,struct.pack('ii',1,0))
            c.sock.close();r.close();c.close()
            assert pending.result(timeout=15)[0]['identity']=='alpha'
        wait(lambda:one('session-stream','terminate') and one('session-stream','shutdown'))
        for id,expected in [('shutdown',b'body|boot:token|shutdown:token|next|appended'),
                            ('shutdown-exit',b'body|boot:token|shutdown:token|exit')]:
            c,r=lifecycle(id,query='?lifecycle=token')
            assert r.status==200 and r.read()==expected,(id,r.status)
            c.close()
            assert one(id,'handle') and one(id,'terminate') and one(id,'shutdown')
        assert one('shutdown','next') and one('shutdown','appended') and not one('shutdown-exit','next')
        # A destroyed ID cannot be read by a subsequent request.
        session_call('destroy',cookie)
        assert session_call('read',cookie)[0]['identity'] is None
        assert session_call('read',beta_cookie)[0]['identity']=='beta'
        def db_request():
            c,r=request('db')
            try:
                assert r.status==200 and json.loads(r.read())=={'value':1}
            finally:c.close()
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as executor:
            pending=executor.submit(db_request)
            wait(lambda:one('db','handle'))
            state()
            assert not pending.done(),'FD wait blocked the owner'
            pending.result(timeout=15)
        assert one('db','terminate')
        conn,response=request('undeclared')
        assert response.status==500;response.read();conn.close()
        assert one('undeclared','handle') and one('undeclared','terminate') and not one('undeclared','content')
        state()
        conn,response=request('slow',True)
        assert response.status==201 and response.getheader('X-Stream-Id')=='slow'
        assert [v for k,v in response.getheaders() if k.lower()=='x-multiple']==['first','second']
        assert response.read(65536)==b'A'*65536
        # The producer must suspend, leaving another world available while
        # the stream is intentionally unread.
        assert not one('slow','terminate')
        state()
        assert not one('slow','terminate')
        # Drain without requiring the client window to remain tiny.
        conn.sock.setsockopt(socket.SOL_SOCKET,socket.SO_RCVBUF,1024*1024)
        for i in range(1,256):
            assert response.read(65536)==bytes([65+i%26])*65536
        assert response.read()==b''
        conn.close()
        wait(lambda:one('slow','terminate'))
        conn,response=request('large')
        assert response.status==200 and response.read()==b'L'*(128*1024)
        assert response.getheader('X-Tensei-Owner') is None
        conn.close()
        assert one('large','handle') and one('large','terminate')
        conn,response=request('file')
        assert response.status==200 and response.read()==file.read_bytes()
        conn.close()
        wait(lambda:one('file','terminate'))
        conn,response=request('range',headers={'Range':'bytes=12-43'})
        assert response.status==206 and response.getheader('Content-Range')==f'bytes 12-43/{file.stat().st_size}'
        assert response.read()==file.read_bytes()[12:44]
        conn.close()
        wait(lambda:one('range','terminate'))
        conn,response=request('head',method='HEAD')
        assert response.status==200 and response.read()==b''
        assert response.getheader('Content-Length')==str(file.stat().st_size)
        conn.close()
        wait(lambda:one('head','terminate'))
        conn,response=request('disconnect',True)
        assert response.status==201 and response.read(65536)==b'A'*65536
        conn.sock.setsockopt(socket.SOL_SOCKET,socket.SO_LINGER,struct.pack('ii',1,0))
        conn.sock.close();response.close();conn.close()
        wait(lambda:one('disconnect','terminate'))
        for id in ('slow','disconnect'):
            for event in ('handle','content','content-end','terminate'):
                assert one(id,event),(id,event,events.read_text())
        assert one('file','handle') and one('file','terminate')
        for _ in range(130):state()
        # Independently hosted application, real TLS and a separate generation.
        second_app=out/'site-b'
        shutil.copytree(app,second_app)
        if framework=='symfony':
            cache=second_app/'storage/framework/cache'
            shutil.rmtree(cache,ignore_errors=True)
            cache.mkdir(parents=True)
        (second_app/'.phrunner-generation').write_text('1\n')
        cert=out/'site-b.pem';key=out/'site-b.key'
        subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','2',
                        '-subj','/CN=site-b.test','-addext','subjectAltName=IP:127.0.0.1,DNS:site-b.test',
                        '-keyout',str(key),'-out',str(cert)],check=True,capture_output=True)
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0));tls_port=sock.getsockname()[1]
        second_sessions=out/'sessions-b';second_sessions.mkdir()
        second_ini=out/'site-b.ini'
        second_ini.write_text(ini.read_text().replace(str(sessions),str(second_sessions)))
        tls_config=out/'site-b.toml'
        tls_config.write_text(f'[server]\nlisten="127.0.0.1:{tls_port}"\nphp_threads=1\nmax_inflight=4\nhosts=["site-b.test"]\n'
            f'[server.tls]\ncertificate={json.dumps(str(cert))}\nprivate_key={json.dumps(str(key))}\n'
            f'[application]\nroot={json.dumps(str(second_app))}\n[php]\nini={json.dumps(str(second_ini))}\npersistent=true\n[php.isekai]\ncount=4\nprewarm=4\n')
        second_events=out/'site-b-events.log';second_events.write_text('')
        second_env=dict(env,BUFFERED_STREAM_EVENTS=str(second_events))
        if framework=='laravel':
            subprocess.run([str(binary.parent/'php'),'-c',str(second_ini),'-r',preboot],cwd=second_app,
                           env=dict(second_env,TENSEI_APP=str(second_app)),check=True)
        second_log=(out/'site-b-server.log').open('w')
        second=subprocess.Popen([str(binary),'--config',str(tls_config)],cwd=second_app,
                                env=second_env,stdout=second_log,stderr=subprocess.STDOUT)
        def tls_ready():
            assert second.poll() is None,(out/'site-b-server.log').read_text()[-8000:]
            return 'PHrunner listening on https://' in (out/'site-b-server.log').read_text()
        wait(tls_ready,240)
        assert 'TENSEKAI_PRODUCTION_BUFFERED_READY owner=0 worlds=4' in (out/'site-b-server.log').read_text()
        def tls_request(path,cookie=None):
            c=http.client.HTTPSConnection('127.0.0.1',tls_port,timeout=15,context=ssl.create_default_context(cafile=str(cert)))
            try:
                headers={'Host':f'site-b.test:{tls_port}'}
                if cookie:headers['Cookie']=cookie
                c.request('GET',path,headers=headers)
                r=c.getresponse()
                assert r.status==200,(r.status,r.read())
                return json.loads(r.read())
            finally:c.close()
        metadata=tls_request('/metadata')
        assert metadata['host']=='site-b.test' and metadata['scheme']=='https' and metadata['port']==tls_port,metadata
        assert tls_request('/stream/state')=={'previous':None}
        assert tls_request('/lifecycle/read',beta_cookie)['identity'] is None
        (app/'.phrunner-generation').write_text('2\n')
        def invalidated():
            conn,response=request('state')
            try:
                response.read()
                return response.status==503
            finally:conn.close()
        wait(invalidated)
        assert tls_request('/stream/state')=={'previous':None}
        # A fresh generation registers and prewarms the package before
        # readiness, while the invalidated world and other site stay isolated.
        replacement_app=out/'replacement-app';shutil.copytree(app,replacement_app)
        if framework=='symfony':
            cache=replacement_app/'storage/framework/cache'
            shutil.rmtree(cache,ignore_errors=True);cache.mkdir(parents=True)
        replacement_events=out/'replacement-events.log';replacement_events.write_text('')
        replacement_env=dict(env,BUFFERED_STREAM_EVENTS=str(replacement_events))
        if framework=='laravel':
            subprocess.run([str(binary.parent/'php'),'-c',str(ini),'-r',preboot],cwd=replacement_app,
                           env=dict(replacement_env,TENSEI_APP=str(replacement_app)),check=True)
        with socket.socket() as sock:
            sock.bind(('127.0.0.1',0));replacement_port=sock.getsockname()[1]
        replacement_config=out/'replacement.toml'
        replacement_config.write_text(config.read_text().replace(f'127.0.0.1:{port}',f'127.0.0.1:{replacement_port}').replace(json.dumps(str(app)),json.dumps(str(replacement_app))))
        replacement_log=out/'replacement-server.log'
        with replacement_log.open('w') as replacement_output:
            replacement=subprocess.Popen([str(binary),'--config',str(replacement_config)],cwd=replacement_app,
                                         env=replacement_env,stdout=replacement_output,stderr=subprocess.STDOUT)
            try:
                def replacement_ready():
                    assert replacement.poll() is None,replacement_log.read_text()[-8000:]
                    return 'PHrunner listening on' in replacement_log.read_text()
                wait(replacement_ready,240)
                assert 'TENSEKAI_PRODUCTION_BUFFERED_READY owner=0 worlds=32' in replacement_log.read_text()
                replacement_conn=http.client.HTTPConnection('127.0.0.1',replacement_port,timeout=15)
                try:
                    replacement_conn.request('GET','/stream/state')
                    response=replacement_conn.getresponse()
                    assert response.status==200 and json.loads(response.read())=={'previous':None}
                finally:replacement_conn.close()
                assert not replacement_events.read_text(),'neutral generation invoked application route'
                assert tls_request('/stream/state')=={'previous':None}
            finally:
                if replacement.poll() is None:replacement.send_signal(signal.SIGINT)
                assert replacement.wait(timeout=30)==0,replacement_log.read_text()[-8000:]
        print('BUFFERED_STREAM_GATE_OK',framework,flush=True)
    finally:
        second_rc=0
        try:
            if second is not None:
                if second.poll() is None:second.send_signal(signal.SIGINT)
                second_rc=second.wait(timeout=30)
        finally:
            if second_log is not None:second_log.close()
            if process.poll() is None:process.send_signal(signal.SIGINT)
            assert process.wait(timeout=30)==0,log.read_text()[-8000:]
        assert second_rc==0,(out/'site-b-server.log').read_text()[-8000:]
assert 'TENSEKAI_PROBE_SCHEDULER_DRAINED' in log.read_text()
assert 'TENSEKAI_STREAM_FULL_RESTORE' in log.read_text()
assert 'neutral-app handle' not in events.read_text()
assert 'TENSEKAI_PROBE_DEMAND owner=0 direct=0 direct_wait=0' in log.read_text()
assert 'rearmed=1' in log.read_text()
assert 'TENSEKAI_PRODUCTION_BUFFERED_READY owner=0 worlds=32' in log.read_text()
