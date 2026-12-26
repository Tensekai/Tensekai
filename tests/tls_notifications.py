#!/usr/bin/env python3
"""Offline root-only notification queue, dedup, failure and independent delivery."""
import os,pathlib,subprocess,tempfile,json
ROOT=pathlib.Path(__file__).resolve().parents[1]
MASTER=ROOT/'target/master/release/tensekai-kami'
assert os.geteuid()==0
with tempfile.TemporaryDirectory(prefix='tensekai-notify-',dir='/var/lib') as td:
    base=pathlib.Path(td);base.chmod(0o755)
    spool=base/'outbox';spool.mkdir(mode=0o700)
    d=base/'site';d.mkdir(mode=0o755)
    web=d/'acme';(web/'.well-known/acme-challenge').mkdir(parents=True)
    rev=d/'site.toml';rev.write_text('[server]\nlisten="0.0.0.0:443"\nhosts=["a.test"]\n');rev.chmod(0o640)
    marker=d/'deploy.marker';last=d/'.deploy.marker.last-good'
    marker.write_text('missing.toml\n');last.write_text('site.toml\n')
    for p in (marker,last):p.chmod(0o600)
    hook=base/'hook';hook.write_text('#!/bin/sh\nexit 1\n');hook.chmod(0o700)
    cfg=base/'master.toml'
    q=lambda p:json.dumps(str(p))
    text='listen="0.0.0.0:443"\nhttp_listen="0.0.0.0:80"\ntls=true\npublic_tls=true\nisolate_users=true\n'
    text+='[[sites]]\nhosts=["a.test"]\ntransport="https"\nruntime_id="php85"\nconfig='+q(rev)+'\nacme_webroot='+q(web)+'\nacme_email="admin@example.com"\n[sites.deploy]\nmarker='+q(marker)+'\ngeneration_memory_mib=512\ngeneration_pids_max=64\n'
    def write(notifications=True):
        cfg.write_text(('tls_notifications={directory='+q(spool)+',hook='+q(hook)+'}\n' if notifications else '')+text);cfg.chmod(0o600)
    def run(command,*args):
        return subprocess.run([str(MASTER),command,str(cfg),*args],capture_output=True,text=True,timeout=30)
    write(False)
    assert run('tls-renew-all').returncode!=0
    assert not list(spool.iterdir())
    write()
    assert run('tls-renew-all','--plan').returncode!=0
    assert run('tls-renew-all','--status').returncode!=0
    assert not list(spool.iterdir())
    for _ in range(2):
        res=run('tls-renew-all')
        assert res.returncode!=0 and 'TENSEKAI_ACME_RENEW_SITE_FAILED host=a.test' in res.stderr,(res.stdout,res.stderr)
    events=list(spool.glob('*.json'))
    # Time buckets allow one extra event only if the hour boundary passed
    # between calls. Validate all observed records and receipt semantics.
    assert 1<=len(events)<=2,events
    for p in events:
        e=json.loads(p.read_text())
        assert e['kind']=='renewal-failed' and e['host']=='a.test' and e['id']==p.stem and p.stat().st_mode&0o777==0o600
        assert 'admin@example.com' not in p.read_text()
    status=run('tls-notify','--status')
    assert status.returncode==0 and f'pending={len(events)}' in status.stdout,(status.stdout,status.stderr)
    fail=run('tls-notify')
    assert fail.returncode!=0 and 'TENSEKAI_TLS_NOTIFY_DELIVERY_FAILED' in fail.stderr,(fail.stdout,fail.stderr)
    assert not list(spool.glob('*.sent'))
    hook.chmod(0o777)
    denied=run('tls-notify')
    assert denied.returncode!=0 and 'protected root-owned executable' in denied.stderr,(denied.stdout,denied.stderr)
    hook.chmod(0o700)
    received=base/'received'
    hook.write_text('#!/bin/sh\n/bin/cat "$1" >> '+str(received)+'\nprintf "\\n" >> '+str(received)+'\n')
    delivered=run('tls-notify')
    assert delivered.returncode==0 and f'delivered={len(events)} failed=0' in delivered.stdout,(delivered.stdout,delivered.stderr)
    first=received.read_bytes()
    assert len(list(spool.glob('*.sent')))==len(events)
    assert run('tls-notify').returncode==0 and received.read_bytes()==first
    assert len([json.loads(l) for l in first.splitlines()])==len(events)
    spool.chmod(0o755)
    unsafe=run('tls-renew-all')
    assert unsafe.returncode!=0 and 'TENSEKAI_TLS_NOTIFY_QUEUE_FAILED' in unsafe.stderr,(unsafe.stdout,unsafe.stderr)
    assert run('tls-notify').returncode!=0
    assert marker.read_text()=='missing.toml\n'
print('TENSEKAI_TLS_NOTIFY_OK optional queue, dedup, offline status, retry, protected delivery')
