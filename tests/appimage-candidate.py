#!/usr/bin/env python3
"""Verify actual AppImage local development workflow without elevated privileges."""
import http.client,json,os,pathlib,signal,socket,subprocess as sp,sys,tempfile,time,shutil
assert os.geteuid()!=0 and os.environ.get('GITHUB_ACTIONS')=='true'
image=pathlib.Path(sys.argv[1]).resolve()
adapter=pathlib.Path(sys.argv[2]).resolve()
assert image.is_file()
env=dict(os.environ,APPIMAGE_EXTRACT_AND_RUN='1')
def run(*args,check=True):
    p=sp.run([str(image),*map(str,args)],env=env,text=True,capture_output=True,timeout=90)
    if check and p.returncode:print(p.stdout,p.stderr,flush=True);p.check_returncode()
    return p
assert run('--version').stdout.strip()=='8.5.14'
assert 'local development' in run('--help').stdout
assert run('php','-r','echo PHP_VERSION;').stdout=='8.5.14'
with tempfile.TemporaryDirectory(prefix='tensekai-image-',dir=os.environ['RUNNER_TEMP']) as td:
    root=pathlib.Path(td)/'project';run('init',root)
    assert run('init',root,check=False).returncode!=0
    assert (root/'app/htdocs/index.html').is_file()
    with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
    cfg=root/'server.toml';cfg.write_text(cfg.read_text().replace('127.0.0.1:6100',f'127.0.0.1:{port}'))
    def call(path,identity=None):
        c=http.client.HTTPConnection('127.0.0.1',port,timeout=8)
        try:
            c.request('GET',path,headers={'X-Identity':identity} if identity else {})
            r=c.getresponse();return r.status,r.read(),r.getheader('x-tensei-world')
        finally:c.close()
    app=root/'app'
    fixture=pathlib.Path('tests/docker-candidate-fixture.php')
    (app/'htdocs/index.php').write_bytes(fixture.read_bytes())
    (app/'composer.json').write_text(json.dumps({'name':'tensekai/appimage-smoke','require':{'tensekai/adapter-php':'dev-test'},'repositories':[{'type':'path','url':str(adapter),'options':{'symlink':False,'versions':{'tensekai/adapter-php':'dev-test'}}}]}))
    run('php',shutil.which('composer'),'--working-dir='+str(app),'install','--no-dev','--no-plugins','--no-scripts','--no-interaction')
    run('php',shutil.which('composer'),'--working-dir='+str(app),'check-platform-reqs')
    for mode in ('classic','isekai'):
        (app/'Madosho').write_text('isekai='+str(mode=='isekai').lower()+'\n')
        logfile=root/(mode+'.log')
        with logfile.open('w') as log:
            p=sp.Popen([str(image),'run',str(cfg)],env=env,stdout=log,stderr=sp.STDOUT,start_new_session=True)
            try:
                end=time.monotonic()+120
                while True:
                    assert p.poll() is None and time.monotonic()<end,logfile.read_text()
                    try:
                        status,body,world=call('/probe');break
                    except OSError:time.sleep(.2)
                assert status==200 and (world is not None)==(mode=='isekai')
                for i in range(128):
                    token=f'appimage-{i}' if i%2 else None
                    status,body,world=call('/probe',token)
                    assert status==200 and (world is not None)==(mode=='isekai')
                    assert json.loads(body)=={'version':'8.5.14','previous':None,'identity':token,'count':1},body
            finally:
                try:os.killpg(p.pid,signal.SIGTERM)
                except ProcessLookupError:pass
                try:p.wait(timeout=20)
                except sp.TimeoutExpired:
                    os.killpg(p.pid,signal.SIGKILL);p.wait()
            assert 'ISEKAI_MEMORY_FAIL' not in logfile.read_text(),logfile.read_text()
            print('TENSEKAI_APPIMAGE_MODE_OK',mode,flush=True)
    # No system installation or global config was created.
    assert not pathlib.Path('/etc/tensekai/kamisho.toml').exists()
print('TENSEKAI_APPIMAGE_LOCAL_OK init no overwrite, bundled PHP Classic and Isekai',flush=True)
