#!/usr/bin/env python3
"""Original owner under direct TLS and actual per-site master handoff.

Only the explicitly qualified CI deployment is opted in. The Classic tenant,
including its configured nested mount, uses the same executable without that
selector. No claim of public isolated deployment or multi-world mounts.
"""
import concurrent.futures as cf
import http.client
import json
import os
import pathlib
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import time

binary, master, out = (pathlib.Path(x).resolve() for x in sys.argv[1:4])
out.mkdir(parents=True, exist_ok=True)
assert os.environ.get("GITHUB_ACTIONS") == "true", "CI only"
generic = "--generic" in sys.argv[4:]
root = pathlib.Path(__file__).resolve().parents[1]
q = json.dumps


def port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait(p, log, token):
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        text = log.read_text()
        if token in text:
            return
        assert p.poll() is None, text[-12000:]
        time.sleep(.1)
    raise AssertionError(log.read_text()[-12000:])


def stop(p, log):
    if p.poll() is None:
        p.send_signal(signal.SIGTERM)
    try:
        p.wait(timeout=60)
    except subprocess.TimeoutExpired:
        p.kill()
        p.wait()
        raise
    assert p.returncode == 0, log.read_text()[-16000:]


def worker_conf(app, ini, host, port, cert, key, probe, conf=None):
    conf = conf or app.parent / (host + ".toml")
    conf.write_text(
        f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=1\nmax_inflight=128\nhosts=[{q(host)}]\n'
        'http2_max_streams=3\n[server.tls]\n'
        f'certificate={q(str(cert))}\nprivate_key={q(str(key))}\nreject_expired=true\n'
        f'[application]\nroot={q(str(app))}\n[php]\nini={q(str(ini))}\n'
        + ("persistent=true\n" if probe else 'entrypoints=["/index.php","/child/index.php"]\napplication_roots={"/child"="child-app"}\n')
        + '[access.connections]\nmax_total=32\nmax_per_ip=32\n'
    )
    return conf


def fixture(app, host, probe):
    (app / "public").mkdir(parents=True)
    (app / "public/tenant.txt").write_text(host)
    (app / "secret.txt").write_text("PRIVATE-" + host)
    (app / "Madosho").write_text("isekai=" + ("true" if probe else "false") + "\n")
    if probe:
        (app / ".phrunner-generation").write_text("1\n")
        # The ordinary four-argument contract is kept for the original owner.
        # --generic exercises the independent shared-adapter lifecycle patch.
        prefix = '<?php\n'
        if generic:
            prefix += 'require ' + q(str(root / "adapters/runtime/src/Runtime.php")) + ';\n'
            prefix += '\\Tensekai\\Runtime::run(static fn()=>bin2hex(random_bytes(12)), static function($boot,$method,$uri,$body,$headers){\n'
        else:
            prefix += '$GLOBALS["boot"]=bin2hex(random_bytes(12));\n'
            prefix += 'function tensei_http_dispatch($method,$uri,$body,$headers){ $boot=$GLOBALS["boot"];\n'
        code = prefix + r'''
            static $previous=null,$counter=0;
            $h=array_change_key_case(array_column($headers,1,0),CASE_LOWER);
            $payload=['site'=>SITE,'boot'=>$boot,'previous'=>$previous,'count'=>++$counter,
                      'host'=>$h['host']??null,'identity'=>$h['x-fixture-identity']??null,
                      'path'=>$uri,'method'=>$method,'body'=>$body];
            $previous=$payload['identity'];
            if (parse_url($uri,PHP_URL_PATH)!=='/probe')
                return [404,[['Content-Type','text/plain']],'not found'];
            META
            return [200,[['Content-Type','application/json']],json_encode($payload,JSON_THROW_ON_ERROR)];
        '''.replace('SITE',q(host)).replace('META',
             '$payload["https"]=$_SERVER["HTTPS"]??"off";$payload["protocol"]=$_SERVER["SERVER_PROTOCOL"]??null;$payload["remote"]=$_SERVER["REMOTE_ADDR"]??null;' if generic else '')
        code += '});\n' if generic else '}\n'
        (app / 'public/index.php').write_text(code)
    else:
        (app / 'public/child').mkdir()
        (app / 'child-app').mkdir()
        (app / 'child-app/Madosho').write_text('isekai=false\n')
        for name, mount in [('public/index.php', 'root'), ('public/child/index.php', 'child')]:
            (app / name).write_text('<?php echo json_encode(["site"=>'+q(host)+',"mount"=>'+q(mount)+',"boot"=>bin2hex(random_bytes(12)),"https"=>$_SERVER["HTTPS"]??"off","protocol"=>$_SERVER["SERVER_PROTOCOL"]??null]);')


