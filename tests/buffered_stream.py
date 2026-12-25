#!/usr/bin/env python3
"""Same-owner streamed response, slow socket, disconnect and verified restore."""
import http.client
import json
import os
import pathlib
import signal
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
        Route::match(['GET','POST'],'/metadata',static fn()=>snapshotStreamMetadata(request()));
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
    source=source.replace(anchor,"        $routes->add('metadata','/metadata')->controller('snapshotStreamMetadata')->methods(['GET','POST']);\n        $routes->add('stream','/stream/{id}')->controller('snapshotStreamResponse')->methods(['GET']);\n"+anchor)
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
bootstrap=out/'bootstrap.php'
source=f"<?php\ndeclare(strict_types=1);\n$root=getenv('TENSEI_APP');\nrequire $root.'/vendor/autoload.php';\nrequire {json.dumps(str(fixture))};\n"+registration+"\nunset($root);\n"
bootstrap.write_text(source)
(app/'.phrunner-generation').write_text('1\n')
events=out/'events.log'
events.write_text('')
file=out/'download.bin'
file.write_bytes(bytes(range(256))*4096)
ini=out/'php.ini'
ini.write_text('max_execution_time=0\nmax_input_time=-1\noutput_buffering=0\nopcache.enable=1\nopcache.enable_cli=1\nopcache.validate_timestamps=0\nopcache.file_update_protection=0\nopcache.jit=tracing\nopcache.jit_buffer_size=128M\nrealpath_cache_size=4M\nsession.auto_start=0\ndisplay_errors=0\nlog_errors=1\n')
with socket.socket() as sock:
    sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
config=out/'server.toml'
config.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=1\nmax_inflight=128\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\npersistent=true\n')
env=dict(os.environ,TENSEKAI_CI_PROBE_OWNER='1',TENSEKAI_CI_BUFFERED_STREAM='1',TENSEKAI_PROBE_FIBER_SLOTS='2',
         TENSEKAI_PROBE_WAIT_BACKEND='reactor',TENSEKAI_CI_ADAPTIVE_READY='1',TENSEKAI_CI_PREBORN_FIBER='1',
         TENSEKAI_CI_REUSE_FIBER_STACK='1',TENSEKAI_CI_REUSE_FRAMES='1',
         TENSEI_RESET_MODE='tracked-verified',TENSEI_TRACKED_EPOCH='128',TENSEI_PHASE_TELEMETRY='0',
         TENSEI_NATIVE_PREFIX='all',TENSEI_SCAN_VEC='128',TENSEI_MAP_COPY='block256',TENSEI_MM_SPLIT='0',
         TENSEI_MM_EXACT='0',TENSEI_MM_CENSUS='0',PHP_INI_SCAN_DIR='',USE_ZEND_ALLOC='1',
         SAKER_FIXTURE_DB='0',TENSEI_APP=str(app),TENSEI_BOOTSTRAP=str(bootstrap),
         PHRUNNER_PG_POOL_COUNT='1',PHRUNNER_PG_POOL_1_NAME='stream',PHRUNNER_PG_POOL_1_MAX='4',
         PHRUNNER_PG_POOL_1_KEEPALIVE_SECONDS='0',PHRUNNER_DB_POOL_MAX_TOTAL='4',
         PHRUNNER_PG_POOL_1_DSN='host=127.0.0.1 port=5432 dbname=stream sslmode=disable client_encoding=UTF8 connect_timeout=3 user=stream password=stream-ci-only',
         TENSEI_STREAM_EVENTS=str(events),TENSEI_STREAM_FILE=str(file))
env.pop('TENSEKAI_PROBE_HISTORIC_SCHEDULER',None)
# Materialize Laravel's generated manifests before the filesystem observer starts.
# Otherwise the first boot creates packages.php/services.php and invalidates
# the fixture generation before its first request is admitted.
if framework=='laravel':
    preboot=r'require getenv("TENSEI_APP")."/vendor/autoload.php"; $app=require getenv("TENSEI_APP")."/bootstrap/app.php"; $app->instance("request",\Illuminate\Http\Request::create("/")); $app->make(\Illuminate\Contracts\Http\Kernel::class)->bootstrap();'
    subprocess.run([str(binary.parent/'php'),'-c',str(ini),'-r',preboot],cwd=app,env=env,check=True)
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
    try:
        wait(lambda:'PHrunner listening on' in log.read_text(),240)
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
            'headers':['first','second'],'cookies':{'identity':'a+b','other':'two'},'raw':form,
            'global_query':{'q':'x+y'},'global_form':{'item':'a+b','row':['one']},
            'global_cookie':{'identity':'a+b','other':'two'}},row
        conn.close()
        conn=http.client.HTTPConnection('127.0.0.1',port,timeout=10)
        conn.request('POST','/metadata',body='--test--\r\n',headers={'Content-Type':'multipart/form-data; boundary=test'})
        response=conn.getresponse()
        assert response.status==415
        response.read();conn.close()
        assert one('metadata','handle')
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
        print('BUFFERED_STREAM_GATE_OK',framework,flush=True)
    finally:
        if process.poll() is None:process.send_signal(signal.SIGINT)
        assert process.wait(timeout=30)==0,log.read_text()[-8000:]
assert 'TENSEKAI_PROBE_SCHEDULER_DRAINED' in log.read_text()
assert 'rearmed=1' in log.read_text()
