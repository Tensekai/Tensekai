#!/usr/bin/env python3
"""Offline manual-primary failover selection and publication; no CA network."""
import os,pathlib,subprocess,tempfile,json,tomllib,hashlib,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
MASTER=ROOT/'target/master/release/tensekai-kami'
assert os.geteuid()==0
with tempfile.TemporaryDirectory(prefix='tensekai-failover-',dir='/var/lib') as td:
    base=pathlib.Path(td);base.chmod(0o755)
    def pair(name,days,host='a.test'):
        cert=base/(name+'.pem');key=base/(name+'.key')
        subprocess.run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days',str(days),'-subj','/CN='+host,'-addext','subjectAltName=DNS:'+host,'-keyout',str(key),'-out',str(cert)],check=True,capture_output=True)
        key.chmod(0o600);cert.chmod(0o644)
        return cert,key
    primary,primary_key=pair('primary',1)
    standby,standby_key=pair('standby',90)
    replacement,replacement_key=pair('replacement',90)
    wrong,wrong_key=pair('wrong',90,'wrong.test')
    ca=base/'ca.pem';ca.write_bytes(primary.read_bytes()+standby.read_bytes()+replacement.read_bytes()+wrong.read_bytes());ca.chmod(0o644)
    d=base/'a';d.mkdir(mode=0o755)
    webroot=d/'acme';(webroot/'.well-known/acme-challenge').mkdir(parents=True)
    rev=d/'site-v1.toml'
    q=lambda p:json.dumps(str(p))
    rev.write_text('[server]\nlisten="0.0.0.0:443"\nhosts=["a.test"]\n[server.tls]\ncertificate='+q(primary)+'\nprivate_key='+q(primary_key)+'\n');rev.chmod(0o640)
    marker=d/'active.marker';last=d/'.active.marker.last-good'
    for p in (marker,last):p.write_text(rev.name+'\n');p.chmod(0o600)
    config=base/'master.toml'
    fixed='listen="0.0.0.0:443"\nhttp_listen="0.0.0.0:80"\ntls=true\npublic_tls=true\nisolate_users=true\n[[sites]]\nhosts=["a.test"]\ntransport="https"\nruntime_id="php85"\ngid=23301\nconfig='+q(rev)+'\nacme_webroot='+q(webroot)+'\n'
    def write(pc=primary,pk=primary_key,sc=standby,sk=standby_key,margin=1440,restore=True,extra=''):
        policy='[sites.acme_fallback]\nemail="admin@example.com"\nprimary_certificate='+q(pc)+'\nprimary_private_key='+q(pk)+'\ntrust_ca='+q(ca)+'\nactivation_margin_minutes='+str(margin)+'\nauto_restore='+str(restore).lower()+'\n'
        if sc is not None:policy+='standby_certificate='+q(sc)+'\nstandby_private_key='+q(sk)+'\n'
        config.write_text(fixed+extra+policy+'[sites.deploy]\nmarker='+q(marker)+'\ngeneration_memory_mib=512\ngeneration_pids_max=64\n');config.chmod(0o600)
    def run(*args):
        return subprocess.run([str(MASTER),'tls-failover',str(config),'a.test',*args],capture_output=True,text=True,timeout=45)
    write(margin=75)
    healthy=run('--apply')
    assert healthy.returncode==0 and 'action=keep-primary' in healthy.stdout,(healthy.stdout,healthy.stderr)
    assert marker.read_text().strip()==rev.name
    write()
    plan=run('--plan')
    assert plan.returncode==0 and 'action=activate-standby' in plan.stdout,(plan.stdout,plan.stderr)
    assert marker.read_text().strip()==rev.name
    assert not list(d.glob('tls-failover-*.toml'))
    # Incorrect hostname/key and unavailable standby must not publish.
    for sc,sk in [(wrong,wrong_key),(standby,wrong_key),(None,None)]:
        write(sc=sc,sk=sk)
        bad=run('--apply')
        assert bad.returncode!=0,(bad.stdout,bad.stderr)
        assert marker.read_text().strip()==rev.name
    # First native preparation respects the lead time and CA hold.
    write(pc=replacement,pk=replacement_key,sc=None,sk=None,margin=75)
    # With an unknown accepted leaf, reject rather than reclassify it.
    assert run('--prepare').returncode!=0
    write(sc=None,sk=None,margin=75)
    lineage='tensekai-standby-'+hashlib.sha256(b'a.test').hexdigest()
    native=d/('.'+lineage+'.acme');native.mkdir(mode=0o700)
    hold=native/'production-ca-retry.json'
    hold.write_text(json.dumps(dict(until=int(time.time())+172800)));hold.chmod(0o600)
    deferred=run('--prepare')
    assert deferred.returncode==0 and 'TENSEKAI_TLS_STANDBY_CA_DEFERRED' in deferred.stderr,(deferred.stdout,deferred.stderr)
    def batch(command,*args):
        return subprocess.run([str(MASTER),command,str(config),*args],capture_output=True,text=True,timeout=45)
    hourly=batch('tls-renew-all')
    assert hourly.returncode==0 and 'TENSEKAI_TLS_FAILOVER_SITE host=a.test mode=--prepare' in hourly.stdout and 'TENSEKAI_TLS_STANDBY_CA_DEFERRED' in hourly.stderr,(hourly.stdout,hourly.stderr)
    assert marker.read_text().strip()==rev.name
    offline=batch('tls-failover-all','--status')
    assert offline.returncode==0 and 'action=keep-primary' in offline.stdout and 'apply=false' in offline.stdout,(offline.stdout,offline.stderr)
    assert not (native/'renewal-attempt.json').exists()
    assert marker.read_text().strip()==rev.name
    # Fixture simulates a native-issued pair with valid private-state hashes,
    # but self-signed material is not trusted by the native system CA policy.
    issued=native/'issued-1-123';issued.mkdir(mode=0o700)
    c=issued/'fullchain.pem';k=issued/'privkey.pem'
    c.write_bytes(standby.read_bytes());k.write_bytes(standby_key.read_bytes())
    c.chmod(0o600);k.chmod(0o600)
    der=subprocess.check_output(['openssl','x509','-in',str(c),'-outform','DER'])
    lr=native/('leaf-'+hashlib.sha256(der).hexdigest());lr.write_text('native-production\n');lr.chmod(0o600)
    digest=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
    ptr=native/'standby.json';record=dict(directory=issued.name,cert_sha256=digest(c),key_sha256=digest(k))
    ptr.write_text(json.dumps(record));ptr.chmod(0o600)
    bad=run('--prepare')
    assert bad.returncode!=0 and 'TENSEKAI_TLS_STANDBY_READY' not in bad.stdout,(bad.stdout,bad.stderr)
    bad=run('--apply')
    assert bad.returncode!=0 and marker.read_text().strip()==rev.name,(bad.stdout,bad.stderr)
    # Simulate a previously committed standby still serving after a newer
    # pointer was committed. The candidate is deliberately not publicly
    # trusted: selection must identify refresh but publication must fail.
    old_digest=hashlib.sha256(der).hexdigest()
    archive=native/('standby-leaf-'+old_digest+'.json')
    archive.write_text(json.dumps(record));archive.chmod(0o600)
    newer=native/'issued-2-456';newer.mkdir(mode=0o700)
    nc=newer/'fullchain.pem';nk=newer/'privkey.pem'
    nc.write_bytes(replacement.read_bytes());nk.write_bytes(replacement_key.read_bytes());nc.chmod(0o600);nk.chmod(0o600)
    nder=subprocess.check_output(['openssl','x509','-in',str(nc),'-outform','DER'])
    nr=native/('leaf-'+hashlib.sha256(nder).hexdigest());nr.write_text('native-production\n');nr.chmod(0o600)
    new_record=dict(directory=newer.name,cert_sha256=digest(nc),key_sha256=digest(nk))
    ptr.write_text(json.dumps(new_record))
    original_rev=rev.read_text()
    rev.write_text(original_rev.replace(q(primary),q(standby)).replace(q(primary_key),q(standby_key)))
    write(sc=None,sk=None,restore=False)
    refresh=run('--apply')
    assert refresh.returncode!=0 and 'active=previous-standby' in refresh.stdout and 'action=refresh-standby' in refresh.stdout,(refresh.stdout,refresh.stderr)
    assert marker.read_text().strip()==rev.name
    archive.unlink()
    unknown=run('--plan')
    assert unknown.returncode!=0 and 'neither configured primary nor standby' in unknown.stderr,(unknown.stdout,unknown.stderr)
    rev.write_text(original_rev)
    # An expired standby is due even if the primary is still usable;
    # persisted CA hold must prevent actual network I/O.
    expired=native/'issued-3-789';expired.mkdir(mode=0o700)
    ec=expired/'fullchain.pem';ek=expired/'privkey.pem'
    ek.write_bytes(standby_key.read_bytes());ek.chmod(0o600)
    csr=expired/'request.pem'
    subprocess.run(['openssl','req','-new','-key',str(ek),'-subj','/CN=a.test','-out',str(csr)],check=True,capture_output=True)
    db=expired/'index.txt';db.write_text('')
    serial=expired/'serial';serial.write_text('01\n')
    ca_config=expired/'ca.cnf'
    ca_config.write_text('[ca]\ndefault_ca=local\n[local]\ndatabase='+str(db)+'\nserial='+str(serial)+'\nnew_certs_dir='+str(expired)+'\nprivate_key='+str(ek)+'\ncertificate='+str(standby)+'\ndefault_md=sha256\npolicy=policy_any\n[policy_any]\ncommonName=supplied\n')
    subprocess.run(['openssl','ca','-batch','-selfsign','-config',str(ca_config),'-keyfile',str(ek),'-in',str(csr),'-startdate','20200101000000Z','-enddate','20200401000000Z','-notext','-out',str(ec)],check=True,capture_output=True)
    ec.chmod(0o600)
    eder=subprocess.check_output(['openssl','x509','-in',str(ec),'-outform','DER'])
    er=native/('leaf-'+hashlib.sha256(eder).hexdigest());er.write_text('native-production\n');er.chmod(0o600)
    ptr.write_text(json.dumps(dict(directory=expired.name,cert_sha256=digest(ec),key_sha256=digest(ek))))
    write(sc=None,sk=None,margin=75)
    renew=run('--prepare')
    assert renew.returncode==0 and 'TENSEKAI_TLS_STANDBY_RENEW_POLICY' in renew.stdout and 'TENSEKAI_TLS_STANDBY_CA_DEFERRED' in renew.stderr,(renew.stdout,renew.stderr)
    assert 'level=expired' in renew.stderr and not (native/'renewal-attempt.json').exists()
    assert marker.read_text().strip()==rev.name
    ptr.write_text(json.dumps(record))
    record['key_sha256']='0'*64;ptr.write_text(json.dumps(record))
    bad=run('--plan')
    assert bad.returncode!=0 and 'digest mismatch' in bad.stderr,(bad.stdout,bad.stderr)
    import shutil
    shutil.rmtree(native)
    write(extra='acme_email="admin@example.com"\n')
    assert run('--plan').returncode!=0
    write()
    # Pre-provisioned standby is never sent to the native preparation path.
    hourly=batch('tls-renew-all')
    assert hourly.returncode==0 and 'TENSEKAI_TLS_FAILOVER_SUMMARY enrolled=0' in hourly.stdout,(hourly.stdout,hourly.stderr)
    assert marker.read_text().strip()==rev.name
    # Two distinct opted-in sites: first has a broken marker, second still
    # gets its valid local fallback published. No CA is contacted.
    other=base/'broken';other.mkdir(mode=0o755)
    other_web=other/'acme';(other_web/'.well-known/acme-challenge').mkdir(parents=True)
    other_marker=other/'active.marker';other_last=other/'.active.marker.last-good'
    for path in (other_marker,other_last):path.write_text('missing.toml\n');path.chmod(0o600)
    original_config=config.read_text()
    broken=original_config[original_config.index('[[sites]]'):].replace('hosts=["a.test"]','hosts=["0.test"]').replace(q(webroot),q(other_web)).replace(q(marker),q(other_marker))
    config.write_text(original_config+broken)
    switched=batch('tls-failover-all')
    assert switched.returncode!=0 and 'TENSEKAI_TLS_FAILOVER_SITE_FAILED host=0.test' in switched.stderr and 'TENSEKAI_TLS_FAILOVER_PUBLICATION_REQUESTED host=a.test' in switched.stdout,(switched.stdout,switched.stderr)
    assert 'TENSEKAI_TLS_FAILOVER_SUMMARY enrolled=2 failed=1' in switched.stdout
    assert other_marker.read_text()=='missing.toml\n'
    config.write_text(original_config)
    new=marker.read_text().strip()
    assert new!=rev.name and last.read_text().strip()==rev.name
    parsed=tomllib.loads((d/new).read_text())
    assert pathlib.Path(parsed['server']['tls']['certificate']).read_bytes()==standby.read_bytes()
    # The offline fixture simulates supervisor acceptance of the revision.
    last.write_text(new+'\n')
    write(pc=replacement,pk=replacement_key,restore=False)
    no_restore=run('--apply')
    assert no_restore.returncode==0 and 'action=keep-standby' in no_restore.stdout,(no_restore.stdout,no_restore.stderr)
    assert marker.read_text().strip()==new
    write(pc=replacement,pk=replacement_key)
    # The global CA renewal veto does not disable local failover/restoration
    # on a site explicitly opted into the local selector.
    config.write_text('acme_renewal={enabled=false}\n'+config.read_text())
    restored=batch('tls-failover-all')
    assert restored.returncode==0 and 'action=restore-primary' in restored.stdout,(restored.stdout,restored.stderr)
    restored_rev=tomllib.loads((d/marker.read_text().strip()).read_text())
    assert pathlib.Path(restored_rev['server']['tls']['certificate']).read_bytes()==replacement.read_bytes()
    assert not list(base.rglob('*.acme'))
    # Normal native issuance must not replace the manually configured primary.
    ordinary=subprocess.run([str(MASTER),'tls-issue',str(config),'a.test','admin@example.com','--plan'],capture_output=True,text=True,timeout=10)
    assert ordinary.returncode!=0 and 'manual-primary' in ordinary.stderr,(ordinary.stdout,ordinary.stderr)
print('TENSEKAI_TLS_FAILOVER_OK offline selection, protected publication, restore, invalid standby rejection')