with tempfile.TemporaryDirectory(prefix="probe-owner-hosting-") as temp:
    base = pathlib.Path(temp)
    ini = base / 'runtime.ini'
    ini.write_text('precision=14\nmax_execution_time=0\nmax_input_time=-1\nopcache.enable=1\nopcache.enable_cli=1\nopcache.validate_timestamps=0\nopcache.file_update_protection=0\nopcache.memory_consumption=128\nopcache.jit=tracing\nopcache.jit_buffer_size=128M\nrealpath_cache_size=4M\nrealpath_cache_ttl=120\nsession.auto_start=0\nvariables_order=GPCS\ndisplay_errors=0\nlog_errors=1\n')
    managed_port, direct_port = port(), port()
    while direct_port == managed_port:
        direct_port = port()
    hosts = ('a.test', 'b.test', 'classic.test')
    certs, keys, configs, apps = {}, {}, {}, {}
    master_text = f'listen="127.0.0.1:{managed_port}"\ntls=true\naudit_log=true\n'
    for host in hosts:
        app = base / ('app-' + host)
        apps[host] = app
        probe = host != 'classic.test'
        fixture(app, host, probe)
        cert, key = base/(host+'.crt'), base/(host+'.key')
        subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1','-subj','/CN='+host,'-addext','subjectAltName=DNS:'+host,'-keyout',str(key),'-out',str(cert)],check=True,capture_output=True)
        key.chmod(0o600)
        certs[host], keys[host] = cert, key
        conf = worker_conf(app,ini,host,managed_port,cert,key,probe)
        configs[host] = conf
        master_text += f'[[sites]]\nhosts=[{q(host)}]\nruntime={q(str(binary))}\nconfig={q(str(conf))}\n'
        if probe:
            master_text += 'env={PHRUNNER_CI_PROBE_OWNER="buffered"}\n' if generic else 'env={PHRUNNER_CI_PROBE_OWNER="1"}\n'
    master_conf = base/'master.toml'
    master_conf.write_text(master_text)
    ca = base/'ca.pem'
    ca.write_text(''.join(cert.read_text() for cert in certs.values()))
    context = ssl.create_default_context(cafile=str(ca))
    context.set_alpn_protocols(['http/1.1'])

    def connect(host, port):
        raw=socket.create_connection(('127.0.0.1',port),timeout=10)
        try:
            sock=context.wrap_socket(raw,server_hostname=host)
            assert sock.selected_alpn_protocol()=='http/1.1'
            assert sock.getpeercert(binary_form=True)==ssl.PEM_cert_to_DER_cert(certs[host].read_text())
            return sock
        except BaseException:
            raw.close()
            raise

    def request(sock, authority, path='/probe', token=None, body=b''):
        hdr=f'{"POST" if body else "GET"} {path} HTTP/1.1\r\nHost: {authority}\r\nConnection: keep-alive\r\n'
        if token is not None:
            hdr+=f'X-Fixture-Identity: {token}\r\n'
        if body:
            hdr+=f'Content-Length: {len(body)}\r\nContent-Type: application/octet-stream\r\n'
        sock.sendall(hdr.encode()+b'\r\n'+body)
        r=http.client.HTTPResponse(sock)
        r.begin()
        return r.status,r.getheader('X-Tensei-Owner'),r.read()

    def verify(host, port, batches=4):
        def block(block_id):
            boot=set()
            with connect(host,port) as sock:
                for i in range(100):
                    token=f'{host}-{block_id}-{i}' if i%2==0 else None
                    payload=b'payload' if i%3==0 else b''
                    path=f'/probe?i={i}'
                    status,owner,raw=request(sock,host,path,token,payload)
                    assert status==200 and owner=='0',(status,owner,raw)
                    data=json.loads(raw)
                    boot.add(data.pop('boot'))
                    expected={'site':host,'previous':None,'count':1,'host':host,'identity':token,'path':path,'method':'POST' if payload else 'GET','body':payload.decode()}
                    if generic:
                        expected.update(https='on',protocol='HTTP/1.1',remote='127.0.0.1')
                    assert data==expected,(data,expected)
                assert request(sock,host,'/tenant.txt')==(200,None,host.encode())
                status,owner,raw=request(sock,host,'/secret.txt')
                assert status==404 and b'PRIVATE-' not in raw,(status,raw)
                assert request(sock,'classic.test')[0]==421
            return boot
        with cf.ThreadPoolExecutor(max_workers=batches) as pool:
            boots=set.union(*pool.map(block,range(batches)))
        assert len(boots)==1,boots
        return next(iter(boots))

    # Standalone TLS goes through the same ingress and probe owner. No
    # supervisor marker needed, no plaintext numerical claim.
    standalone_app=apps['a.test']
    direct_copy=worker_conf(standalone_app,ini,'a.test',direct_port,certs['a.test'],keys['a.test'],True,base/'direct.toml')
    env=dict(os.environ,TENSEKAI_CI_PROBE_OWNER='1',TENSEI_APP=str(standalone_app),
        TENSEI_BOOTSTRAP=str(standalone_app/'public/index.php'),TENSEI_RESET_MODE='tracked-verified',
        TENSEI_TRACKED_EPOCH='128',TENSEI_NATIVE_PREFIX='all',TENSEI_SCAN_VEC='128',
        TENSEI_MAP_COPY='block256',TENSEI_PHASE_TELEMETRY='0',PHP_INI_SCAN_DIR='',USE_ZEND_ALLOC='1')
    if generic:env['TENSEI_BUFFERED_ENTRYPOINT']='1'
    log=out/'direct-tls.log'
    with log.open('wb') as stream:
        p=subprocess.Popen([binary,'--config',direct_copy],env=env,stdout=stream,stderr=subprocess.STDOUT)
        try:
            wait(p,log,'PHrunner listening on https://')
            direct_boot=verify('a.test',direct_port)
        finally:
            stop(p,log)
    assert log.read_text().count('TENSEI_HTTP_OWNER_DRAINED')==1
    assert 'TENSEKAI_PRODUCT_PROBE_DRAINED owners=1' in log.read_text()
    print('PRODUCT_PROBE_DIRECT_TLS_OK',flush=True)

    # Reject the master migration selector outside CI, before starting a
    # subprocess or opening an HTTP/TLS socket.
    no_ci=dict(os.environ)
    no_ci.pop('GITHUB_ACTIONS',None)
    denied=subprocess.run([master,'--config',master_conf],env=no_ci,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=20)
    assert denied.returncode!=0 and b'CI probe site requires' in denied.stdout,denied.stdout[-4000:]
    # A client-supplied or environment-only marker cannot turn a standalone
    # process into the acknowledged handoff profile.
    forged=dict(env,TENSEKAI_CI_MANAGED_PROBE='1')
    rejected=subprocess.run([binary,'--config',direct_copy],env=forged,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=20)
    assert rejected.returncode!=0 and b'invalid CI probe site handoff' in rejected.stdout,rejected.stdout[-4000:]

    # The exact same server binary backs all three tenants. Supervisor
    # receives each TCP connection and transfers it to the right satellite.
    log=out/'managed-tls.log'
    with log.open('wb') as stream:
        p=subprocess.Popen([master,'--config',master_conf],stdout=stream,stderr=subprocess.STDOUT)
        try:
            wait(p,log,'PHRUNNER_HANDOFF_READY')
            with cf.ThreadPoolExecutor(max_workers=2) as pool:
                a,b=pool.map(lambda host:verify(host,managed_port),hosts[:2])
            assert len({direct_boot,a,b})==3,(direct_boot,a,b)
            with connect('classic.test',managed_port) as sock:
                seen=set()
                for mount,uri in [('root','/'),('child','/child/route'),('root','/'),('child','/child/route')]:
                    status,owner,raw=request(sock,'classic.test',uri)
                    assert status==200 and owner is None,(status,owner,raw)
                    data=json.loads(raw)
                    seen.add(data.pop('boot'))
                    assert data=={'site':'classic.test','mount':mount,'https':'on','protocol':'HTTP/1.1'},data
                assert len(seen)==4,seen
                assert request(sock,'classic.test','/tenant.txt')==(200,None,b'classic.test')
                assert request(sock,'a.test')[0]==421
            # No default tenant on unknown/no SNI.
            insecure=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            insecure.check_hostname=False
            insecure.verify_mode=ssl.CERT_NONE
            for name in ('unknown.test',None):
                with socket.create_connection(('127.0.0.1',managed_port),timeout=5) as raw:
                    try:
                        with insecure.wrap_socket(raw,server_hostname=name):
                            raise AssertionError('unexpected TLS route')
                    except (ssl.SSLError,OSError):
                        pass
            # H2 is negotiated on the real transferred connection, not a
            # proxy socket; the authority check remains active after ALPN.
            sys.path.insert(0,str(root/'tests'))
            from h2_settings import advertised_limit
            for host in hosts[:2]:
                assert advertised_limit('127.0.0.1',managed_port,host,str(ca))==3
                def curl(authority):
                    args=['/usr/bin/curl','--silent','--show-error','--noproxy','*','--http2','--max-time','8','--cacert',str(ca),'--resolve',f'{host}:{managed_port}:127.0.0.1','-H','Host: '+authority,'-w','\\n%{http_version} %{http_code}',f'https://{host}:{managed_port}/probe']
                    return subprocess.check_output(args,text=True).rsplit('\n',1)
                raw,status=curl(host)
                assert status=='2 200' and json.loads(raw)['boot']==(a if host=='a.test' else b),(raw,status)
                if generic:
                    assert json.loads(raw)['protocol']=='HTTP/2.0',raw
                _,status=curl('classic.test')
                assert status=='2 421',status
        finally:
            stop(p,log)
    text=log.read_text()
    assert text.count('TENSEKAI_PRODUCT_PROBE_DRAINED owners=1')==2,text[-18000:]
    assert text.count('TENSEI_HTTP_OWNER_DRAINED')==2,text[-18000:]
    assert 'TENSEKAI_CORE_DEFAULT_ACTIVE' not in text,text[-18000:]
    print('PRODUCT_PROBE_HOSTING_TLS_OK separate owner worlds two TLS vhosts, Classic nested mount, Host/SNI/H2 isolation and drains',flush=True)
