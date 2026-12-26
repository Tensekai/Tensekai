#!/usr/bin/env python3
"""Compare management-only directive discovery to the actual embedded SAPI."""
import http.client,json,os,pathlib,signal,subprocess,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
BINARIES=[(ROOT/'target/php84/release/tensekai-runtime','8.4.28'),(ROOT/'target/release/tensekai-runtime','8.5.13')]
assert os.geteuid()!=0
for binary,version in BINARIES:
    def command(*args,**kwargs):
        return subprocess.run([str(binary),*args],capture_output=True,text=True,timeout=15,**kwargs)
    assert command('--php-version').stdout.strip()==version
    with tempfile.TemporaryDirectory() as td:
        p=pathlib.Path(td)
        (p/'php.ini').write_text('memory_limit=777M\n')
        env=dict(os.environ,PHPRC=td,PHP_INI_SCAN_DIR=td)
        names=command('--ini-inventory',cwd=td,env=env)
        assert names.returncode==0,(names.stdout,names.stderr)
        keys=names.stdout.splitlines()
        assert len(keys)==len(set(keys)) and {'memory_limit','precision','date.timezone'}<=set(keys),keys
        defaults=command('--ini-defaults',cwd=td,env=env)
        assert defaults.returncode==0,(defaults.stdout,defaults.stderr)
        vals=dict(line.split('=',1) for line in defaults.stdout.splitlines())
        assert {'memory_limit','precision','date.timezone'}<=vals.keys() and set(vals)<=set(keys),vals
        assert vals['memory_limit']!='777M',vals
        assert defaults.stdout==command('--ini-defaults').stdout
        assert command('--ini-inventory','extra').returncode!=0
        # OPcache is a Zend extension on 8.4, and not necessarily loaded in an
        # empty-INI build. Compare with a real embedded request using an empty
        # config, not an assumption about compiled or dynamically loaded modules.
        app=p/'app';public=app/'public';public.mkdir(parents=True)
        (public/'index.php').write_text('<?php echo json_encode(["version"=>PHP_VERSION,"keys"=>array_keys(ini_get_all()),"memory"=>ini_get("memory_limit"),"precision"=>ini_get("precision"),"opcache"=>extension_loaded("Zend OPcache")]);')
        empty=p/'empty.ini';empty.write_text('')
        cfg=p/'worker.toml';port=18169
        cfg.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads=1\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(empty))}\n')
        with (p/'worker.log').open('wb') as log:
            proc=subprocess.Popen([str(binary),'--config',str(cfg)],cwd=ROOT,stdout=log,stderr=subprocess.STDOUT)
            try:
                for _ in range(200):
                    if proc.poll() is not None:raise AssertionError((p/'worker.log').read_text())
                    c=http.client.HTTPConnection('127.0.0.1',port,timeout=2)
                    try:
                        c.request('GET','/');res=c.getresponse()
                        if res.status==200:
                            live=json.loads(res.read());break
                    except (OSError,http.client.HTTPException):pass
                    finally:c.close()
                    time.sleep(.05)
                else:raise AssertionError('embedded runtime readiness timeout')
                assert live['version']==version
                assert set(keys)<=set(live['keys']),set(keys)-set(live['keys'])
                assert ('opcache.enable' in keys)==('opcache.enable' in live['keys']),live
                assert live['memory']==vals['memory_limit'] and live['precision']==vals['precision'],(live,vals)
                print(f'{version}: {len(keys)} startup directives, {len(live["keys"])} request directives, OPcache registered={"opcache.enable" in keys}',flush=True)
            finally:
                if proc.poll() is None:proc.send_signal(signal.SIGTERM)
                try:proc.wait(timeout=20)
                except subprocess.TimeoutExpired:proc.kill();proc.wait()
                assert proc.returncode==0,(p/'worker.log').read_text()
print('TENSEKAI_PHP_INI_INVENTORY_OK native defaults and directive inventory agree with empty-config embedded runtime',flush=True)
