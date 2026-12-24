#!/usr/bin/env python3
"""Immutable native Warm accelerator gate; actual cache/JIT readback and state isolation."""
import concurrent.futures
from core_default_test import default_environment, assert_default
import http.client
import json
import os
from pathlib import Path
import re
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import time

binary=str(Path(sys.argv[1]).resolve())
owners=int(sys.argv[2]);jit=sys.argv[3]
assert owners in (1,4) and jit in ("disable","function","tracing")
capacity=owners*32
epoch_gate=os.environ.get("ISEKAI_HTTP_EPOCH_GATE")=="1"
hot_gate=os.environ.get("ISEKAI_HOT_WORLD_GATE")=="1"
assert not (hot_gate and epoch_gate)
assert not hot_gate or owners==1
transport=os.environ.get("TENSEKAI_TEST_TRANSPORT","http")
assert transport in ("http","tls","handoff-tls")
assert transport=="http" or os.environ.get("TENSEKAI_TEST_CORE_DEFAULT")=="1"
assert not epoch_gate or owners==1
here=Path(__file__).parent
def work(seed):
    v=seed&65535
    for i in range(256):v=((v*33)^(i+17))&65535
    return v
with tempfile.TemporaryDirectory() as td:
    root=Path(td);app=root/"app";(app/"public").mkdir(parents=True)
    (root/"boots").mkdir();signals=root/"signals";signals.mkdir()
    (app/"public/index.php").write_text((here/"accelerator-fixture.php").read_text())
    (app/"work.php").write_text((here/"accelerator-work.php").read_text())
    marker=app/".phrunner-generation";marker.write_text("one")
    ini=root/"php.ini"
    ini.write_text("max_execution_time=0\nmax_input_time=-1\nprecision=14\nvariables_order=GPCS\nsession.use_only_cookies=1\nsession.use_trans_sid=0\nsession.auto_start=0\ndisplay_errors=0\nlog_errors=1\nopcache.enable=1\nopcache.enable_cli=1\nopcache.validate_timestamps=0\nopcache.file_update_protection=0\nopcache.force_restart_timeout=0\nopcache.memory_consumption=128\nopcache.protect_memory=0\nopcache.jit="+jit+"\nopcache.jit_buffer_size="+("0" if jit=="disable" else "64M")+"\nopcache.jit_hot_loop=8\nopcache.jit_hot_func=8\n")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1",0));port=sock.getsockname()[1]
    cfg=root/"server.toml"
    cfg.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads={owners}\nmax_inflight={capacity}\n[application]\nroot="app"\n[php]\nini="php.ini"\npersistent=true\n')
    if transport=="handoff-tls" and epoch_gate:
        # The master clears inherited worker environment variables. Configure
        # only the all-worlds coverage pass via the satellite's supported TOML.
        # Keep the hot-world pass on the unmodified packaged defaults.
        with cfg.open("a") as config:
            config.write("[php.isekai]\ncount=32\nprewarm=0\nadaptive=false\n")
    command=[binary,"--config",str(cfg)]
    context=None
    if transport!="http":
        cert=root/"tls.crt";key=root/"tls.key"
        subprocess.run(["openssl","req","-x509","-newkey","rsa:2048","-nodes","-days","1","-subj","/CN=localhost","-addext","subjectAltName=DNS:localhost","-keyout",str(key),"-out",str(cert)],check=True,capture_output=True)
        key.chmod(0o600)
        cfg.write_text(cfg.read_text().replace("[application]\n",f'hosts=["localhost"]\n[server.tls]\ncertificate={json.dumps(str(cert))}\nprivate_key={json.dumps(str(key))}\n[application]\n'))
        context=ssl.create_default_context(cafile=str(cert))
        if transport=="handoff-tls":
            master=Path(os.environ["TENSEKAI_TEST_MASTER"]).resolve(strict=True)
            master_cfg=root/"master.toml"
            master_cfg.write_text(f'listen="127.0.0.1:{port}"\ntls=true\n[[sites]]\nhosts=["localhost"]\nruntime={json.dumps(binary)}\nconfig={json.dumps(str(cfg))}\n')
            command=[str(master),"--config",str(master_cfg)]
    env=dict(os.environ,SAKER_EXPERIMENTAL_FIXED32="1",SAKER_EXPERIMENTAL_FIXED32_ACCELERATOR="1",USE_ZEND_ALLOC="1")
    default=default_environment(env)
    if default:cfg.write_text(cfg.read_text().replace(f"max_inflight={capacity}\n",""))
    subprocess.run([binary,"--check-config",str(cfg)],env=env,check=True,timeout=15)
    log=root/"server.log"
    with log.open("w+") as output:
        p=subprocess.Popen(command,env=env,stdout=output,stderr=subprocess.STDOUT)
        def wait_for(test,seconds=5):
            deadline=time.monotonic()+seconds
            while time.monotonic()<deadline:
                assert p.poll() is None,log.read_text()
                if test():return
                time.sleep(.005)
            raise AssertionError(log.read_text())
        def call(t,delay=0,expected=200):
            conn=(http.client.HTTPSConnection("localhost",port,timeout=15,context=context) if context else http.client.HTTPConnection("127.0.0.1",port,timeout=15))
            try:
                conn.request("POST",f"/api?token={t}&delay={delay}",f"value=b{t}",{
                    "Content-Type":"application/x-www-form-urlencoded","Cookie":f"probe=c{t}"})
                r=conn.getresponse();b=r.read()
                assert r.status==expected,(t,r.status,b,log.read_text())
                if expected!=200:return b
                v=json.loads(b)
                assert r.headers.get_all("X-Isekai-Token")==[str(t)] and r.headers.get_all("Set-Cookie")==[f"probe=r{t}"]
                assert v["token"]==t and v["sum"]==sum(work(t+i) for i in range(40))+(work(t) if delay else 0),v
                assert v["scripts"]>=2,v
                j=v["jit"]
                assert bool(j["on"])==(jit!="disable"),v
                if jit!="disable":
                    assert j["enabled"] and j["kind"]==({"function":0,"tracing":5}[jit]) and j["buffer_size"]>0,v
                return v
            finally:conn.close()
        def wave(start,deploy=False):
            tokens=range(start,start+capacity)
            with concurrent.futures.ThreadPoolExecutor(max_workers=capacity) as pool:
                fs=[pool.submit(call,t,4000 if context else 2000) for t in tokens]
                wait_for(lambda:all((signals/f"{t}.ready").exists() for t in tokens),3.5 if context else 1.8)
                assert not any((signals/f"{t}.done").exists() for t in tokens)
                if deploy:
                    new=root/"new-marker";new.write_text("two");new.replace(marker)
                    wait_for(lambda:"SAKER_PERSISTENT_GENERATION epoch=2" in log.read_text(),1)
                else:call(start+999,expected=503)
                return [f.result() for f in fs]
        try:
            wait_for(lambda:("PHRUNNER_HANDOFF_READY" if transport=="handoff-tls" else "PHrunner listening on") in log.read_text(),30)
            if transport=="handoff-tls":
                # SNI selects localhost; a foreign authority cannot reach its PHP world.
                bad=http.client.HTTPSConnection("localhost",port,timeout=10,context=context)
                try:
                    bad.request("GET","/api",headers={"Host":"foreign.test"})
                    denied=bad.getresponse();denied.read();assert denied.status==421,denied.status
                finally:bad.close()
            # First fill creates exactly one independent resident boot per slot.
            first=wave(1000);second=wave(2000)
            ids={v["boot"] for v in first}
            assert len(ids)==capacity and {v["boot"] for v in second}==ids
            assert {x.name for x in (root/"boots").iterdir()}==ids
            assert max(v["hits"] for v in second)>0
            if jit!="disable":
                # At least one code allocation after entering first bootstrap,
                # not just a configured JIT buffer or enabled status.
                assert min(v["jit"]["buffer_free"] for v in second)<max(v["before"] for v in first),(first[0],second[0])
            # Same real HTTP handler, with normal response/cleanup and no
            # benchmark-only bypass. Round robin ensures each slot crosses K128.
            extra=0
            if epoch_gate:
                for t in range(10000,10000+128*capacity):
                    assert call(t)["boot"] in ids
                    extra+=1
            if hot_gate:
                # All 32 independent worlds have been exercised concurrently.
                # Now reuse exactly one verified world for two K128 blocks.
                # Identity, request bodies, cookies and headers remain checked
                # by call(); the following wave proves capacity is unchanged.
                hot_ids={call(t)["boot"] for t in range(10000,10256)}
                assert len(hot_ids)==1 and hot_ids<=ids,hot_ids
                extra+=256
            old=wave(3000,deploy=True)
            assert {v["boot"] for v in old}==ids
            b=call(9999,expected=503)
            assert b"Immutable accelerator generation changed" in b,b
            p.send_signal(signal.SIGTERM)
            assert p.wait(timeout=20)==0,log.read_text()
            out=log.read_text();print(out,end="")
            if default:assert_default(out)
            print(f"TENSEKAI_NATIVE_TRANSPORT_GATE_OK transport={transport}",flush=True)
            rows=re.findall(r"^ISEKAI_WARM_FIXED32_DRAINED admitted=(\d+) completed=(\d+) abandoned=(\d+) peak=(\d+) owner=(\d+)$",out,re.M)
            assert len(rows)==owners,rows
            assert all(int(a)==int(c) and int(b)==0 and int(peak)==32 for a,c,b,peak,o in rows),rows
            assert sum(int(r[0]) for r in rows)==capacity*3+extra,rows
            if os.environ.get("TENSEKAI_CI_FIXED32_REUSE_FIBER_STACK")=="1":
                stack_rows=re.findall(r"^ISEKAI_FIXED32_STACK_REUSE prewarmed=(\d+) hits=(\d+)$",out,re.M)
                assert len(stack_rows)==owners and all(int(hits)>0 for _,hits in stack_rows),stack_rows
            assert "SAKER_NATIVE_RECYCLE" not in out and "SAKER_NATIVE_REQUEST_REJECTED" not in out,out
            assert out.count("ISEKAI_WARM_SLOT_BOOT slot=")==capacity,out
            if hot_gate:
                assert "ISEKAI_ADAPTIVE_READY" in out,out
                epochs=re.findall(r"TENSEKAI_HTTP_EPOCH_REARM slot=(\d+) restores=(\d+) rearms=(\d+)",out)
                assert any(int(r)>=256 and int(k)>=2 for slot,r,k in epochs),epochs
                print("TENSEKAI_HOT_WORLD_GATE_OK retained=32 serial=256 concurrent=32",flush=True)
            if epoch_gate:
                epochs=re.findall(r"TENSEKAI_HTTP_EPOCH_REARM slot=(\d+) restores=(\d+) rearms=(\d+)",out)
                assert {int(slot) for slot,r,k in epochs if int(r)>=128 and int(k)>=1}==set(range(32)),epochs
                print("TENSEKAI_HTTP_K128_GATE_OK worlds=32",flush=True)
            print(f"ISEKAI_ACCELERATOR_GATE_OK owners={owners} jit={jit} capacity={capacity} cached_hits={max(v['hits'] for v in second)}")
        finally:
            if p.poll() is None:p.kill();p.wait()
            if p.returncode!=0:print(log.read_text())

