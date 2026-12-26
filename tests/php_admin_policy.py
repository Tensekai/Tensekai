#!/usr/bin/env python3
"""Native Zend restrictions survive repeated classic and persistent requests."""
import http.client,json,pathlib,signal,subprocess,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
BIN=ROOT/'target/release/tensekai-runtime'
PORT=18158
with tempfile.TemporaryDirectory(prefix='tensekai-admin-policy-') as td:
    base=pathlib.Path(td);app=base/'app';public=app/'public';public.mkdir(parents=True)
    ini=base/'php.ini';ini.write_text((ROOT/'php.ini').read_text()+'\n[PHP]\ndisable_functions=shell_exec,exec,system,passthru,proc_open,popen\nmemory_limit=128M\n')
    (app/'.tensekai-generation').write_text('one')
    (public/'index.php').write_text('''<?php
function policy_probe() {
    $old=ini_get("memory_limit");
    $change=ini_set("memory_limit","256M");
    $restore=ini_restore("memory_limit");
    $called=false;
    try { shell_exec("printf harmless"); $called=true; } catch (Throwable $e) {}
    return ["old"=>$old,"change"=>$change,"after"=>ini_get("memory_limit"),"shell"=>function_exists("shell_exec"),"called"=>$called,"unlocked"=>ini_set("precision","12")!==false,"pid"=>getmypid()];
}
if (function_exists("tensekai_on_request")) {
    tensekai_on_request(static fn(array $r)=>["status"=>200,"headers"=>["Content-Type: application/json"],"body"=>json_encode(policy_probe()+["auth"=>$r["server"]["HTTP_AUTHORIZATION"]??null])]);
} else {
    echo json_encode(policy_probe()+["auth"=>$_SERVER["HTTP_AUTHORIZATION"]??null]);
}
''')
    cfg=base/'worker.toml';rules=app/'Madosho.rules'
    def config(persistent,locked):
        cfg.write_text(f'[server]\nlisten="127.0.0.1:{PORT}"\nphp_threads=2\nmax_inflight=16\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\npersistent={str(persistent).lower()}\nlocked_ini={json.dumps(locked)}\n')
    def get():
        c=http.client.HTTPConnection('127.0.0.1',PORT,timeout=3)
        try:
            c.request('GET','/',headers={'Authorization':'Bearer fixture'})
            r=c.getresponse();assert r.status==200;return json.loads(r.read())
        finally:c.close()
    def wait_for(fn):
        end=time.monotonic()+12
        while time.monotonic()<end:
            try:
                if fn():return
            except (OSError,http.client.HTTPException):pass
            time.sleep(.05)
        raise AssertionError('readiness timeout')
    for persistent in (False,True):
        config(persistent,['memory_limit','display_errors'])
        rules.write_text('Authorization On')
        with (base/'worker.log').open('wb') as log:
            p=subprocess.Popen([str(BIN),'--config',str(cfg)],cwd=ROOT,stdout=log,stderr=subprocess.STDOUT)
            try:
                wait_for(lambda:get()['auth']=='Bearer fixture')
                for _ in range(12):
                    d=get()
                    assert d['old']=='128M' and d['change'] is False and d['after']=='128M' and d['shell'] is False and d['called'] is False and d['unlocked'] is True,d
                rules.write_text('Authorization Off')
                wait_for(lambda:get()['auth'] is None)
                for _ in range(12):
                    d=get();assert d['auth'] is None and d['change'] is False and d['after']=='128M' and d['pid']==p.pid,d
            finally:
                if p.poll() is None:p.send_signal(signal.SIGTERM)
                try:p.wait(timeout=20)
                except subprocess.TimeoutExpired:p.kill();p.wait()
            assert p.returncode==0,(base/'worker.log').read_text()
    config(False,['nonexistent_tensekai_ini'])
    rejected=subprocess.run([str(BIN),'--config',str(cfg)],cwd=ROOT,capture_output=True,timeout=15)
    assert rejected.returncode!=0 and b'TENSEKAI_UNKNOWN_LOCKED_INI' in rejected.stderr,rejected.stderr
print('TENSEKAI_PHP_ADMIN_POLICY_OK classic persistent native disabled functions locked ini_set and ini_restore unlocked settings authorization reload unknown directive rejection',flush=True)
