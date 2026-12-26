#!/usr/bin/env python3
"""Real non-loopback HTTP socket handoff with isolated hot deploy."""
import http.client,json,os,pathlib,shutil,signal,socket,subprocess,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
MASTER=ROOT/'target/master/release/tensekai-kami'
PORT=18183
assert os.geteuid()==0
with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as probe:
    probe.connect(('192.0.2.1',80));ADDRESS=probe.getsockname()[0]
assert not ADDRESS.startswith('127.')
parent=pathlib.Path('/sys/fs/cgroup')/f'tensekai-public-http-{os.getpid()}'
parent.mkdir()
try:
    (parent/'cgroup.subtree_control').write_text('+cpu +memory +pids')
    with tempfile.TemporaryDirectory(prefix='tensekai-public-http-',dir='/var/lib') as td:
        base=pathlib.Path(td);base.chmod(0o755)
        runtime=base/'runtime';shutil.copyfile(ROOT/'target/release/tensekai-runtime',runtime);runtime.chmod(0o755)
        ini=base/'php.ini';shutil.copyfile(ROOT/'php.ini',ini);ini.chmod(0o644)
        text=f'listen="0.0.0.0:{PORT}"\npublic_http=true\nisolate_users=true\nrestart_workers=true\ncgroup_parent={json.dumps(str(parent))}\n[runtimes.php85]\nbinary={json.dumps(str(runtime))}\nphp_version="8.5.13"\n'
        for host,uid in [('a.test',23301),('b.test',23302)]:
            app=base/host;(app/'public').mkdir(parents=True)
            script=app/'public/index.php'
            script.write_text('<?php echo json_encode(["host"=>'+json.dumps(host)+',"pid"=>getmypid(),"ip"=>$_SERVER["REMOTE_ADDR"],"https"=>$_SERVER["HTTPS"]??"off","body"=>file_get_contents("php://input")]);')
            for p in (app,app/'public',script):os.chown(p,uid,uid)
            app.chmod(0o700);(app/'public').chmod(0o700);script.chmod(0o600)
            worker=base/(host+'.toml');worker.write_text(f'[server]\nlisten="0.0.0.0:{PORT}"\nphp_threads=2\nmax_inflight=16\nhosts=["{host}"]\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\n')
            os.chown(worker,0,uid);worker.chmod(0o640)
            marker=base/(host+'.marker');marker.write_text(worker.name+'\n');marker.chmod(0o600)
            text+=f'[[sites]]\nhosts=["{host}"]\nruntime_id="php85"\nconfig={json.dumps(str(worker))}\nuid={uid}\ngid={uid}\n[sites.limits]\ncpu_millis=2000\nmemory_mib=1024\npids_max=128\n[sites.deploy]\nmarker={json.dumps(str(marker))}\ngeneration_memory_mib=512\ngeneration_pids_max=64\n'
        config=base/'master.toml';config.write_text(text);config.chmod(0o600)
        for label,bad in [('no-opt-in',text.replace('public_http=true','public_http=false')),('conflict',text.replace('public_http=true','public_http=true\npublic_tls=true\ntls=true')),('wrong-tls',text.replace('public_http=true','public_http=true\ntls=true')),('reserved-env',text.replace('uid=23301','env={TENSEKAI_PUBLIC_HTTP_HANDOFF="1"}\nuid=23301'))]:
            p=base/(label+'.toml');p.write_text(bad);p.chmod(0o600)
            r=subprocess.run([str(MASTER),'--config',str(p)],capture_output=True,timeout=15)
            assert r.returncode!=0,(label,r.stdout,r.stderr)
        r=subprocess.run([str(runtime),'--config',str(base/'a.test.toml')],user=23301,group=23301,extra_groups=[],cwd='/',capture_output=True,timeout=10)
        assert r.returncode!=0,(r.stdout,r.stderr)
        logpath=base/'master.log'
        def req(c,host,method='GET',body=None):
            c.request(method,'/',body=body,headers={'Host':host,'X-Forwarded-For':'198.51.100.7'})
            r=c.getresponse();return r.status,r.read()
        def get(host):
            c=http.client.HTTPConnection(ADDRESS,PORT,timeout=3)
            try:
                status,body=req(c,host);assert status==200,(status,body);return json.loads(body)
            finally:c.close()
        def wait(fn):
            end=time.monotonic()+30
            while time.monotonic()<end:
                try:
                    if fn():return
                except (OSError,http.client.HTTPException):pass
                time.sleep(.05)
            raise AssertionError(logpath.read_text())
        with logpath.open('wb') as log:
            p=subprocess.Popen([str(MASTER),'--config',str(config)],cwd='/',stdout=log,stderr=subprocess.STDOUT)
            try:
                wait(lambda:'TENSEKAI_HANDOFF_READY' in logpath.read_text())
                a=get('a.test');b=get('b.test')
                assert a['host']=='a.test' and b['host']=='b.test'
                assert a['ip']==b['ip']==ADDRESS and a['https']=='off',(a,b)
                c=http.client.HTTPConnection(ADDRESS,PORT,timeout=3)
                try:
                    status,body=req(c,'a.test','POST',b'payload')
                    assert status==200 and json.loads(body)['body']=='payload',(status,body)
                    status,body=req(c,'b.test');assert status==421,(status,body)
                finally:c.close()
                for host in ('unknown.test','evil.test@a.test'):
                    try:
                        get(host);raise AssertionError('unexpected route')
                    except (OSError,http.client.HTTPException):pass
                # Replace one site revision without interrupting the other.
                old=base/'a.test.toml';new=base/'a-next.toml';shutil.copyfile(old,new);os.chown(new,0,23301);new.chmod(0o640)
                marker=base/'a.test.marker';state=base/'.a.test.marker.last-good'
                tmp=base/'a.tmp';tmp.write_text(new.name+'\n');tmp.chmod(0o600);tmp.replace(marker)
                wait(lambda:state.read_text().strip()==new.name and get('a.test')['pid']!=a['pid'])
                assert get('b.test')==b and p.poll() is None
            finally:
                if p.poll() is None:p.send_signal(signal.SIGTERM)
                try:p.wait(timeout=25)
                except subprocess.TimeoutExpired:p.kill();p.wait()
            assert p.returncode==0,logpath.read_text()
    print('TENSEKAI_PUBLIC_HTTP_HANDOFF_OK original peer and body, host veto, isolated generation swap and explicit opt-in',flush=True)
finally:
    for group in parent.glob('tensekai-site-*'):
        (group/'cgroup.kill').write_text('1')
        for leaf in group.glob('generation-*'):
            for _ in range(100):
                try:leaf.rmdir();break
                except OSError:time.sleep(.05)
        for _ in range(100):
            try:group.rmdir();break
            except OSError:time.sleep(.05)
    parent.rmdir()
