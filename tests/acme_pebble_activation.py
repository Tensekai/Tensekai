#!/usr/bin/env python3
"""Activate and renew actual Pebble-issued SAN leaves in a live isolated supervisor."""
import http.client,json,os,pathlib,shutil,signal,socket,ssl,subprocess,sys,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
MASTER=ROOT/'target/master/release/tensekai-kami'
MATERIAL=pathlib.Path(sys.argv[1])
HTTP,HTTPS=18185,18186
HOSTS=('a.tensekai.test','b.tensekai.test')
OTHER='other.tensekai.test'
assert os.geteuid()==0
assert MATERIAL.is_absolute() and MATERIAL.parent==pathlib.Path('/var/lib') and MATERIAL.name.startswith('tensekai-ci-pebble-')
assert MATERIAL.stat().st_uid==0 and MATERIAL.stat().st_mode&0o777==0o700
for name in ('first.crt','first.key','second.crt','second.key','root.pem'):
    path=MATERIAL/name
    assert path.is_file() and not path.is_symlink() and path.stat().st_uid==0 and path.stat().st_mode&0o777==0o600
with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as probe:
    probe.connect(('192.0.2.1',80));ADDRESS=probe.getsockname()[0]
assert not ADDRESS.startswith('127.')
parent=pathlib.Path('/sys/fs/cgroup')/f'tensekai-pebble-activation-{os.getpid()}'
parent.mkdir()
try:
    (parent/'cgroup.subtree_control').write_text('+cpu +memory +pids')
    with tempfile.TemporaryDirectory(prefix='tensekai-pebble-live-',dir='/var/lib') as td:
        base=pathlib.Path(td);base.chmod(0o755)
        runtime=base/'runtime';shutil.copyfile(ROOT/'target/release/tensekai-runtime',runtime);runtime.chmod(0o755)
        ini=base/'php.ini';shutil.copyfile(ROOT/'php.ini',ini);ini.chmod(0o644)
        q=lambda p:json.dumps(str(p))
        web=base/'acme';(web/'.well-known/acme-challenge').mkdir(parents=True)
        token='abcDEF0123456789_abcdefghijklmnop'
        challenge=web/'.well-known/acme-challenge'/token
        challenge.write_text(token+'.'+'x'*43);challenge.chmod(0o644)
        config=f'listen="0.0.0.0:{HTTPS}"\nhttp_listen="0.0.0.0:{HTTP}"\ntls=true\npublic_tls=true\nisolate_users=true\nrestart_workers=true\ncgroup_parent={q(parent)}\n[runtimes.php85]\nbinary={q(runtime)}\nphp_version="8.5.13"\n'
        for label,hosts,uid,port,transport in [('site',HOSTS,23301,HTTPS,'both'),('other',(OTHER,),23302,HTTP,'http')]:
            app=base/label;(app/'public').mkdir(parents=True)
            script=app/'public/index.php';script.write_text('<?php echo json_encode(["site"=>'+json.dumps(label)+',"pid"=>getmypid(),"https"=>$_SERVER["HTTPS"]??"off","host"=>$_SERVER["HTTP_HOST"],"port"=>$_SERVER["SERVER_PORT"]]);')
            for item in (app,app/'public',script):os.chown(item,uid,uid)
            app.chmod(0o700);(app/'public').chmod(0o700);script.chmod(0o600)
            worker=base/(label+'.toml')
            worker.write_text(f'[server]\nlisten="0.0.0.0:{port}"\nphp_threads=2\nmax_inflight=16\nhosts={json.dumps(hosts)}\n[application]\nroot={q(app)}\n[php]\nini={q(ini)}\n')
            os.chown(worker,0,uid);worker.chmod(0o640)
            marker=base/(label+'.marker');marker.write_text(worker.name+'\n');marker.chmod(0o600)
            config+=f'[[sites]]\nhosts={json.dumps(hosts)}\ntransport="{transport}"\nruntime_id="php85"\nconfig={q(worker)}\nuid={uid}\ngid={uid}\n'
            if label=='site':config+=f'initial_tls=true\nacme_webroot={q(web)}\n'
            config+=f'[sites.limits]\ncpu_millis=2000\nmemory_mib=1024\npids_max=128\n[sites.deploy]\nmarker={q(marker)}\ngeneration_memory_mib=512\ngeneration_pids_max=64\n'
        cfg=base/'master.toml';cfg.write_text(config);cfg.chmod(0o600)
        marker=base/'site.marker';state=base/'.site.marker.last-good'
        ctx=ssl.create_default_context(cafile=str(MATERIAL/'root.pem'));ctx.set_alpn_protocols(['http/1.1'])
        insecure=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT);insecure.check_hostname=False;insecure.verify_mode=ssl.CERT_NONE
        def peer_der(label):
            pem=(MATERIAL/(label+'.crt')).read_text().split('-----END CERTIFICATE-----',1)[0]+'-----END CERTIFICATE-----'
            return ssl.PEM_cert_to_DER_cert(pem)
        def get(host,tls=False):
            with socket.create_connection((ADDRESS,HTTPS if tls else HTTP),timeout=3) as raw:
                conn=ctx.wrap_socket(raw,server_hostname=host) if tls else raw
                try:
                    der=conn.getpeercert(binary_form=True) if tls else None
                    conn.sendall(f'GET / HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n'.encode())
                    r=http.client.HTTPResponse(conn);r.begin();assert r.status==200,(host,r.status)
                    return der,json.loads(r.read())
                finally:
                    if tls:conn.close()
        def reject_tls():
            with socket.create_connection((ADDRESS,HTTPS),timeout=3) as raw:
                try:
                    with insecure.wrap_socket(raw,server_hostname=HOSTS[0]):raise AssertionError('pending site accepted TLS')
                except (ssl.SSLError,ConnectionResetError,EOFError):pass
        def check_challenge():
            c=http.client.HTTPConnection(ADDRESS,HTTP,timeout=3)
            try:
                for host in HOSTS:
                    c.request('GET','/.well-known/acme-challenge/'+token,headers={'Host':host})
                    r=c.getresponse();assert r.status==200 and r.read()==(token+'.'+'x'*43).encode()
            finally:c.close()
        def reconcile(label,key=None):
            return subprocess.run([str(MASTER),'tls-reconcile',str(cfg),HOSTS[0],str(MATERIAL/(label+'.crt')),str(MATERIAL/((key or label)+'.key')),str(MATERIAL/'root.pem')],capture_output=True,text=True,timeout=30)
        logfile=base/'master.log'
        def wait(fn):
            end=time.monotonic()+30
            while time.monotonic()<end:
                try:
                    if fn():return
                except (OSError,http.client.HTTPException):pass
                time.sleep(.05)
            raise AssertionError(logfile.read_text())
        def accepted(label):
            return state.read_bytes()==marker.read_bytes() and state.read_text().startswith('tls-renew-') and all(get(h,True)[0]==peer_der(label) for h in HOSTS)
        with logfile.open('wb') as log:
            proc=subprocess.Popen([str(MASTER),'--config',str(cfg)],cwd='/',stdout=log,stderr=subprocess.STDOUT)
            try:
                wait(lambda:logfile.read_text().count('TENSEKAI_HANDOFF_READY')==2)
                before=get(HOSTS[0])[1];other=get(OTHER)
                assert before['https']=='off' and int(before['port'])==HTTP
                assert get(HOSTS[1])[1]['pid']==before['pid']
                reject_tls();check_challenge()
                pending=marker.read_bytes()
                mismatch=reconcile('first','second')
                assert mismatch.returncode!=0 and marker.read_bytes()==pending,(mismatch.stdout,mismatch.stderr)
                first=reconcile('first')
                assert first.returncode==0,(first.stdout,first.stderr)
                wait(lambda:accepted('first'))
                active=get(HOSTS[0],True)[1]
                assert active['pid']!=before['pid'] and active['https']=='on' and int(active['port'])==HTTPS
                assert get(HOSTS[1],True)[1]['pid']==active['pid']
                assert get(HOSTS[0])[1]['pid']==active['pid'] and get(OTHER)==other
                check_challenge()
                first_marker=marker.read_bytes()
                renewed=reconcile('second')
                assert renewed.returncode==0,(renewed.stdout,renewed.stderr)
                wait(lambda:marker.read_bytes()!=first_marker and accepted('second'))
                latest=get(HOSTS[0],True)
                assert latest[1]['pid']!=active['pid'] and get(HOSTS[1],True)[1]['pid']==latest[1]['pid']
                assert get(HOSTS[0])[1]['pid']==latest[1]['pid'] and get(OTHER)==other and proc.poll() is None
                published=marker.read_bytes()
                no_op=reconcile('second')
                assert no_op.returncode==0 and 'TENSEKAI_TLS_RENEWAL_UNCHANGED' in no_op.stdout,(no_op.stdout,no_op.stderr)
                older=reconcile('first')
                assert older.returncode!=0 and 'extend active expiration' in older.stderr,(older.stdout,older.stderr)
                assert marker.read_bytes()==published and get(HOSTS[0],True)==latest and get(OTHER)==other
                check_challenge()
            except Exception:
                print(logfile.read_text(),flush=True);raise
            finally:
                if proc.poll() is None:proc.send_signal(signal.SIGTERM)
                try:proc.wait(timeout=30)
                except subprocess.TimeoutExpired:proc.kill();proc.wait()
            assert proc.returncode==0,logfile.read_text()
    print('TENSEKAI_PEBBLE_ACTIVATION_OK real issued chain, both aliases, initial TLS, renewal, no-op, rollback veto and unchanged other site',flush=True)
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
