#!/usr/bin/env python3
"""Real TLS verification, HTTPS SAPI metadata, fail-closed key validation."""
import pathlib,tempfile,subprocess,ssl,urllib.request,json,time,signal
ROOT=pathlib.Path(__file__).resolve().parents[1]
BIN=ROOT/'target/release/tensekai-runtime'
with tempfile.TemporaryDirectory() as td:
    base=pathlib.Path(td);app=base/'app';(app/'public').mkdir(parents=True)
    (app/'public/index.php').write_text('<?php header("Content-Type: application/json"); echo json_encode([$_SERVER["HTTPS"]??"",$_SERVER["REQUEST_SCHEME"]??""]);')
    subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','1','-subj','/CN=localhost','-addext','subjectAltName=IP:127.0.0.1,DNS:localhost','-keyout',str(base/'key.pem'),'-out',str(base/'cert.pem')],check=True,capture_output=True)
    cfg=base/'tls.toml'
    cfg.write_text(f'[server]\nlisten="127.0.0.1:18443"\nphp_threads=2\n[server.tls]\ncertificate="cert.pem"\nprivate_key="key.pem"\n[application]\nroot="app"\n[php]\nini={json.dumps(str(ROOT/"php.ini"))}\n')
    ctx=ssl.create_default_context(cafile=str(base/'cert.pem'))
    with (base/'server.log').open('wb') as log:
        p=subprocess.Popen([str(BIN),'--config',str(cfg)],stdout=log,stderr=subprocess.STDOUT)
        try:
            for _ in range(100):
                if p.poll() is not None:raise RuntimeError((base/'server.log').read_text())
                try:
                    with urllib.request.urlopen('https://127.0.0.1:18443/',context=ctx,timeout=2) as r:
                        assert json.load(r)==['on','https']
                    break
                except OSError:time.sleep(.1)
            else:raise RuntimeError('TLS listener not ready')
            try:
                urllib.request.urlopen('https://127.0.0.1:18443/',timeout=2)
                raise AssertionError('untrusted self-signed certificate accepted')
            except urllib.error.URLError:pass
        finally:
            if p.poll() is None:p.send_signal(signal.SIGTERM)
            try:p.wait(timeout=40)
            except subprocess.TimeoutExpired:p.kill();p.wait()
        assert p.returncode==0,p.returncode
    (app/'private.pem').write_bytes((base/'key.pem').read_bytes())
    bad=base/'bad.toml';bad.write_text(cfg.read_text().replace('private_key="key.pem"','private_key="app/private.pem"'))
    assert subprocess.run([str(BIN),'--config',str(bad)],timeout=5,capture_output=True).returncode!=0
    print('TENSEKAI_TLS_OK certificate verification HTTPS metadata graceful shutdown key outside app')
