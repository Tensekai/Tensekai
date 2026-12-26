#!/usr/bin/env python3
"""Disposable actual Pebble CA; real HTTP-01 responder and root-only Rust test."""
import json,os,pathlib,shutil,signal,socket,socketserver,ssl,struct,subprocess,sys,tempfile,threading,time,urllib.request
ROOT=pathlib.Path(__file__).resolve().parents[1]
MASTER=ROOT/'target/master/release/tensekai-kami'
TEST=pathlib.Path(sys.argv[1]).resolve()
assert len(sys.argv) in (2,3)
EXPORT=pathlib.Path(sys.argv[2]) if len(sys.argv)==3 else None
assert os.geteuid()==0
IMAGE='ghcr.io/letsencrypt/pebble:2.10.1@sha256:5080492187bea12909c053d7a2b90a9e95104ef1c82381828e7823db71ce7e54'
HOSTS=('a.tensekai.test','b.tensekai.test')
# Pebble's resolver uses this loopback-only test DNS server. No public DNS
# or validation bypass; A records only for the two exact fixture names.
def dns_reply(data):
    if len(data)<12:return b''
    qid,flags,qd,_,_,_=struct.unpack('!6H',data[:12])
    if qd!=1:return b''
    pos=12;labels=[]
    while pos<len(data) and data[pos]:
        length=data[pos];pos+=1
        if length>63 or pos+length>len(data):return b''
        labels.append(data[pos:pos+length]);pos+=length
    pos+=1
    if pos+4>len(data):return b''
    typ,cls=struct.unpack('!HH',data[pos:pos+4]);end=pos+4
    known=b'.'.join(labels).decode('ascii',errors='replace').lower() in HOSTS
    answer=known and typ==1 and cls==1
    header=struct.pack('!6H',qid,0x8180 if known else 0x8183,1,int(answer),0,0)
    return header+data[12:end]+(b'\xc0\x0c'+struct.pack('!HHIH',1,1,0,4)+socket.inet_aton('127.0.0.1') if answer else b'')
class UDP(socketserver.BaseRequestHandler):
    def handle(self):
        data,sock=self.request;response=dns_reply(data)
        if response:sock.sendto(response,self.client_address)
class TCP(socketserver.StreamRequestHandler):
    def handle(self):
        h=self.rfile.read(2)
        if len(h)!=2:return
        response=dns_reply(self.rfile.read(struct.unpack('!H',h)[0]))
        if response:self.wfile.write(struct.pack('!H',len(response))+response)
def run(args,**kw):
    return subprocess.run(args,check=True,timeout=60,**kw)
