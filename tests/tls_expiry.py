#!/usr/bin/env python3
"""Real unverified TLS clients: default compatibility and opt-in expiry guard."""
import http.client,json,pathlib,signal,socket,ssl,subprocess,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
MASTER=ROOT/'target/master/release/tensekai-kami'
RUNTIME=ROOT/'target/release/tensekai-runtime'
PORT=18161
DIRECT=18162
with tempfile.TemporaryDirectory(prefix='tensekai-tls-expiry-') as td:
    base=pathlib.Path(td)
    def pair(host,expired):
        cert=base/(host+'.pem');key=base/(host+'.key')
        subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','2','-subj','/CN='+host,'-keyout',str(key),'-out',str(cert)],check=True,capture_output=True)
        key.chmod(0o600)
        if expired:
            ca=base/(host+'.ca');cert.rename(ca)
            csr=base/(host+'.csr')
            subprocess.run(['openssl','req','-new','-key',str(key),'-subj','/CN='+host,'-out',str(csr)],check=True,capture_output=True)
            db=base/(host+'.index');db.write_text('')
            serial=base/(host+'.serial');serial.write_text('01\n')
            conf=base/(host+'.cnf')
            conf.write_text('[ca]\ndefault_ca=local\n[local]\ndatabase='+str(db)+'\nserial='+str(serial)+'\nnew_certs_dir='+str(base)+'\nprivate_key='+str(key)+'\ncertificate='+str(ca)+'\ndefault_md=sha256\npolicy=policy_any\nx509_extensions=server_leaf\n[policy_any]\ncommonName=supplied\n[server_leaf]\nbasicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\nsubjectAltName=DNS:'+host+'\n')
            subprocess.run(['openssl','ca','-batch','-selfsign','-config',str(conf),'-keyfile',str(key),'-in',str(csr),'-startdate','20200101000000Z','-enddate','20200401000000Z','-notext','-out',str(cert)],check=True,capture_output=True)
            detail=subprocess.check_output(['openssl','x509','-in',str(cert),'-noout','-text'],text=True)
            assert 'Version: 3 (0x2)' in detail and 'DNS:'+host in detail,detail
            assert subprocess.run(['openssl','x509','-in',str(cert),'-noout','-checkend','0'],capture_output=True).returncode==1
        return cert,key
    cfgs={}
    master=f'listen="127.0.0.1:{PORT}"\ntls=true\n'
    for host,expired,strict in [('legacy.test',True,None),('strict.test',True,True),('valid.test',False,True)]:
        cert,key=pair(host,expired)
        app=base/host;(app/'public').mkdir(parents=True)
        (app/'public/index.php').write_text('<?php echo "ok";')
        cfg=base/(host+'.toml')
        cfg.write_text(f'[server]\nlisten="127.0.0.1:{PORT}"\nphp_threads=2\nmax_inflight=16\nhosts=["{host}"]\n[server.tls]\ncertificate={json.dumps(str(cert))}\nprivate_key={json.dumps(str(key))}\n'+('reject_expired=true\n' if strict else '')+f'[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ROOT/"php.ini"))}\n')
        cfgs[host]=cfg
        master+=f'[[sites]]\nhosts=["{host}"]\nruntime={json.dumps(str(RUNTIME))}\nconfig={json.dumps(str(cfg))}\n'
    master_cfg=base/'master.toml';master_cfg.write_text(master)
    context=ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT);context.check_hostname=False;context.verify_mode=ssl.CERT_NONE
    def request(host,port):
        with socket.create_connection(('127.0.0.1',port),timeout=5) as raw:
            with context.wrap_socket(raw,server_hostname=host) as conn:
                conn.sendall(f'GET / HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n\r\n'.encode())
                response=http.client.HTTPResponse(conn);response.begin()
                return response.status,response.read()
    def rejected(host,port):
        # Assert handshake failure specifically, not an HTTP status/error.
        with socket.create_connection(('127.0.0.1',port),timeout=5) as raw:
            try:
                with context.wrap_socket(raw,server_hostname=host):
                    raise AssertionError('strict expired certificate accepted')
            except (ssl.SSLError,ConnectionResetError,EOFError):pass
    def exercise(argv,label,ready,fn):
        logfile=base/(label+'.log')
        with logfile.open('wb') as log:
            p=subprocess.Popen(argv,cwd=ROOT,stdout=log,stderr=subprocess.STDOUT)
            try:
                for _ in range(400):
                    if p.poll() is not None:raise RuntimeError(logfile.read_text())
                    if ready(logfile.read_text()):break
                    time.sleep(.05)
                else:raise RuntimeError('readiness timeout '+logfile.read_text())
                for _ in range(100):
                    try:fn();break
                    except ConnectionRefusedError:time.sleep(.05)
                else:raise RuntimeError('listener bind timeout '+logfile.read_text())
            except Exception:
                print(f'--- {label} server log ---\n'+logfile.read_text(),flush=True)
                raise
            finally:
                if p.poll() is None:p.send_signal(signal.SIGTERM)
                try:p.wait(timeout=20)
                except subprocess.TimeoutExpired:p.kill();p.wait()
            assert p.returncode==0,logfile.read_text()
    def managed():
        assert request('legacy.test',PORT)==(200,b'ok')
        rejected('strict.test',PORT)
        assert request('valid.test',PORT)==(200,b'ok')
        assert request('legacy.test',PORT)==(200,b'ok')
    exercise([str(MASTER),'--config',str(master_cfg)],'master',lambda s:'TENSEKAI_MASTER_WORKERS_READY count=3' in s and 'TENSEKAI_HANDOFF_READY 127.0.0.1:'+str(PORT) in s,managed)
    for host in ['legacy.test','strict.test','valid.test']:
        cfg=cfgs[host]
        cfg.write_text(cfg.read_text().replace(f':{PORT}"',f':{DIRECT}"'))
        def direct():
            if host=='strict.test':rejected(host,DIRECT)
            else:assert request(host,DIRECT)==(200,b'ok')
        exercise([str(RUNTIME),'--config',str(cfg)],host,lambda s:'listening on https://' in s,direct)
print('TENSEKAI_TLS_EXPIRY_OK default compatibility, strict rejection, other sites, direct TLS')
