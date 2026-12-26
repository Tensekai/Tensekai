#!/usr/bin/env python3
import concurrent.futures, json, os, pathlib, subprocess, sys, tempfile, time, urllib.request, urllib.error, shutil
ROOT=pathlib.Path(__file__).resolve().parents[1]
BIN=ROOT/'target/release/tensekai-runtime'
with tempfile.TemporaryDirectory() as d:
    app=pathlib.Path(d)/'app'
    shutil.copytree(ROOT/'applications/demo',app)
    p=subprocess.Popen([str(BIN),str(app),'18080','4'],cwd=ROOT)
    base='http://127.0.0.1:18080'
    def req(path, data=None, headers=None):
        with urllib.request.urlopen(urllib.request.Request(base+path,data=data,headers=headers or {}),timeout=10) as r:
            return r.status,r.headers,json.loads(r.read())
    try:
        for _ in range(80):
            if p.poll() is not None: raise RuntimeError(f'Tensekai exited {p.returncode}')
            try:
                assert req('/ping')[2]=={'ok':True}; break
            except OSError: time.sleep(.25)
        else: raise RuntimeError('not ready')
        assert req('/version')[2]['zts'] is True
        assert req('/version')[2]['sapi']=='tensekai-runtime'
        assert req('/version')[2]['opcache'] is True
        code,h,b=req('/headers')
        assert code==201 and h['X-Demo']=='Tensekai' and len(h.get_all('Set-Cookie'))==2
        echo=req('/echo?x=42',b'{"hello":1}',{'Content-Type':'application/json','Cookie':'test=abc','Authorization':'Bearer test'})[2]
        assert echo=={'method':'POST','query':{'x':'42'},'body':'{"hello":1}','post':[],'cookie':'abc','authorization':'Bearer test'},echo
        form=req('/echo',b'a=b',{'Content-Type':'application/x-www-form-urlencoded'})[2]
        assert form['post']=={'a':'b'},form
        large=b'x'*262144
        assert req('/echo',large,{'Content-Type':'application/octet-stream'})[2]['body']==large.decode(), 'large HTTP body changed'
        def isolate(i):
            token=f'token-{i}'
            b=req('/isolation?token='+token,headers={'Cookie':'test='+token})[2]
            assert b=={'counter':1,'token':token,'cookie':token},b
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as ex:
            list(ex.map(isolate,range(200)))
        # Regression: 100 simultaneous client calls, beyond the old 16-slot queue.
        with concurrent.futures.ThreadPoolExecutor(max_workers=100) as ex:
            assert all(b == {'ok':True} for b in ex.map(lambda _:req('/slow')[2],range(200)))
        for path in ['/.env','/vendor/autoload.php','/%2e%2e/private.txt','/../private.txt','/evil.php']:
            try: req(path); raise AssertionError('expected 404: '+path)
            except urllib.error.HTTPError as e: assert e.code==404,(path,e.code)
        f=app/'public/index.php'
        replacement=f.with_suffix('.new')
        replacement.write_text('<?php header("Content-Type: application/json"); echo json_encode(["version"=>2]);')
        os.replace(replacement,f)
        assert req('/ping')[2]=={'version':2}
        assert p.poll() is None
        print('PASS: ZTS, OPcache, HTTP metadata, POST, cookies, concurrent isolation, deny rules, atomic hot edit')
    finally:
        p.send_signal(2)
        try:p.wait(timeout=10)
        except subprocess.TimeoutExpired:p.kill();p.wait()
    assert p.returncode==0, f'HTTP runtime failed graceful SIGINT shutdown: {p.returncode}'
    print('PASS: HTTP runtime graceful SIGINT shutdown')
