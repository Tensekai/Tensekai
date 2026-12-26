#!/usr/bin/env python3
"""Run as root in disposable Linux CI. No host user accounts are created."""
import http.client,json,os,pathlib,shutil,signal,socket,subprocess,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
MASTER=ROOT/'target/master/release/tensekai-kami'
PORT=18145
assert os.geteuid()==0
with tempfile.TemporaryDirectory(prefix='tensekai-runtime-isolation-',dir='/var/lib') as td:
    base=pathlib.Path(td);base.chmod(0o755)
    runtime=base/'runtime';shutil.copy2(ROOT/'target/release/tensekai-runtime',runtime);runtime.chmod(0o755)
    ini=base/'php.ini';shutil.copy2(ROOT/'php.ini',ini);ini.chmod(0o644)
    ini.write_text(ini.read_text()+'\n[PHP]\ndisable_functions=shell_exec,exec,system,passthru,proc_open,popen\nmemory_limit=128M\ndisplay_errors=Off\n')
    master_secret=base/'master-secret';master_secret.write_text('master-only');master_secret.chmod(0o600)
    text=f'listen="127.0.0.1:{PORT}"\nisolate_users=true\n'
    sites=[('a.test',23101,23101),('b.test',23102,23102)]
    for i,(host,uid,gid) in enumerate(sites):
        app=base/host;(app/'public').mkdir(parents=True)
        secret=app/'secret';secret.write_text(host);secret.chmod(0o600);os.chown(secret,uid,gid)
        other=base/sites[1-i][0]/'secret'
        (app/'public/index.php').write_text('<?php echo json_encode(["pid"=>getmypid(),"own"=>file_get_contents('+json.dumps(str(secret))+'),"other"=>@file_get_contents('+json.dumps(str(other))+'),"master"=>@file_get_contents('+json.dumps(str(master_secret))+'),"shell"=>function_exists("shell_exec"),"exec"=>function_exists("exec"),"mem_before"=>ini_get("memory_limit"),"mem_change"=>ini_set("memory_limit","256M"),"mem_after"=>ini_get("memory_limit"),"display_change"=>ini_set("display_errors","1"),"unlocked"=>ini_set("precision","12")!==false]);')
        for p in (app,app/'public',app/'public/index.php'):os.chown(p,uid,gid)
        app.chmod(0o700);(app/'public').chmod(0o700);(app/'public/index.php').chmod(0o600)
        cfg=base/f'{host}.toml';cfg.write_text(f'[server]\nlisten="127.0.0.1:{PORT}"\nphp_threads=2\nmax_inflight=16\nhosts=["{host}"]\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\nlocked_ini=["memory_limit","display_errors"]\n')
        os.chown(cfg,0,gid);cfg.chmod(0o640)
        text+=f'[[sites]]\nhosts=["{host}"]\nruntime={json.dumps(str(runtime))}\nconfig={json.dumps(str(cfg))}\nuid={uid}\ngid={gid}\n'
    cfg=base/'master.toml';cfg.write_text(text);cfg.chmod(0o600)
    for tag,contents in [('duplicate',text.replace('uid=23102','uid=23101')),('root-worker',text.replace('uid=23102','uid=0')),('root-default',text.replace('isolate_users=true','isolate_users=false'))]:
        bad=base/(tag+'.toml');bad.write_text(contents);bad.chmod(0o600)
        r=subprocess.run([str(MASTER),'--config',str(bad)],capture_output=True,timeout=8)
        assert r.returncode!=0,(tag,r.stdout,r.stderr)
    cfg.chmod(0o644)
    assert subprocess.run([str(MASTER),'--config',str(cfg)],capture_output=True,timeout=8).returncode!=0
    cfg.chmod(0o600)
    logpath=base/'master.log'
    def get(host):
        c=http.client.HTTPConnection('127.0.0.1',PORT,timeout=3)
        try:
            c.request('GET','/',headers={'Host':host})
            r=c.getresponse();assert r.status==200
            return json.loads(r.read())
        finally:c.close()
    with logpath.open('wb') as log:
        p=subprocess.Popen([str(MASTER),'--config',str(cfg)],stdout=log,stderr=subprocess.STDOUT,cwd='/')
        pids=[]
        try:
            for _ in range(400):
                if p.poll() is not None:raise RuntimeError(logpath.read_text())
                if 'TENSEKAI_HANDOFF_READY' in logpath.read_text():break
                time.sleep(.05)
            else:raise RuntimeError('readiness timeout')
            for host,uid,gid in sites:
                d=get(host);assert d['own']==host and d['other'] is False and d['master'] is False,d
                assert d['shell'] is False and d['exec'] is False and d['mem_before']=='128M' and d['mem_change'] is False and d['mem_after']=='128M' and d['display_change'] is False and d['unlocked'] is True,d
                pid=d['pid'];pids.append(pid)
                status=dict(line.split(':',1) for line in pathlib.Path(f'/proc/{pid}/status').read_text().splitlines() if ':' in line)
                assert list(map(int,status['Uid'].split()))==[uid]*4,status['Uid']
                assert list(map(int,status['Gid'].split()))==[gid]*4,status['Gid']
                assert not status['Groups'].strip(),status['Groups']
                assert int(status['NoNewPrivs'])==1 and int(status['CapEff'],16)==0,status
            os.kill(pids[0],signal.SIGKILL)
            for _ in range(100):
                if 'TENSEKAI_WORKER_EXIT' in logpath.read_text():break
                time.sleep(.05)
            else:raise RuntimeError('worker death not detected')
            assert p.poll() is None and get('b.test')['pid']==pids[1]
            try:
                get('a.test')
                raise AssertionError('dead site still served')
            except (OSError,http.client.HTTPException):pass
            assert get('b.test')['own']=='b.test'
        finally:
            if p.poll() is None:p.send_signal(signal.SIGTERM)
            try:p.wait(timeout=20)
            except subprocess.TimeoutExpired:p.kill();p.wait()
        assert p.returncode==0,logpath.read_text()
        for pid in pids:assert not pathlib.Path(f'/proc/{pid}').exists(),pid
    print('TENSEKAI_HOSTING_UID_OK private site files distinct UID/GID no groups no-new-privs zero effective caps config veto dead-worker containment',flush=True)
