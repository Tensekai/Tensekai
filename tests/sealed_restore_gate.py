#!/usr/bin/env python3
"""Verified restore against contamination, retained resources and disconnects."""
import http.client
import json
import os
import pathlib
import re
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import time

binary=pathlib.Path(sys.argv[1]).resolve()
out=pathlib.Path(sys.argv[2]).resolve()
out.mkdir(parents=True,exist_ok=True)
with tempfile.TemporaryDirectory() as tmp:
    base=pathlib.Path(tmp)
    root=base/'app'
    root.mkdir()
    (root/'public').mkdir()
    (root/'public/index.php').write_text('<?php throw new RuntimeException("unexpected Classic dispatch");')
    (root/'.phrunner-generation').write_text('1\n')
    fixture=base/'bootstrap.php'
    fixture.write_text(r'''<?php
$GLOBALS['sealed_canary']=null;
$GLOBALS['sealed_boot']=bin2hex(random_bytes(12));
function tensei_http_dispatch(string $method,string $uri,string $body,array $headers):array {
    static $previous=null;
    $path=parse_url($uri,PHP_URL_PATH);
    $prior=$previous;
    $global=$GLOBALS['sealed_canary'];
    $previous=$path;
    $GLOBALS['sealed_canary']=$body;
    if($path==='/growth')$GLOBALS['sealed_growth']=str_repeat($body,262144);
    if($path==='/cancel'){
        file_put_contents(getenv('SEALED_GATE_EVENTS'),"cancel\n",FILE_APPEND|LOCK_EX);
        usleep(300000);
    }
    if($path==='/retain'){
        file_put_contents(getenv('SEALED_GATE_EVENTS'),"retain\n",FILE_APPEND|LOCK_EX);
        $GLOBALS['sealed_resource']=fopen(getenv('SEALED_GATE_EVENTS'),'rb');
    }
    if($path==='/fiber'){
        $GLOBALS['sealed_fiber']=new Fiber(static function(){Fiber::suspend();});
        $GLOBALS['sealed_fiber']->start();
    }
    return [200,[['Content-Type','application/json']],json_encode([
        'previous'=>$prior,'global'=>$global,'growth_before'=>isset($GLOBALS['sealed_growth'])&&$path!=='/growth',
        'boot'=>$GLOBALS['sealed_boot'],
    ],JSON_THROW_ON_ERROR)];
}
''')
    ini=base/'php.ini'
    ini.write_text('max_execution_time=0\nmax_input_time=-1\nopcache.enable=1\nopcache.enable_cli=1\nopcache.validate_timestamps=0\nopcache.file_update_protection=0\nopcache.jit=tracing\nopcache.jit_buffer_size=128M\nrealpath_cache_size=4M\nsession.auto_start=0\ndisplay_errors=0\nlog_errors=1\n')
    events=base/'events.log'
    events.write_text('')
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
    config=base/'server.toml'
    config.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=1\nmax_inflight=128\n[application]\nroot={json.dumps(str(root))}\n[php]\nini={json.dumps(str(ini))}\npersistent=true\n')
    env=dict(os.environ,TENSEKAI_CI_PROBE_OWNER='1',TENSEI_APP=str(root),TENSEI_BOOTSTRAP=str(fixture),
             TENSEI_RESET_MODE='sealed-verified',TENSEI_TRACKED_EPOCH='128',TENSEI_NATIVE_PREFIX='all',
             TENSEI_MAP_COPY='block256',TENSEI_PHASE_TELEMETRY='1',PHP_INI_SCAN_DIR='',USE_ZEND_ALLOC='1',
             SEALED_GATE_EVENTS=str(events))
    def call(path,body=''):
        c=http.client.HTTPConnection('127.0.0.1',port,timeout=15)
        try:
            c.request('POST',path,body)
            r=c.getresponse()
            assert r.status==200,(path,r.status)
            row=json.loads(r.read())
            assert row['previous'] is None and row['global'] is None and not row['growth_before'],row
            return row['boot']
        finally:c.close()
    def start(name,extra=None):
        log=out/(name+'.log')
        stream=log.open('w')
        p=subprocess.Popen([str(binary),'--config',str(config)],cwd=root,env=dict(env,**(extra or {})),stdout=stream,stderr=subprocess.STDOUT)
        if not extra:
            until=time.monotonic()+120
            while 'PHrunner listening on' not in log.read_text():
                assert p.poll() is None and time.monotonic()<until,log.read_text()[-8000:]
                time.sleep(.05)
        return p,stream,log
    process,stream,log=start('stress')
    try:
        boot=call('/clean')
        for i in range(400):
            path='/growth' if i%16==0 else '/clean'
            assert call(path,'identity-'+str(i))==boot
        c=http.client.HTTPConnection('127.0.0.1',port,timeout=15)
        c.request('POST','/cancel','disconnect-secret')
        until=time.monotonic()+10
        while 'cancel' not in events.read_text():
            assert process.poll() is None and time.monotonic()<until
            time.sleep(.01)
        c.sock.setsockopt(socket.SOL_SOCKET,socket.SO_LINGER,struct.pack('ii',1,0))
        c.sock.close();c.close()
        assert call('/clean')==boot
        assert events.read_text().splitlines().count('cancel')==1
    finally:
        if process.poll() is None:process.send_signal(signal.SIGTERM)
        assert process.wait(timeout=30)==0,log.read_text()[-8000:]
        stream.close()
    text=log.read_text()
    records=re.findall(r'TENSEI_SEALED_VERIFIED owner=0 world=0 requests=(\d+) full_checks=(\d+) epoch=(\d+)',text)
    assert len(records)==1,records
    requests,full,epochs=map(int,records[0])
    assert requests>=403 and full==requests//128+1 and epochs==requests//128,records
    for route,marker in [('/retain','sealed retained native resource'),('/fiber','sealed retained Fiber')]:
        process,stream,log=start(route[1:])
        try:
            try:
                call(route)
                raise AssertionError('unsafe response escaped before restore')
            except (OSError,http.client.HTTPException):
                pass
            assert process.wait(timeout=15)!=0
            assert marker in log.read_text(),log.read_text()[-8000:]
        finally:
            if process.poll() is None:process.kill();process.wait()
            stream.close()
    assert events.read_text().splitlines().count('retain')==1
    # An intentionally corrupted post-reset page is rejected before ready.
    process,stream,log=start('negative-proof',extra={'TENSEI_SEALED_NEGATIVE':'1'})
    try:
        assert process.wait(timeout=30)!=0
        assert 'sealed post-restore write mismatch' in log.read_text(),log.read_text()[-8000:]
    finally:
        if process.poll() is None:process.kill();process.wait()
        stream.close()
    print('SEALED_RESTORE_GATE_OK requests=%d full=%d epochs=%d'%(requests,full,epochs),flush=True)
