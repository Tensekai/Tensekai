#!/usr/bin/env python3
"""Regression: configurable roots, independent listeners, safe config rejection."""
import json,pathlib,shutil,subprocess,tempfile,time,urllib.request,urllib.error,signal
ROOT=pathlib.Path(__file__).resolve().parents[1]
BIN=ROOT/'target/release/tensekai-runtime'
with tempfile.TemporaryDirectory() as d:
    base=pathlib.Path(d)
    shutil.copy(ROOT/'php.ini',base/'php.ini')
    def create(name,port):
        root=base/'sites'/name
        (root/'www').mkdir(parents=True)
        (root/'private.css').write_text('secret-'+name)
        (root/'www'/'index.php').write_text('<?php header("Content-Type: application/json"); echo json_encode(["site"=>"'+name+'"]);')
        cfg=base/(name+'.toml')
        cfg.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=2\nmax_inflight=16\n[application]\nroot="sites/{name}"\npublic="www"\n[php]\nini="php.ini"\n')
        return cfg
    c1=create('alpha',18085);c2=create('beta',18086)
    children=[]
    try:
        for c in (c1,c2):
            children.append(subprocess.Popen([str(BIN),'--config',str(c)],cwd='/tmp'))
        for port,name in [(18085,'alpha'),(18086,'beta')]:
            for _ in range(80):
                assert all(p.poll() is None for p in children)
                try:
                    with urllib.request.urlopen(f'http://127.0.0.1:{port}/',timeout=2) as r: assert json.load(r)=={'site':name}
                    break
                except OSError:time.sleep(.2)
            else:raise RuntimeError('configured listener did not start')
            try:
                urllib.request.urlopen(f'http://127.0.0.1:{port}/private.css',timeout=2)
                raise AssertionError('private path exposed')
            except urllib.error.HTTPError as e: assert e.code==404
        for i,text in enumerate([
            c1.read_text().replace('127.0.0.1','0.0.0.0'),
            c1.read_text().replace('public="www"','public="."'),
            c1.read_text().replace('php_threads=2','php_threads=0'),
            c1.read_text().replace('max_inflight=16','max_inflight=1'),
            c1.read_text()+'\nunknown=true\n',
        ]):
            invalid=base/f'invalid-{i}.toml';invalid.write_text(text)
            assert subprocess.run([str(BIN),'--config',str(invalid)],cwd='/tmp',timeout=5,capture_output=True).returncode!=0
        print('PASS: independent roots, relative config paths, two ports, private paths, unsafe/invalid config rejected')
    finally:
        for p,sig in zip(children,(signal.SIGINT,signal.SIGTERM)):
            if p.poll() is None:p.send_signal(sig)
        for p in children:
            try:p.wait(timeout=10)
            except subprocess.TimeoutExpired:p.kill();p.wait()
    assert all(p.returncode==0 for p in children), [p.returncode for p in children]
    print('PASS: independent instance graceful SIGINT/SIGTERM shutdown')
