#!/usr/bin/env python3
"""Inventory is derived from exact loaded native modules, not guessed prefixes."""
import os,pathlib,subprocess
ROOT=pathlib.Path(__file__).resolve().parents[1]
assert os.geteuid()!=0
for binary,version in [(ROOT/'target/php84/release/tensekai-runtime','8.4.28'),(ROOT/'target/release/tensekai-runtime','8.5.13')]:
    module=ROOT/'target/test-extensions'/version/'modules/tensekai_test_ext.so'
    def run(*args):
        return subprocess.run([str(binary),*map(str,args)],capture_output=True,text=True,timeout=15)
    plain=run('--ini-extension-inventory',version)
    assert plain.returncode==0 and 'tensekai_test_ext.label' not in plain.stdout.splitlines(),(plain.stdout,plain.stderr)
    selected=run('--ini-extension-inventory',version,'tensekai_test_ext','1.0.0',module)
    assert selected.returncode==0,(selected.stdout,selected.stderr)
    assert 'tensekai_test_ext.label' in selected.stdout.splitlines()
    assert set(plain.stdout.splitlines())<=set(selected.stdout.splitlines())
    assert run('--ini-extension-inventory',version,'tensekai_test_ext','9.9.9',module).returncode!=0
    assert run('--ini-extension-inventory','0.0.0','tensekai_test_ext','1.0.0',module).returncode!=0
    assert run('--ini-extension-inventory',version,'tensekai_test_ext','1.0.0',module,'tensekai_test_ext','1.0.0',module).returncode!=0
    print(f'{version}: exact managed module INI inventory verified',flush=True)
