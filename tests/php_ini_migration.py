#!/usr/bin/env python3
"""Real embedded PHP 8.4/8.5 inventories and candidate startup."""
import http.client,json,pathlib,subprocess,tempfile,time,signal,tomllib,os
ROOT=pathlib.Path(__file__).resolve().parents[1]
MASTER=ROOT/'target/master/release/tensekai-kami'
PHP84=ROOT/'target/php84/release/tensekai-runtime'
PHP85=ROOT/'target/release/tensekai-runtime'
PORT=18167
with tempfile.TemporaryDirectory(prefix='tensekai-ini-migration-') as td:
    base=pathlib.Path(td)
    app=base/'app'; public=app/'public';public.mkdir(parents=True)
    (public/'index.php').write_text('<?php echo json_encode(["php"=>PHP_VERSION,"keys"=>array_keys(ini_get_all()),"memory"=>ini_get("memory_limit"),"precision"=>ini_get("precision")]);')
    cfg=base/'worker.toml'
    def probe(binary,ini):
        cfg.write_text(f'[server]\nlisten="127.0.0.1:{PORT}"\nphp_threads=1\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\n')
        with (base/'worker.log').open('wb') as log:
            p=subprocess.Popen([str(binary),'--config',str(cfg)],cwd=ROOT,stdout=log,stderr=subprocess.STDOUT)
            try:
                for _ in range(200):
                    if p.poll() is not None:raise AssertionError((base/'worker.log').read_text())
                    c=http.client.HTTPConnection('127.0.0.1',PORT,timeout=2)
                    try:
                        c.request('GET','/');r=c.getresponse()
                        if r.status==200:return json.loads(r.read())
                    except (OSError,http.client.HTTPException):pass
                    finally:c.close()
                    time.sleep(.05)
                raise AssertionError('PHP startup timeout')
            finally:
                if p.poll() is None:p.send_signal(signal.SIGTERM)
                try:p.wait(timeout=20)
                except subprocess.TimeoutExpired:p.kill();p.wait()
                assert p.returncode==0,(base/'worker.log').read_text()
    old=base/'old.ini';site=base/'site.ini';target=base/'target.ini';inventory=base/'inventory.txt'
    old.write_text('[PHP]\nmemory_limit=128M\nprecision=14\n')
    site.write_text('[PHP]\nmemory_limit=128M\nprecision=12\n')
    target.write_text('[PHP]\nmemory_limit=256M\nprecision=15\n')
    old_probe=probe(PHP84,site);new_probe=probe(PHP85,target)
    assert old_probe['php']=='8.4.28' and new_probe['php']=='8.5.13'
    assert old_probe['memory']=='128M' and new_probe['memory']=='256M'
    inventory.write_text('\n'.join(sorted(new_probe['keys']))+'\n')
    snapshot={p:p.read_bytes() for p in (old,site,target,inventory)}
    def plan(mode,source,out):
        return subprocess.run([str(MASTER),'php-config-plan',mode,str(old),str(source),str(target),str(inventory),str(out)],capture_output=True,text=True,timeout=10)
    out=base/'candidate.ini'
    r=plan('full',site,out)
    assert r.returncode==0,(r.stdout,r.stderr)
    report=tomllib.loads(r.stdout)
    assert not report['blocked'] and report['candidate_written']
    assert {'directive':'memory_limit','status':'new-default'} in report['entries']
    assert {'directive':'precision','status':'preserved'} in report['entries']
    assert out.stat().st_mode&0o777==0o600
    effective=probe(PHP85,out)
    assert effective['memory']=='256M' and effective['precision']=='12',effective
    assert plan('full',site,out).returncode!=0
    assert probe(PHP85,out)['memory']=='256M'
    explicit=base/'explicit.ini';explicit.write_text('memory_limit=128M\n')
    explicit_out=base/'explicit-candidate.ini'
    assert plan('overrides',explicit,explicit_out).returncode==0
    assert probe(PHP85,explicit_out)['memory']=='128M'
    # Same-version/patch planning preserves the explicitly chosen value.
    for text,status in [('extension_dir=/private/secret','review-required'),('memory_limit=garbage','invalid-override'),('unknown_directive=1','review-required')]:
        explicit.write_text(text+'\n');bad=base/'rejected.ini'
        r=plan('overrides',explicit,bad)
        assert r.returncode!=0 and not bad.exists(),(r.stdout,r.stderr)
        assert status in r.stdout and '/private/secret' not in r.stdout
    explicit.write_text('precision=1\nprecision=2\n')
    assert plan('overrides',explicit,base/'duplicate.ini').returncode!=0
    assert all(p.read_bytes()==data for p,data in snapshot.items())
print('TENSEKAI_PHP_INI_MIGRATION_OK exact embedded target inventory changed baseline explicit overrides rejection immutable source candidate startup',flush=True)
