#!/usr/bin/env python3
"""Disposable Docker image verification with default seccomp and non-root user."""
import http.client,json,os,pathlib,subprocess as sp,sys,time
image,version,fixture,out=sys.argv[1:5]
profile=sys.argv[5] if len(sys.argv)==6 else None
fixture=pathlib.Path(fixture).resolve();out=pathlib.Path(out);out.mkdir(parents=True,exist_ok=True)
assert os.environ.get('GITHUB_ACTIONS')=='true'
def run(*args):
    return sp.check_output(list(args),text=True,timeout=120).strip()
def smoke(mode,app=None):
    name='tensekai-docker-'+mode
    args=['docker','run','-d','--name',name,'-p','127.0.0.1::8080']
    if profile and mode=='isekai':
        args+=['--cap-drop','ALL','--security-opt','no-new-privileges','--security-opt','seccomp='+profile]
    if app:args+=['--mount',f'type=bind,source={app},target=/var/www/tensekai,readonly']
    run(*args,image)
    try:
        inspect=json.loads(run('docker','inspect',name))[0]
        assert not inspect['HostConfig']['Privileged'] and inspect['Config']['User']=='10001:10001'
        assert not inspect['HostConfig'].get('CapAdd')
        if profile and mode=='isekai':
            assert 'ALL' in inspect['HostConfig'].get('CapDrop',[])
            security=inspect['HostConfig'].get('SecurityOpt',[])
            assert any(x.startswith('seccomp=') and 'unconfined' not in x for x in security),security
            status=run('docker','exec',name,'cat','/proc/self/status')
            assert any(x.split()[-1]=='2' for x in status.splitlines() if x.startswith('Seccomp:'))
            assert any(int(x.split()[-1],16)==0 for x in status.splitlines() if x.startswith('CapEff:'))
        port=int(run('docker','port',name,'8080/tcp').rsplit(':',1)[1])
        def call(path,identity=None):
            con=http.client.HTTPConnection('127.0.0.1',port,timeout=8)
            try:
                con.request('GET',path,headers={'X-Identity':identity} if identity else {})
                res=con.getresponse();body=res.read();return res.status,body,res.getheader('x-tensei-world')
            finally:con.close()
        deadline=time.monotonic()+90
        while True:
            assert time.monotonic()<deadline,run('docker','logs',name)
            try:
                status,body,world=call('/' if mode=='static' else '/probe')
                if status==200:break
            except OSError:pass
            time.sleep(.2)
        assert run('docker','exec',name,'id','-u')=='10001'
        assert run('docker','exec',name,'/opt/tensekai/php-cli','-n','-r','echo PHP_VERSION;')==version
        assert run('docker','exec',name,'/opt/tensekai/php-cli','-c','/etc/tensekai/php.ini','-r','echo extension_loaded("Zend OPcache") ? "yes" : "no";')=='yes'
        if mode=='static':assert b'Tensekai is ready' in body and world is None
        else:
            assert (world is not None)==(mode=='isekai'),(mode,world)
            assert json.loads(body)=={'version':version,'previous':None,'identity':None,'count':1},body
            for i in range(256):
                token=f'canary-{i}' if i%2 else None
                status,body,world=call('/probe',token)
                assert status==200 and (world is not None)==(mode=='isekai')
                assert json.loads(body)=={'version':version,'previous':None,'identity':token,'count':1},body
        print('TENSEKAI_DOCKER_MODE_OK',version,mode,flush=True)
    finally:
        sp.run(['docker','logs',name],stdout=(out/f'{mode}.log').open('w'),stderr=sp.STDOUT,check=False)
        sp.run(['docker','rm','-f',name],check=False)
if not profile:smoke('static')
for mode in (('isekai',) if profile else ('classic','isekai')):
    (fixture/'Madosho').write_text('isekai='+('true' if mode=='isekai' else 'false')+'\n')
    smoke(mode,fixture)
