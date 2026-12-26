#!/usr/bin/env python3
"""Real public Runtime API: no userland mode flag, Classic or admitted ISEKAI."""
import http.client
import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time

binary=Path(sys.argv[1]).resolve(strict=True)
repo=Path(__file__).resolve().parents[1]
env=dict(os.environ)
for k in ("TENSEKAI_RUNTIME_MODE","TENSEKAI_CORE_PROFILE","TENSEKAI_HTTP_K128",
          "TENSEKAI_EXPERIMENTAL_FIXED32","TENSEKAI_EXPERIMENTAL_FIXED32_ACCELERATOR"):
    env.pop(k,None)
with tempfile.TemporaryDirectory() as td:
    root=Path(td)
    app=root/"app"; (app/"public").mkdir(parents=True)
    shutil.copyfile(repo/"adapters/runtime/src/Runtime.php",app/"Runtime.php")
    (app/".phrunner-generation").write_text("immutable-v1")
    (app/"public/index.php").write_text("""<?php
require dirname(__DIR__).'/Runtime.php';
\\Tensekai\\Runtime::run(
    static function() {
        return (object)['id'=>bin2hex(random_bytes(12)), 'value'=>7];
    },
    static function($app,$method,$uri,$body,$headers) {
        if ($app->value !== 7 || $method !== 'POST') throw new RuntimeException('state leaked');
        $app->value=42;
        return [201,[['Content-Type','application/json'],['X-Adapter','public-runtime']],
            json_encode(['id'=>$app->id,'uri'=>$uri,'body'=>$body],JSON_THROW_ON_ERROR)];
    }
);
""")
    ini=root/"php.ini"
    ini.write_text("max_execution_time=0\nmax_input_time=-1\nopcache.enable=1\nopcache.enable_cli=1\nopcache.validate_timestamps=0\nopcache.file_update_protection=0\nopcache.force_restart_timeout=0\nopcache.protect_memory=0\nopcache.memory_consumption=128\nopcache.jit=disable\nopcache.jit_buffer_size=0\n")
    for persistent,hot in ((False,False),(True,False),(True,True)):
        case_env=dict(env)
        case_env.pop("TENSEKAI_ISEKAI_ADAPTIVE",None)
        if persistent and not hot:case_env["TENSEKAI_ISEKAI_ADAPTIVE"]="0"
        with socket.socket() as sock:
            sock.bind(("127.0.0.1",0));port=sock.getsockname()[1]
        cfg=root/"site.toml"
        cfg.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=1\n[application]\nroot="app"\n[php]\nini="php.ini"\npersistent={str(persistent).lower()}\n')
        log=root/f"server-{persistent}-{hot}.log"
        with log.open("w") as output:
            p=subprocess.Popen([str(binary),"--config",str(cfg)],env=case_env,stdout=output,stderr=subprocess.STDOUT)
            try:
                deadline=time.monotonic()+30
                while "PHrunner listening on" not in log.read_text():
                    assert p.poll() is None and time.monotonic()<deadline,log.read_text()
                    time.sleep(.02)
                ids=[]
                for i in range(96):
                    conn=http.client.HTTPConnection("127.0.0.1",port,timeout=10)
                    try:
                        conn.request("POST",f"/api?n={i}",str(i),{"Content-Type":"text/plain"})
                        res=conn.getresponse();data=res.read()
                        assert res.status==201 and res.getheader("X-Adapter")=="public-runtime",(res.status,data,log.read_text())
                        row=json.loads(data)
                        assert row["uri"]==f"/api?n={i}" and row["body"]==str(i),row
                        ids.append(row["id"])
                    finally:conn.close()
                if persistent and hot:
                    assert len(set(ids))==1,ids
                elif persistent:
                    assert len(set(ids))==32 and ids[:32]==ids[32:64]==ids[64:],ids
                else:
                    assert len(set(ids))==96,ids
            finally:
                if p.poll() is None:p.send_signal(signal.SIGTERM)
                try:p.wait(timeout=25)
                except subprocess.TimeoutExpired:p.kill();p.wait();raise
                print(log.read_text(),end="")
            assert p.returncode==0,log.read_text()
        text=log.read_text()
        if persistent:
            assert "TENSEKAI_CORE_DEFAULT_ACTIVE" in text and "k128=on" in text,text
            assert "ISEKAI_WARM_FIXED32_DRAINED admitted=96 completed=96 abandoned=0" in text,text
        else:
            assert "TENSEKAI_CORE_DEFAULT_ACTIVE" not in text,text
        print(f"TENSEKAI_PUBLIC_ADAPTER_REGISTRATION_OK native={persistent} hot={hot} boots={len(set(ids))}",flush=True)
