#!/usr/bin/env python3
"""Exercise the framework-independent historical callback through real SAPI."""
import http.client,json,os,pathlib,signal,socket,subprocess,sys,tempfile,time
binary=str(pathlib.Path(sys.argv[1]).resolve())
runtime=(pathlib.Path(__file__).resolve().parents[1]/"adapters/runtime/src/Runtime.php")
with tempfile.TemporaryDirectory() as td:
    root=pathlib.Path(td);app=root/"app";(app/"public").mkdir(parents=True)
    (app/".phrunner-generation").write_text("one")
    (app/"public/index.php").write_text("""<?php
require """+json.dumps(str(runtime))+""";
if (!function_exists('tensekai_buffered_dispatch')) throw new RuntimeException('Missing native dispatch');
\\Tensekai\\Runtime::run(
    static fn() => (object)['marker'=>null],
    static function($app,$method,$uri,$body,$headers) {
        $header=null;
        foreach($headers as [$key,$value]) if(strcasecmp($key,'X-Identity')===0) $header=$value;
        $previous=$app->marker;
        $app->marker=$header;
        return [200,[['Content-Type','application/json'],['X-Buffered','yes']],
            json_encode([$method,$uri,$body,$header,$previous],JSON_THROW_ON_ERROR)];
    },'isekai');
""")
    (root/"php.ini").write_text("max_execution_time=0\nmax_input_time=-1\nvariables_order=GPCS\ndisplay_errors=0\nlog_errors=1\nrealpath_cache_size=4M\nopcache.enable=1\nopcache.enable_cli=1\nopcache.validate_timestamps=0\nopcache.file_update_protection=0\nopcache.force_restart_timeout=0\nopcache.memory_consumption=128\nopcache.protect_memory=0\nopcache.jit=tracing\nopcache.jit_buffer_size=64M\n")
    with socket.socket() as s:
        s.bind(("127.0.0.1",0));port=s.getsockname()[1]
    cfg=root/"server.toml"
    cfg.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=1\nmax_inflight=32\n[application]\nroot="app"\n[php]\nini="php.ini"\npersistent=true\n')
    log=root/"server.log"
    # Match the existing Fixed32 tracing fixture: this app is immutable during the gate.
    env=dict(os.environ,TENSEKAI_EXPERIMENTAL_FIXED32_ACCELERATOR="1",USE_ZEND_ALLOC="1")
    with log.open("w+") as output:
        proc=subprocess.Popen([binary,"--config",str(cfg)],env=env,stdout=output,stderr=subprocess.STDOUT)
        try:
            for _ in range(600):
                assert proc.poll() is None,log.read_text()
                if "PHrunner listening on" in log.read_text():break
                time.sleep(.05)
            else:raise AssertionError(log.read_text())
            for i in range(260):
                token=f"identity-{i}"
                method="POST" if i%2 else "GET"
                uri=f"/probe?i={i}"
                body=f"payload-{i}" if method=="POST" else ""
                conn=http.client.HTTPConnection("127.0.0.1",port,timeout=10)
                try:
                    conn.request(method,uri,body,{"X-Identity":token,"Content-Type":"application/json"})
                    response=conn.getresponse();raw=response.read()
                    assert response.status==200 and response.getheader("X-Buffered")=="yes",(response.status,raw,log.read_text()[-5000:])
                    assert json.loads(raw)==[method,uri,body,token,None],raw
                finally:conn.close()
        finally:
            if proc.poll() is None:proc.send_signal(signal.SIGTERM)
            try:proc.wait(timeout=25)
            except subprocess.TimeoutExpired:proc.kill();proc.wait();raise
            output.flush();print(log.read_text()[-18000:])
        assert proc.returncode==0
        assert "ISEKAI_WARM_FIXED32_DRAINED" in log.read_text()
        print("TENSEKAI_NATIVE_BUFFERED_DISPATCH_OK",flush=True)
