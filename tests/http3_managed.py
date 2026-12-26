#!/usr/bin/env python3
"""Real isolated multi-site QUIC on one public UDP port, TLS rotation and drain."""
import asyncio, contextlib, http.client, json, os, pathlib, shutil, signal, socket, ssl, subprocess, tempfile, time
from aioquic.asyncio import connect
from aioquic.h3.connection import H3_ALPN
from aioquic.quic.configuration import QuicConfiguration
from http3_ingress import Client
ROOT=pathlib.Path(__file__).resolve().parents[1]
MASTER=ROOT/'target/master/release/tensekai-kami'
assert os.geteuid()==0
with socket.socket(socket.AF_INET,socket.SOCK_DGRAM) as probe:
    probe.connect(('192.0.2.1',80));ADDRESS=probe.getsockname()[0]
assert not ADDRESS.startswith('127.')
with socket.socket() as probe:
    probe.bind((ADDRESS,0));PORT=probe.getsockname()[1]
parent=pathlib.Path('/sys/fs/cgroup')/f'tensekai-http3-{os.getpid()}'
parent.mkdir()
def quoted(v):return json.dumps(str(v))
try:
    (parent/'cgroup.subtree_control').write_text('+cpu +memory +pids')
    with tempfile.TemporaryDirectory(prefix='tensekai-http3-',dir='/var/lib') as td:
        base=pathlib.Path(td);base.chmod(0o755)
        runtime=base/'runtime';shutil.copyfile(ROOT/'target/release/tensekai-runtime',runtime);runtime.chmod(0o755)
        ini=base/'php.ini';shutil.copyfile(ROOT/'php.ini',ini);ini.chmod(0o644)
        def certificate(label,host,days=2):
            cert=base/(label+'.crt');key=base/(label+'.key')
            subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days',str(days),'-subj',f'/CN={host}','-addext',f'subjectAltName=DNS:{host}','-keyout',str(key),'-out',str(cert)],check=True,capture_output=True)
            key.chmod(0o600);cert.chmod(0o644);return cert,key
        a,ak=certificate('a','a.test');b,bk=certificate('b','b.test');renewed,rk=certificate('renewed','a.test',3)
        trust=base/'trust.pem';trust.write_text(a.read_text()+b.read_text()+renewed.read_text())
        master=f'listen="{ADDRESS}:{PORT}"\ntls=true\npublic_tls=true\nhttp3=true\nisolate_users=true\nrestart_workers=true\ncgroup_parent={quoted(parent)}\n[runtimes.php85]\nbinary={quoted(runtime)}\nphp_version="8.5.13"\n'
        for host,uid,cert,key in [('a.test',23311,a,ak),('b.test',23312,b,bk)]:
            app=base/host;public=app/'public';public.mkdir(parents=True)
            script=public/'index.php'
            script.write_text("""<?php
$host="""+json.dumps(host)+""";
if (parse_url($_SERVER['REQUEST_URI'],PHP_URL_PATH)==='/slow') {
    $root=dirname(__DIR__);file_put_contents($root.'/entered','1');$until=microtime(true)+15;
    while (!file_exists($root.'/release') && microtime(true)<$until) {usleep(20000);clearstatcache();}
}
header('Content-Type: application/json');
echo json_encode(['host'=>$host,'pid'=>getmypid(),'ip'=>$_SERVER['REMOTE_ADDR'],'proto'=>$_SERVER['SERVER_PROTOCOL'],'https'=>$_SERVER['HTTPS']??'off']);
""")
            for path in (app,public,script):os.chown(path,uid,uid)
            app.chmod(0o700);public.chmod(0o700);script.chmod(0o600)
            worker_key=base/(host+'.key');shutil.copyfile(key,worker_key);os.chown(worker_key,0,uid);worker_key.chmod(0o640)
            worker=base/(host+'.toml')
            worker.write_text(f'[server]\nlisten="{ADDRESS}:{PORT}"\nphp_threads=2\nmax_inflight=16\nhosts=["{host}"]\n[server.tls]\ncertificate={quoted(cert)}\nprivate_key={quoted(worker_key)}\n[server.http3]\nmax_connections=16\nmax_streams=8\n[application]\nroot={quoted(app)}\n[php]\nini={quoted(ini)}\n')
            os.chown(worker,0,uid);worker.chmod(0o640)
            marker=base/(host+'.marker');marker.write_text(worker.name+'\n');marker.chmod(0o600)
            master+=f'[[sites]]\nhosts=["{host}"]\nruntime_id="php85"\nconfig={quoted(worker)}\nuid={uid}\ngid={uid}\n[sites.limits]\ncpu_millis=2000\nmemory_mib=1024\npids_max=128\n[sites.deploy]\nmarker={quoted(marker)}\ngeneration_memory_mib=512\ngeneration_pids_max=64\n'
        cfg=base/'master.toml';cfg.write_text(master);cfg.chmod(0o600)
        log=base/'master.log'
        def tcp(host):
            ctx=ssl.create_default_context(cafile=str(trust))
            with socket.create_connection((ADDRESS,PORT),timeout=3) as raw:
                with ctx.wrap_socket(raw,server_hostname=host) as s:
                    s.sendall(f'GET / HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n'.encode())
                    r=http.client.HTTPResponse(s);r.begin()
                    assert r.status==200
                    return json.loads(r.read()),r.getheader('Alt-Svc'),s.getpeercert(binary_form=True)
        async def until(fn,seconds=20):
            end=time.monotonic()+seconds
            while time.monotonic()<end:
                try:
                    result=fn()
                    if result:return result
                except (OSError,http.client.HTTPException):pass
                await asyncio.sleep(.05)
            raise AssertionError(log.read_text())
        def connect_site(host,cert):
            config=QuicConfiguration(is_client=True,alpn_protocols=H3_ALPN,server_name=host,verify_mode=ssl.CERT_REQUIRED)
            config.load_verify_locations(cafile=str(cert))
            return connect(ADDRESS,PORT,configuration=config,create_protocol=Client)
        async def get(client,host,path='/'):
            s,h,b=await client.request(path,authority=host)
            assert s==200,(host,s,b)
            obj=json.loads(b);assert obj['host']==host and obj['proto']=='HTTP/3.0' and obj['https']=='on' and obj['ip']==ADDRESS,obj
            return obj
        async def reject_new(host,cert):
            async def attempt():
                async with connect_site(host,cert):pass
            try:await asyncio.wait_for(attempt(),3)
            except (asyncio.TimeoutError,ConnectionError):return
            raise AssertionError(f'unexpected QUIC connection for {host}')
        async def suite():
            await until(lambda:tcp('a.test')[0]['pid'] and tcp('b.test')[0]['pid'])
            assert tcp('a.test')[1]==tcp('b.test')[1]==f'h3=":{PORT}"; ma=60'
            async with connect_site('a.test',a) as ca,connect_site('b.test',b) as cb:
                aa,bb=await asyncio.gather(get(ca,'a.test'),get(cb,'b.test'))
                assert aa['pid']!=bb['pid']
                assert (await ca.request('/',authority='b.test'))[0] in (400,421)
                assert (await cb.request('/',authority='a.test'))[0] in (400,421)
                # Hold an actual request open during certificate rotation.
                slow=asyncio.create_task(get(ca,'a.test','/slow'))
                try:
                    await until(lambda:(base/'a.test'/'entered').exists(),5)
                    result=await asyncio.to_thread(subprocess.run,[str(MASTER),'tls-rotate',str(cfg),'a.test',str(renewed),str(rk),str(trust),'a-next.toml'],capture_output=True,text=True,timeout=25)
                    assert result.returncode==0,(result.stdout,result.stderr)
                    await until(lambda:tcp('a.test')[0]['pid']!=aa['pid'])
                    # Release the old request only after new TCP generation is published.
                    (base/'a.test'/'release').write_text('1')
                    assert (await slow)['pid']==aa['pid']
                    assert await get(cb,'b.test')==bb
                    # New trust contains only the replacement cert, not the old one.
                    async with connect_site('a.test',renewed) as new:
                        newer=await get(new,'a.test')
                        assert newer['pid']!=aa['pid']
                        assert newer['pid']==tcp('a.test')[0]['pid']
                    assert tcp('a.test')[2]==ssl.PEM_cert_to_DER_cert(renewed.read_text())
                finally:
                    (base/'a.test'/'release').write_text('1')
                    if not slow.done():slow.cancel()
                await reject_new('unknown.test',trust)
                assert await get(cb,'b.test')==bb
                # Disable H3 by a new, valid site revision; other host remains H3.
                revision=base/'a-no-h3.toml'
                current=base/(base/'.a.test.marker.last-good').read_text().strip()
                source=current.read_text()
                # Keep the exact certificate and all existing settings.
                import re
                source=re.sub(r'(?m)^\[server\.http3\]\s*\n(?:[^\[\n].*\n|\s*\n)*','',source)
                assert '[server.http3]' not in source
                revision.write_text(source);os.chown(revision,0,23311);revision.chmod(0o640)
                tmp=base/'publish.tmp';tmp.write_text(revision.name+'\n');tmp.chmod(0o600);tmp.replace(base/'a.test.marker')
                await until(lambda:tcp('a.test')[1] is None and tcp('a.test')[0]['pid']!=newer['pid'])
                await reject_new('a.test',renewed)
                assert await get(cb,'b.test')==bb
        with log.open('wb') as output:
            process=subprocess.Popen([str(MASTER),'--config',str(cfg)],cwd='/',stdout=output,stderr=subprocess.STDOUT)
            try:
                asyncio.run(asyncio.wait_for(suite(),90))
                assert process.poll() is None
            except Exception:
                print(log.read_text(),flush=True);raise
            finally:
                if process.poll() is None:process.send_signal(signal.SIGTERM)
                try:process.wait(timeout=25)
                except subprocess.TimeoutExpired:process.kill();process.wait()
            assert process.returncode==0,log.read_text()
        print('SERVER_HTTP3_MANAGED_OK',flush=True)
finally:
    for path in sorted(parent.rglob('*'),key=lambda p:len(p.parts),reverse=True):
        if path.is_dir():
            try:path.rmdir()
            except OSError:pass
    parent.rmdir()
