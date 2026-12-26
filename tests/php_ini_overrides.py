#!/usr/bin/env python3
"""Offline capture, repeated migration, policy and atomic no-clobber checks."""
import pathlib,subprocess,tempfile,tomllib
ROOT=pathlib.Path(__file__).resolve().parents[1]
MASTER=ROOT/'target/master/release/tensekai-kami'
with tempfile.TemporaryDirectory(prefix='tensekai-overrides-') as td:
    base=pathlib.Path(td)
    def ini(name,body):
        p=base/name;p.write_text(body);return p
    def run(*args):
        return subprocess.run([str(MASTER),*map(str,args)],capture_output=True,text=True,timeout=10)
    old=ini('old.ini','memory_limit=128M\nprecision=14\n')
    edited=ini('edited.ini','memory_limit=128M\nprecision=12\n')
    target=ini('target.ini','memory_limit=256M\nprecision=15\n')
    later=ini('later.ini','memory_limit=512M\nprecision=16\n')
    keys=ini('inventory','memory_limit\nprecision\ndisplay_errors\ndisable_functions\n')
    overrides=base/'overrides.ini'
    r=run('php-config-capture',old,edited,overrides)
    assert r.returncode==0,(r.stdout,r.stderr)
    assert tomllib.loads(r.stdout)['captured_directives']==1
    assert 'precision=12' in overrides.read_text() and 'memory_limit' not in overrides.read_text()
    assert overrides.stat().st_mode&0o777==0o600
    snapshot={p:p.read_bytes() for p in (old,edited,target,later,keys,overrides)}
    for baseline,destination,memory in [(old,target,'256M'),(target,later,'512M')]:
        out=base/f'{memory}.ini'
        r=run('php-config-plan','overrides',baseline,overrides,destination,keys,out)
        assert r.returncode==0,(r.stdout,r.stderr)
        assert f'memory_limit={memory}' in out.read_text() and 'precision=12' in out.read_text()
    policy=ini('policy.ini','display_errors=Off\ndisable_functions=exec,system\n')
    out=base/'policy-effective.ini'
    r=run('php-config-plan','overrides',old,overrides,target,keys,out,'--locked-policy',policy)
    assert r.returncode==0,(r.stdout,r.stderr)
    assert 'display_errors=Off' in out.read_text() and 'disable_functions=exec,system' in out.read_text()
    assert 'exec,system' not in r.stdout
    conflict=ini('conflict.ini','precision=17\n')
    blocked=base/'blocked.ini'
    r=run('php-config-plan','overrides',old,overrides,target,keys,blocked,'--locked-policy',conflict)
    assert r.returncode!=0 and not blocked.exists() and 'locked-policy-conflict' in r.stdout
    invalid=ini('invalid.ini','extension_dir=/private/modules\n')
    r=run('php-config-plan','overrides',old,overrides,target,keys,blocked,'--locked-policy',invalid)
    assert r.returncode!=0 and not blocked.exists() and 'invalid-locked-policy' in r.stdout
    assert '/private/modules' not in r.stdout
    deleted=ini('deleted.ini','precision=12\n')
    assert run('php-config-capture',old,deleted,blocked).returncode!=0 and not blocked.exists()
    unreviewed=ini('unreviewed.ini','memory_limit=128M\nprecision=12\nold_module.option=secret\n')
    archive=base/'archive.ini'
    assert run('php-config-capture',old,unreviewed,archive).returncode==0
    assert 'old_module.option=secret' in archive.read_text()
    r=run('php-config-plan','overrides',old,archive,target,keys,blocked)
    assert r.returncode!=0 and 'review-required' in r.stdout and 'secret' not in r.stdout and not blocked.exists()
    assert run('php-config-capture',old,edited,overrides).returncode!=0
    dangling=base/'dangling.ini';dangling.symlink_to(base/'never-created')
    assert run('php-config-capture',old,edited,dangling).returncode!=0
    assert dangling.is_symlink() and not (base/'never-created').exists()
    assert all(p.read_bytes()==v for p,v in snapshot.items())
    assert not list(base.glob('.tensekai-ini-*.tmp'))
print('TENSEKAI_PHP_OVERRIDE_CAPTURE_OK repeated upgrades, locked policy, archive preservation, private atomic no-clobber output',flush=True)
