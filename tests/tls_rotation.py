#!/usr/bin/env python3
"""Real isolated TLS generation rotation without master restart."""
import http.client,json,os,pathlib,shutil,signal,socket,ssl,subprocess,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
MASTER=ROOT/'target/master/release/tensekai-kami'
PORT=18147
PUBLIC=os.environ.get('TENSEKAI_TEST_PUBLIC_TLS')=='1'
LISTEN='0.0.0.0' if PUBLIC else '127.0.0.1'
ADDRESS='127.0.0.1'
if PUBLIC:
    with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as probe:
        probe.connect(('192.0.2.1',80));ADDRESS=probe.getsockname()[0]
    assert not ADDRESS.startswith('127.'),ADDRESS
assert os.geteuid()==0
parent=pathlib.Path('/sys/fs/cgroup')/f'tensekai-tls-rotation-{os.getpid()}'
parent.mkdir()
try:
    (parent/'cgroup.subtree_control').write_text('+cpu +memory +pids')
    with tempfile.TemporaryDirectory(prefix='tensekai-tls-',dir='/var/lib') as td:
        base=pathlib.Path(td);base.chmod(0o755)
        runtime=base/'runtime';shutil.copyfile(ROOT/'target/release/tensekai-runtime',runtime);runtime.chmod(0o755)
        def certificate(label,host,days=2):
            cert=base/(label+'.crt');key=base/(label+'.key')
            subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days',str(days),'-subj',f'/CN={host}','-addext',f'subjectAltName=DNS:{host}','-keyout',str(key),'-out',str(cert)],check=True,capture_output=True)
            key.chmod(0o600);return cert,key
        old,oldkey=certificate('old','a.test')
        new,newkey=certificate('new','a.test',days=3)
        other,otherkey=certificate('other','b.test')
        trust=base/'trust.pem';trust.write_text(old.read_text()+new.read_text()+other.read_text())
        ini=base/'php.ini';shutil.copyfile(ROOT/'php.ini',ini);ini.chmod(0o644)
        config=f'listen="{LISTEN}:{PORT}"\ntls=true\npublic_tls={str(PUBLIC).lower()}\nisolate_users=true\nrestart_workers=true\ncgroup_parent={json.dumps(str(parent))}\n[runtimes.php85]\nbinary={json.dumps(str(runtime))}\nphp_version="8.5.13"\n'
        marker=base/'a.marker';state=base/'.a.marker.last-good'
        for host,uid,cert,key in [('a.test',23301,old,oldkey),('b.test',23302,other,otherkey)]:
            app=base/host;(app/'public').mkdir(parents=True);script=app/'public/index.php'
            script.write_text('<?php echo json_encode(["pid"=>getmypid(),"https"=>$_SERVER["HTTPS"]??"off","remote"=>$_SERVER["REMOTE_ADDR"]]);')
            for p in (app,app/'public',script):os.chown(p,uid,uid)
            app.chmod(0o700);(app/'public').chmod(0o700);script.chmod(0o600)
            worker_key=base/(host+'.key');shutil.copyfile(key,worker_key);os.chown(worker_key,0,uid);worker_key.chmod(0o640)
            worker=base/(host+'.toml')
            worker.write_text(f'[server]\nlisten="{LISTEN}:{PORT}"\nphp_threads=2\nmax_inflight=16\nhosts=["{host}"]\n[server.tls]\ncertificate={json.dumps(str(cert))}\nprivate_key={json.dumps(str(worker_key))}\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\n')
            os.chown(worker,0,uid);worker.chmod(0o640)
            config+=f'[[sites]]\nhosts=["{host}"]\nruntime_id="php85"\nconfig={json.dumps(str(worker))}\nuid={uid}\ngid={uid}\n[sites.limits]\ncpu_millis=2000\nmemory_mib=1024\npids_max=128\n'
            if host=='a.test' or PUBLIC:
                site_marker=marker if host=='a.test' else base/'b.marker'
                site_marker.write_text(worker.name+'\n');site_marker.chmod(0o600)
                config+=f'[sites.deploy]\nmarker={json.dumps(str(site_marker))}\ngeneration_memory_mib=512\ngeneration_pids_max=64\n'
        cfg=base/'master.toml';cfg.write_text(config);cfg.chmod(0o600)
        if PUBLIC:
            for label,bad in [('no-opt-in',config.replace('public_tls=true','public_tls=false')),
                              ('no-tls',config.replace('tls=true','tls=false',1)),
                              ('reserved-uid',config.replace('uid=23301','uid=65534'))]:
                bad_path=base/(label+'.toml');bad_path.write_text(bad);bad_path.chmod(0o600)
                assert subprocess.run([str(MASTER),'--config',str(bad_path)],capture_output=True,timeout=15).returncode!=0,label
            # Direct native invocation remains unable to bind public addresses.
            r=subprocess.run([str(runtime),'--config',str(base/'a.test.toml')],user=23301,group=23301,extra_groups=[],cwd='/',capture_output=True,timeout=10)
            assert r.returncode!=0,(r.stdout,r.stderr)
        logfile=base/'master.log'
        context=ssl.create_default_context(cafile=str(trust));context.set_alpn_protocols(['http/1.1'])
        def get(host):
            with socket.create_connection((ADDRESS,PORT),timeout=3) as raw:
                with context.wrap_socket(raw,server_hostname=host) as s:
                    der=s.getpeercert(binary_form=True)
                    s.sendall(f'GET / HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n'.encode())
                    r=http.client.HTTPResponse(s);r.begin();assert r.status==200
                    return der,json.loads(r.read())
        def wait(fn):
            end=time.monotonic()+30
            while time.monotonic()<end:
                try:
                    if fn():return
                except (OSError,http.client.HTTPException):pass
                time.sleep(.05)
            raise AssertionError(logfile.read_text())
        def rotate(cert,key,name):
            return subprocess.run([str(MASTER),'tls-rotate',str(cfg),'a.test',str(cert),str(key),str(trust),name],capture_output=True,text=True,timeout=30)
        with logfile.open('wb') as log:
            p=subprocess.Popen([str(MASTER),'--config',str(cfg)],cwd='/',stdout=log,stderr=subprocess.STDOUT)
            try:
                wait(lambda:'TENSEKAI_HANDOFF_READY' in logfile.read_text())
                before=get('a.test');unchanged=get('b.test');prior=marker.read_bytes()
                assert before[0]==ssl.PEM_cert_to_DER_cert(old.read_text())
                assert before[1]['remote']==ADDRESS,(before,ADDRESS)
                assert rotate(new,oldkey,'mismatch.toml').returncode!=0
                assert rotate(other,otherkey,'wrong-host.toml').returncode!=0
                assert marker.read_bytes()==prior and get('a.test')==before
                r=rotate(new,newkey,'renewed.toml');assert r.returncode==0 and 'TENSEKAI_TLS_ROTATION_REQUESTED' in r.stdout,(r.stdout,r.stderr)
                wait(lambda:state.read_text().strip()=='renewed.toml' and get('a.test')[0]==ssl.PEM_cert_to_DER_cert(new.read_text()))
                active=get('a.test');assert active[1]['pid']!=before[1]['pid'] and active[1]['https']=='on'
                assert get('b.test')==unchanged and p.poll() is None
                key_copy=base/'renewed.key.pem'
                assert key_copy.stat().st_uid==0 and key_copy.stat().st_gid==23301 and key_copy.stat().st_mode&0o777==0o640
                assert rotate(new,newkey,'renewed.toml').returncode!=0
                tmp=base/'rollback.tmp';tmp.write_text('a.test.toml\n');tmp.chmod(0o600);tmp.replace(marker)
                wait(lambda:state.read_text().strip()=='a.test.toml' and get('a.test')[0]==before[0])
                assert get('b.test')==unchanged and p.poll() is None
                # Model the stable Certbot live symlinks into a trusted archive.
                live=base/'live';live.mkdir()
                (live/'fullchain.pem').symlink_to(new)
                (live/'privkey.pem').symlink_to(newkey)
                def reconcile(cert,key):
                    return subprocess.run([str(MASTER),'tls-reconcile',str(cfg),'a.test',str(cert),str(key),str(trust)],capture_output=True,text=True,timeout=30)
                r=reconcile(live/'fullchain.pem',live/'privkey.pem')
                assert r.returncode==0 and 'TENSEKAI_TLS_ROTATION_REQUESTED' in r.stdout,(r.stdout,r.stderr)
                wait(lambda:state.read_bytes()==marker.read_bytes() and state.read_text().startswith('tls-renew-') and get('a.test')[0]==active[0])
                renewed=get('a.test');published=marker.read_bytes()
                # Repeated scheduled runs and Certbot no-op must not restart
                # the satellite or write a new revision.
                r=reconcile(live/'fullchain.pem',live/'privkey.pem')
                assert r.returncode==0 and 'TENSEKAI_TLS_RENEWAL_UNCHANGED' in r.stdout,(r.stdout,r.stderr)
                assert marker.read_bytes()==published and get('a.test')==renewed
                r=reconcile(old,oldkey)
                assert r.returncode!=0 and 'extend active expiration' in r.stderr,r.stderr
                assert marker.read_bytes()==published and get('a.test')==renewed
                assert reconcile(new,oldkey).returncode!=0
                assert get('b.test')==unchanged and p.poll() is None
                if PUBLIC:
                    # SNI remains authoritative; arbitrary Host cannot select
                    # another tenant after handoff.
                    with socket.create_connection((ADDRESS,PORT),timeout=3) as raw:
                        with context.wrap_socket(raw,server_hostname='a.test') as sock:
                            sock.sendall(b'GET / HTTP/1.1\r\nHost: b.test\r\nConnection: close\r\n\r\n')
                            r=http.client.HTTPResponse(sock);r.begin();assert r.status==421,r.status
                    unverified=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT);unverified.check_hostname=False;unverified.verify_mode=ssl.CERT_NONE
                    for host in ('unknown.test',None):
                        with socket.create_connection((ADDRESS,PORT),timeout=3) as raw:
                            try:
                                with unverified.wrap_socket(raw,server_hostname=host):raise AssertionError('unexpected SNI route')
                            except (ssl.SSLError,OSError):pass
            finally:
                if p.poll() is None:p.send_signal(signal.SIGTERM)
                try:p.wait(timeout=30)
                except subprocess.TimeoutExpired:p.kill();p.wait()
            assert p.returncode==0,logfile.read_text()
        print('TENSEKAI_TLS_ROTATION_OK certificate/key/hostname checks isolated generation rotation and rollback',flush=True)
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
