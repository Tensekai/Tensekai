#!/usr/bin/env python3
"""Real TLS/SNI routing and HTTP/2 over handed-off original TCP sockets."""
import hashlib,http.client,json,os,pathlib,signal,socket,ssl,subprocess,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
MASTER=ROOT/'target/master/release/tensekai-kami'
RUNTIME=ROOT/'target/release/tensekai-runtime'
PORT=18147
with tempfile.TemporaryDirectory(prefix='tensekai-runtime-handoff-tls-') as td:
    base=pathlib.Path(td);text=f'listen="127.0.0.1:{PORT}"\ntls=true\naudit_log=true\n'
    certs={}
    for host in ('a.test','b.test'):
        app=base/host;(app/'public').mkdir(parents=True)
        (app/'public/index.php').write_text('<?php echo json_encode(["site"=>'+json.dumps(host)+',"https"=>$_SERVER["HTTPS"]??"off","remote"=>$_SERVER["REMOTE_ADDR"],"protocol"=>$_SERVER["SERVER_PROTOCOL"]]);')
        cert=base/f'{host}.crt';key=base/f'{host}.key'
        subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1','-subj',f'/CN={host}','-addext',f'subjectAltName=DNS:{host}','-keyout',str(key),'-out',str(cert)],check=True,capture_output=True)
        key.chmod(0o600);certs[host]=cert
        cfg=base/f'{host}.toml'
        cfg.write_text(f'[server]\nlisten="127.0.0.1:{PORT}"\nphp_threads=2\nmax_inflight=16\nhosts=["{host}"]\n[server.tls]\ncertificate={json.dumps(str(cert))}\nprivate_key={json.dumps(str(key))}\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ROOT/"php.ini"))}\n')
        if host=='b.test':
            cfg.write_text(cfg.read_text().replace('[server.tls]\n','http2_max_streams=3\n[server.tls]\nreject_expired=true\n')+'\n[access.connections]\nmax_total=8\nmax_per_ip=4\n')
        text+=f'[[sites]]\nhosts=["{host}"]\nruntime={json.dumps(str(RUNTIME))}\nconfig={json.dumps(str(cfg))}\n'
    master_cfg=base/'master.toml';master_cfg.write_text(text)
    ca=base/'ca.pem';ca.write_text(''.join(p.read_text() for p in certs.values()))
    context=ssl.create_default_context(cafile=str(ca));context.set_alpn_protocols(['http/1.1'])
    logpath=base/'master.log'
    def connect(host):
        raw=socket.create_connection(('127.0.0.1',PORT),timeout=5)
        try:return context.wrap_socket(raw,server_hostname=host)
        except BaseException:raw.close();raise
    def req(sock,host):
        sock.sendall(f'GET / HTTP/1.1\r\nHost: {host}\r\nConnection: keep-alive\r\n\r\n'.encode())
        r=http.client.HTTPResponse(sock);r.begin();return r.status,r.read()
    with logpath.open('wb') as log:
        p=subprocess.Popen([str(MASTER),'--config',str(master_cfg)],cwd=ROOT,stdout=log,stderr=subprocess.STDOUT)
        try:
            for _ in range(400):
                if p.poll() is not None:raise RuntimeError(logpath.read_text())
                if 'TENSEKAI_HANDOFF_READY' in logpath.read_text():break
                time.sleep(.05)
            else:raise RuntimeError('master readiness timeout')
            for host in certs:
                with connect(host) as sock:
                    assert sock.selected_alpn_protocol()=='http/1.1'
                    assert sock.getpeercert(binary_form=True)==ssl.PEM_cert_to_DER_cert(certs[host].read_text())
                    for _ in range(10):
                        status,body=req(sock,host);assert status==200,(status,body)
                        d=json.loads(body);assert d=={'site':host,'https':'on','remote':'127.0.0.1','protocol':'HTTP/1.1'},d
                    status,body=req(sock,'b.test' if host=='a.test' else 'a.test')
                    assert status==421,(status,body)
            # Unknown SNI and no SNI must not be routed to a default tenant.
            unverified=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT);unverified.check_hostname=False;unverified.verify_mode=ssl.CERT_NONE
            for name in ('unknown.test',None):
                with socket.create_connection(('127.0.0.1',PORT),timeout=5) as raw:
                    try:
                        with unverified.wrap_socket(raw,server_hostname=name):raise AssertionError('unexpected TLS route')
                    except (ssl.SSLError,OSError):pass
            # Configured H2 cap is actually advertised on the wire by the managed worker.
            from h2_settings import advertised_limit
            assert advertised_limit('127.0.0.1',PORT,'b.test',str(ca))==3
            # Real HTTP/2 negotiated via ALPN; verify authority isolation.
            def curl(host,authority=None):
                args=['curl','--silent','--show-error','--noproxy','*','--http2','--max-time','5','--cacert',str(ca),'--resolve',f'{host}:{PORT}:127.0.0.1','-w','\\n%{http_version} %{http_code}',f'https://{host}:{PORT}/']
                if authority:args+=['-H',f'Host: {authority}']
                r=subprocess.run(args,check=True,capture_output=True,text=True)
                body,meta=r.stdout.rsplit('\n',1);return body,meta
            for host in certs:
                body,meta=curl(host);assert meta=='2 200',(meta,body)
                d=json.loads(body);assert d['site']==host and d['https']=='on' and d['protocol']=='HTTP/2.0',d
                body,meta=curl(host,'b.test' if host=='a.test' else 'a.test');assert meta=='2 421',(meta,body)
        finally:
            if p.poll() is None:p.send_signal(signal.SIGTERM)
            try:p.wait(timeout=20)
            except subprocess.TimeoutExpired:p.kill();p.wait()
        assert p.returncode==0,logpath.read_text()
        audit=[json.loads(line.split('TENSEKAI_AUDIT ',1)[1]) for line in logpath.read_text().splitlines() if line.startswith('TENSEKAI_AUDIT ')]
        assert {'master_starting','worker_started','master_ready','master_stopped'}<=set(e['event'] for e in audit),audit
        assert {e['site'] for e in audit if e['event']=='worker_started'}=={'a.test','b.test'}
    print('TENSEKAI_HANDOFF_TLS_OK distinct verified certificates SNI routing H1 keepalive H2 ALPN cross-host veto unknown/no SNI rejected',flush=True)
