#!/usr/bin/env python3
"""TCP leases survive keepalive and TLS handshake; release on close/failure."""
import http.client,json,pathlib,signal,socket,ssl,subprocess,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
RUNTIME=ROOT/'target/release/tensekai-runtime'
PORT=18196
with tempfile.TemporaryDirectory(prefix='tensekai-tcp-limit-') as td:
    base=pathlib.Path(td);app=base/'app';pub=app/'public';pub.mkdir(parents=True)
    (pub/'index.html').write_text('public')
    cfg=base/'worker.toml';cert=base/'cert.pem';key=base/'key.pem'
    subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1','-subj','/CN=localhost','-keyout',str(key),'-out',str(cert)],check=True,capture_output=True)
    context=ssl._create_unverified_context()
    def connect(ip='127.0.0.1'):
        s=socket.create_connection(('127.0.0.1',PORT),timeout=3,source_address=(ip,0));s.settimeout(3);return s
    def run(tls):
        cfg.write_text(f'[server]\nlisten="127.0.0.1:{PORT}"\n'+(f'[server.tls]\ncertificate={json.dumps(str(cert))}\nprivate_key={json.dumps(str(key))}\n' if tls else '')+f'[application]\nroot={json.dumps(str(app))}\n[access.connections]\nmax_total=2\nmax_per_ip=1\n')
        log=base/('tls.log' if tls else 'plain.log')
        held=[]
        def open_http(ip):
            c=(http.client.HTTPSConnection('127.0.0.1',PORT,timeout=3,source_address=(ip,0),context=context) if tls else http.client.HTTPConnection('127.0.0.1',PORT,timeout=3,source_address=(ip,0)))
            c.request('GET','/');r=c.getresponse();assert r.status==200 and r.read()==b'public'
            assert c.sock is not None
            held.append(c);return c
        def refused(ip):
            s=connect(ip)
            try:
                if tls:s=context.wrap_socket(s,server_hostname='localhost')
                s.sendall(b'GET / HTTP/1.1\r\nHost: localhost\r\n\r\n')
                assert s.recv(1)==b'', 'connection not rejected'
            except (ConnectionResetError,BrokenPipeError,ssl.SSLError):pass
            finally:s.close()
        with log.open('wb') as out:
            proc=subprocess.Popen([str(RUNTIME),'--config',str(cfg)],cwd=ROOT,stdout=out,stderr=subprocess.STDOUT)
            try:
                for _ in range(200):
                    if proc.poll() is not None:raise RuntimeError(log.read_text())
                    if 'listening on' in log.read_text():break
                    time.sleep(.05)
                else:raise RuntimeError('readiness timeout')
                a=open_http('127.0.0.1')
                refused('127.0.0.1')
                b=open_http('127.0.0.2')
                refused('127.0.0.3')
                a.close();time.sleep(.15)
                c=open_http('127.0.0.3')
                c.request('GET','/');assert c.getresponse().read()==b'public'
                b.close();c.close();time.sleep(.15)
                if tls:
                    raw=connect('127.0.0.4');time.sleep(.1)
                    refused('127.0.0.4')
                    raw.close();time.sleep(.2)
                    open_http('127.0.0.4').close()
            except Exception:print(log.read_text(),flush=True);raise
            finally:
                for c in held:c.close()
                if proc.poll() is None:proc.send_signal(signal.SIGTERM)
                try:proc.wait(timeout=15)
                except subprocess.TimeoutExpired:proc.kill();proc.wait()
            assert proc.returncode==0,log.read_text()
    run(False);run(True)
print('TENSEKAI_CONNECTION_LIMIT_OK',flush=True)
