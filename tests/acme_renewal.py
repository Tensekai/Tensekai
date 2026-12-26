#!/usr/bin/env python3
"""Offline native renewal scheduling: explicit opt-in, skip, isolation and failure."""
import os,pathlib,subprocess,tempfile,json,time,hashlib
ROOT=pathlib.Path(__file__).resolve().parents[1]
MASTER=ROOT/'target/master/release/tensekai-kami'
assert os.geteuid()==0
with tempfile.TemporaryDirectory(prefix='tensekai-renew-',dir='/var/lib') as td:
    base=pathlib.Path(td);base.chmod(0o755)
    cert=base/'long.pem';key=base/'long.key'
    subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','90','-subj','/CN=b.test','-keyout',str(key),'-out',str(cert)],check=True,capture_output=True)
    key.chmod(0o600);cert.chmod(0o644)
    text='listen="0.0.0.0:443"\nhttp_listen="0.0.0.0:80"\ntls=true\npublic_tls=true\nisolate_users=true\n'
    for host,opted in [('a.test',True),('b.test',True),('c.test',False)]:
        d=base/host;d.mkdir(mode=0o755)
        webroot=d/'acme';(webroot/'.well-known/acme-challenge').mkdir(parents=True)
        rev=d/'site.toml';rev.write_text('[server]\nlisten="0.0.0.0:443"\nhosts=["'+host+'"]\n[server.tls]\ncertificate='+json.dumps(str(cert))+'\nprivate_key='+json.dumps(str(key))+'\n');rev.chmod(0o640)
        marker=d/'deploy.marker';state=d/'.deploy.marker.last-good'
        for f in (marker,state):f.write_text(rev.name+'\n');f.chmod(0o600)
        text+='[[sites]]\nhosts=["'+host+'"]\ntransport="https"\nruntime_id="php85"\nconfig='+json.dumps(str(rev))+'\nacme_webroot='+json.dumps(str(webroot))+'\n'
        if opted:text+='acme_email="admin@example.com"\n'
        text+='[sites.deploy]\nmarker='+json.dumps(str(marker))+'\ngeneration_memory_mib=512\ngeneration_pids_max=64\n'
    cfg=base/'master.toml';cfg.write_text(text);cfg.chmod(0o600)
    def run(*args,config=cfg):
        return subprocess.run([str(MASTER),'tls-renew-all',str(config),*args],capture_output=True,text=True,timeout=20)
    before={p:p.read_bytes() for p in base.glob('*/deploy.marker')}
    plan=run('--plan')
    assert plan.returncode==0,(plan.stdout,plan.stderr)
    assert 'enrolled=2 failed=0 plan=true' in plan.stdout and 'host=c.test' not in plan.stdout
    assert not list(base.rglob('.tensekai-acme.lock')) and not list(base.rglob('*.acme'))
    # First site has a rejected/pending marker. Other opted-in site still
    # gets its real openssl expiration check. No CA network is needed.
    bad=base/'a.test/deploy.marker';bad.write_text('missing.toml\n')
    result=run()
    assert result.returncode!=0,(result.stdout,result.stderr)
    assert 'TENSEKAI_ACME_RENEW_SITE_FAILED host=a.test' in result.stderr
    assert 'TENSEKAI_ACME_RENEWAL_NOT_DUE host=b.test' in result.stdout
    assert 'enrolled=2 failed=1 plan=false' in result.stdout
    assert 'host=c.test' not in result.stdout
    assert (base/'b.test/deploy.marker').read_bytes()==before[base/'b.test/deploy.marker']
    bad.write_bytes(before[bad])
    result=run()
    assert result.returncode==0,(result.stdout,result.stderr)
    assert 'TENSEKAI_ACME_RENEWAL_NOT_DUE host=a.test' in result.stdout and 'TENSEKAI_ACME_RENEWAL_NOT_DUE host=b.test' in result.stdout
    assert 'enrolled=2 failed=0 plan=false' in result.stdout
    assert not (base/'c.test/acme/.well-known/acme-challenge/.tensekai-acme.lock').exists()
    assert not list(base.rglob('*.acme'))
    assert all(p.read_bytes()==v for p,v in before.items())
    # Global opt-out vetoes site opt-in, without touching active revisions.
    disabled=base/'disabled.toml';disabled.write_text('acme_renewal={enabled=false}\n'+text.replace('acme_email="admin@example.com"','acme_email="admin@example.com"\nacme_renewal={enabled=true}'));disabled.chmod(0o600)
    off=run(config=disabled);assert off.returncode==0 and 'enrolled=0 failed=0 plan=false' in off.stdout,(off.stdout,off.stderr)
    per=base/'per-site.toml';per.write_text('acme_renewal={strategy="percent",percent=75}\n'+text.replace('acme_email="admin@example.com"','acme_email="admin@example.com"\nacme_renewal={enabled=false,percent=70}',1));per.chmod(0o600)
    selected=run(config=per);assert selected.returncode==0 and 'enrolled=1 failed=0 plan=false' in selected.stdout and 'TENSEKAI_ACME_RENEWAL_NOT_DUE host=b.test' in selected.stdout,(selected.stdout,selected.stderr)
    assert 'source=percent' in selected.stdout
    for i,invalid in enumerate(['acme_renewal={percent=99}\n'+text,text.replace('admin@example.com','--bad',1),text.replace('hosts=["b.test"]','hosts=["a.test"]'),text.replace('transport="https"','transport="http"',1)]):
        other=base/f'invalid{i}.toml';other.write_text(invalid);other.chmod(0o600)
        rejected=run('--plan',config=other);assert rejected.returncode!=0,(rejected.stdout,rejected.stderr)
        assert 'TENSEKAI_ACME_RENEW_SITE host=' not in rejected.stdout
    # Offline status reports the accepted leaf without creating private ACME state.
    status=run('--status')
    assert status.returncode==0 and 'TENSEKAI_ACME_STATUS host=a.test' in status.stdout and 'remaining_seconds=' in status.stdout,(status.stdout,status.stderr)
    assert not list(base.rglob('*.acme'))
    # A persisted interrupted order on an initially pending site must not
    # contact the CA on a new process invocation. Seed exactly the private
    # state format; the deterministic Rust unit tests cover delay math.
    pending=base/'a.test/site.toml';pending.write_text(pending.read_text().split('[server.tls]')[0])
    pending_cfg=base/'pending.toml'
    pending_cfg.write_text(text.replace('transport="https"','transport="both"\ninitial_tls=true',1))
    pending_cfg.chmod(0o600)
    lineage='tensekai-'+hashlib.sha256(b'a.test').hexdigest()
    state=base/'a.test'/('.'+lineage+'.acme');state.mkdir(mode=0o700)
    retry=state/'renewal-attempt.json'
    now=int(time.time())
    retry.write_text(json.dumps(dict(leaf='pending',attempts=2,started=now,next_retry=now+7200,outcome='attempting')));retry.chmod(0o600)
    previous=retry.read_bytes()
    for _ in range(2):
        deferred=run(config=pending_cfg)
        assert deferred.returncode==0 and 'TENSEKAI_ACME_RETRY_DEFERRED host=a.test' in deferred.stderr,(deferred.stdout,deferred.stderr)
        assert 'TENSEKAI_ACME_ALERT host=a.test level=pending' in deferred.stderr
        assert retry.read_bytes()==previous
        assert 'TENSEKAI_ACME_RENEWAL_NOT_DUE host=b.test' in deferred.stdout
    status=run('--status',config=pending_cfg)
    assert status.returncode==0 and 'TENSEKAI_ACME_RETRY_STATUS host=a.test attempts=2 outcome=Attempting' in status.stdout,(status.stdout,status.stderr)
    assert retry.read_bytes()==previous
    assert all(p.read_bytes()==v for p,v in before.items())
    retry.chmod(0o644)
    rejected=run(config=pending_cfg)
    assert rejected.returncode!=0 and 'TENSEKAI_ACME_RENEW_SITE_FAILED host=a.test' in rejected.stderr
    assert 'TENSEKAI_ACME_RENEWAL_NOT_DUE host=b.test' in rejected.stdout
    # A completed native issuance can be recovered after a publication error.
    # Use a local self-signed certificate, which MUST fail public trust checks.
    # No CA network call is needed even when retry is due.
    retry.chmod(0o600)
    retry.write_text(json.dumps(dict(leaf='pending',attempts=2,started=now-7200,next_retry=now-1,outcome='failed')))
    pending_cfg.write_text(pending_cfg.read_text().replace('runtime_id="php85"','runtime_id="php85"\ngid=23301',1))
    issued=state/'issued-1-123';issued.mkdir(mode=0o700)
    issued_cert=issued/'fullchain.pem';issued_key=issued/'privkey.pem'
    issued_cert.write_bytes(cert.read_bytes());issued_key.write_bytes(key.read_bytes())
    issued_cert.chmod(0o600);issued_key.chmod(0o600)
    der=subprocess.check_output(['openssl','x509','-in',str(issued_cert),'-outform','DER'])
    leaf_receipt=state/('leaf-'+hashlib.sha256(der).hexdigest())
    leaf_receipt.write_text('native-production\n');leaf_receipt.chmod(0o600)
    def digest(path):return hashlib.sha256(path.read_bytes()).hexdigest()
    record=dict(scope=dict(leaf='pending',master_sha256=digest(pending_cfg),source_sha256=digest(pending)),directory=issued.name,cert_sha256=digest(issued_cert),key_sha256=digest(issued_key))
    receipt=state/'issued-recovery.json';receipt.write_text(json.dumps(record));receipt.chmod(0o600)
    recovered=run(config=pending_cfg)
    assert recovered.returncode!=0 and 'TENSEKAI_ACME_RECOVER_ISSUED host=a.test' in recovered.stdout,(recovered.stdout,recovered.stderr)
    assert 'TENSEKAI_ACME_ALERT host=a.test level=renewal-failed' in recovered.stderr
    assert json.loads(retry.read_text())['attempts']==3
    assert all(p.read_bytes()==v for p,v in before.items())
    assert len(list(state.glob('issued-*')))==2 # directory plus recovery receipt
    assert not list(base.rglob('tls-renew-*.toml'))
    assert 'TENSEKAI_ACME_RENEWAL_NOT_DUE host=b.test' in recovered.stdout
    # Reset only the root-controlled test fixture's clock to exercise
    # a tampered receipt without making a live CA request.
    retry.write_text(json.dumps(dict(leaf='pending',attempts=3,started=now-7200,next_retry=now-1,outcome='failed')))
    record['key_sha256']='0'*64;receipt.write_text(json.dumps(record))
    rejected=run(config=pending_cfg)
    assert rejected.returncode!=0 and 'TENSEKAI_ACME_RECOVER_ISSUED host=a.test' not in rejected.stdout,(rejected.stdout,rejected.stderr)
    assert 'TENSEKAI_ACME_RENEWAL_NOT_DUE host=b.test' in rejected.stdout
    assert all(p.read_bytes()==v for p,v in before.items())
    # A CA deadline outlives the local 24h backoff and process restart.
    # Remove the deliberately tampered recovery fixture so no local material
    # is available. Staging and production deadlines must be separate.
    receipt.unlink()
    ca_hold=state/'production-ca-retry.json'
    ca_hold.write_text(json.dumps(dict(until=now+172800)));ca_hold.chmod(0o600)
    retry.write_text(json.dumps(dict(leaf='pending',attempts=3,started=now-7200,next_retry=now-1,outcome='failed')))
    previous=retry.read_bytes()
    for _ in range(2):
        deferred=run(config=pending_cfg)
        assert deferred.returncode==0 and 'TENSEKAI_ACME_CA_RETRY_DEFERRED host=a.test' in deferred.stderr,(deferred.stdout,deferred.stderr)
        assert 'TENSEKAI_ACME_RENEWAL_NOT_DUE host=b.test' in deferred.stdout
        assert retry.read_bytes()==previous
    status=run('--status',config=pending_cfg)
    assert status.returncode==0 and 'TENSEKAI_ACME_CA_RETRY_STATUS host=a.test' in status.stdout and 'deferred=true' in status.stdout
    manual=subprocess.run([str(MASTER),'tls-issue',str(pending_cfg),'a.test','admin@example.com'],capture_output=True,text=True,timeout=20)
    assert manual.returncode!=0 and 'TENSEKAI_ACME_CA_RETRY_DEFERRED' in manual.stderr,(manual.stdout,manual.stderr)
    stage_hold=state/'staging-ca-retry.json'
    stage_hold.write_text(json.dumps(dict(until=now+86400)));stage_hold.chmod(0o600)
    stage=subprocess.run([str(MASTER),'tls-issue',str(pending_cfg),'a.test','admin@example.com','--dry-run'],capture_output=True,text=True,timeout=20)
    assert stage.returncode!=0 and 'staging=true' in stage.stderr,(stage.stdout,stage.stderr)
    ca_hold.chmod(0o644)
    rejected=run(config=pending_cfg)
    assert rejected.returncode!=0 and 'TENSEKAI_ACME_RENEW_SITE_FAILED host=a.test' in rejected.stderr
    assert 'TENSEKAI_ACME_RENEWAL_NOT_DUE host=b.test' in rejected.stdout
    assert all(p.read_bytes()==v for p,v in before.items())
    assert run('--unknown').returncode!=0
    cfg.chmod(0o644);assert run('--plan').returncode!=0
print('TENSEKAI_ACME_RENEWAL_OK opt-in, offline plan, due check, failure isolation, unchanged revisions')