with tempfile.TemporaryDirectory(prefix='tensekai-pebble-',dir='/var/lib') as td:
    base=pathlib.Path(td);base.chmod(0o755)
    challenge=base/'web/.well-known/acme-challenge';challenge.mkdir(parents=True,mode=0o755)
    (base/'deploy').mkdir(mode=0o700)
    # Only ephemeral CA/API keys inside this fixture; never add test roots to
    # host/system trust. The container gets a read-only mount of API material.
    api=base/'api';api.mkdir(mode=0o755)
    run(['openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','2','-subj','/CN=Tensekai disposable API CA','-addext','basicConstraints=critical,CA:TRUE','-addext','keyUsage=critical,keyCertSign,cRLSign','-keyout',str(base/'api-ca.key'),'-out',str(base/'api-ca.pem')],capture_output=True)
    run(['openssl','req','-new','-newkey','rsa:2048','-nodes','-subj','/CN=localhost','-keyout',str(api/'key.pem'),'-out',str(base/'api.csr')],capture_output=True)
    ext=base/'ext.cnf';ext.write_text('basicConstraints=critical,CA:FALSE\nkeyUsage=critical,digitalSignature,keyEncipherment\nextendedKeyUsage=serverAuth\nsubjectAltName=DNS:localhost,IP:127.0.0.1\n')
    run(['openssl','x509','-req','-in',str(base/'api.csr'),'-CA',str(base/'api-ca.pem'),'-CAkey',str(base/'api-ca.key'),'-CAcreateserial','-days','2','-extfile',str(ext),'-out',str(api/'cert.pem')],capture_output=True)
    (api/'key.pem').chmod(0o644) # disposable container test key only
    (api/'config.json').write_text(json.dumps({'pebble':{'listenAddress':'127.0.0.1:14000','managementListenAddress':'127.0.0.1:15000','certificate':'/fixture/cert.pem','privateKey':'/fixture/key.pem','httpPort':5002,'tlsPort':5001,'ocspResponderURL':'','externalAccountBindingRequired':False,'retryAfter':{'authz':1,'order':1},'profiles':{'default':{'description':'test','validityPeriod':7776000}}}}))
    cfg=base/'challenge.toml';cfg.write_text('listen="127.0.0.1:5002"\n[hosts]\n'+''.join(f'"{h}"={json.dumps(str(base/"web"))}\n' for h in HOSTS));cfg.chmod(0o644)
    binary=base/'master';shutil.copyfile(MASTER,binary);binary.chmod(0o755)
    dns_udp=socketserver.ThreadingUDPServer(('127.0.0.1',8053),UDP)
    dns_tcp=socketserver.ThreadingTCPServer(('127.0.0.1',8053),TCP)
    for srv in (dns_udp,dns_tcp):threading.Thread(target=srv.serve_forever,daemon=True).start()
    name='tensekai-pebble-'+str(os.getpid())
    log=base/'challenge.log'
    with log.open('wb') as out:
        responder=subprocess.Popen([str(binary),'tls-challenge-serve',str(cfg)],user=65534,group=65534,extra_groups=[],cwd='/',stdout=out,stderr=subprocess.STDOUT)
        try:
            for _ in range(100):
                if responder.poll() is not None:raise RuntimeError(log.read_text())
                if 'TENSEKAI_ACME_HTTP01_READY' in log.read_text():break
                time.sleep(.05)
            else:raise RuntimeError('challenge listener not ready')
            run(['docker','pull','--platform','linux/amd64',IMAGE])
            architecture=subprocess.check_output(['docker','image','inspect','--format','{{.Os}}/{{.Architecture}}',IMAGE],text=True).strip()
            assert architecture=='linux/amd64',architecture
            run(['docker','run','-d','--platform','linux/amd64','--name',name,'--network','host','-e','PEBBLE_VA_NOSLEEP=1','-e','PEBBLE_VA_ALWAYS_VALID=0','-e','PEBBLE_WFE_NONCEREJECT=0','-e','PEBBLE_WFE_AUTHZREUSE=0','-v',str(api)+':/fixture:ro',IMAGE,'-config','/fixture/config.json','-dnsserver','127.0.0.1:8053'])
            context=ssl.create_default_context(cafile=str(base/'api-ca.pem'))
            opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),urllib.request.HTTPSHandler(context=context))
            for _ in range(100):
                if subprocess.check_output(['docker','inspect','--format','{{.State.Running}}',name],text=True).strip()!='true':
                    raise RuntimeError('Pebble container exited before readiness')
                try:
                    with opener.open('https://localhost:14000/dir',timeout=2) as r:assert 'newOrder' in json.load(r)
                    with opener.open('https://localhost:15000/roots/0',timeout=2) as r:(base/'issued-root.pem').write_bytes(r.read())
                    break
                except (OSError,urllib.error.URLError):time.sleep(.2)
            else:raise RuntimeError('Pebble HTTPS not ready')
            result=subprocess.run([str(TEST),'--ignored','--exact','acme_client::pebble_tests::local_ca_lifecycle','--nocapture'],env={**os.environ,'TENSEKAI_PEBBLE_FIXTURE':str(base)},capture_output=True,text=True,timeout=660)
            print(result.stdout,flush=True);print(result.stderr,flush=True)
            assert result.returncode==0 and 'TENSEKAI_PEBBLE_LIFECYCLE_OK' in result.stdout,'real CA lifecycle failed or test not executed'
            if EXPORT is not None:
                # Root-private ephemeral handoff within this runner only, never
                # a cache/artifact. Export only the two leaf pairs and trust root.
                assert EXPORT.is_absolute() and EXPORT.parent==pathlib.Path('/var/lib') and EXPORT.name.startswith('tensekai-ci-pebble-')
                EXPORT.mkdir(mode=0o700)
                state=base/'deploy/.tensekai-test-local.acme'
                archives=list(state.glob('standby-leaf-*.json'));assert len(archives)==1,archives
                for label,record in [('first',archives[0]),('second',state/'standby.json')]:
                    directory=json.loads(record.read_text())['directory']
                    assert pathlib.Path(directory).name==directory and directory.startswith('issued-')
                    for source,suffix in [('fullchain.pem','crt'),('privkey.pem','key')]:
                        dest=EXPORT/(label+'.'+suffix);shutil.copyfile(state/directory/source,dest);dest.chmod(0o600)
                shutil.copyfile(base/'issued-root.pem',EXPORT/'root.pem');(EXPORT/'root.pem').chmod(0o600)
        finally:
            subprocess.run(['docker','logs',name],timeout=20,check=False)
            subprocess.run(['docker','rm','-f',name],timeout=20,check=False)
            if responder.poll() is None:responder.send_signal(signal.SIGTERM)
            try:responder.wait(timeout=10)
            except subprocess.TimeoutExpired:responder.kill();responder.wait()
            print(log.read_text(),flush=True)
            for srv in (dns_udp,dns_tcp):srv.shutdown();srv.server_close()
print('TENSEKAI_ACME_PEBBLE_OK',flush=True)
