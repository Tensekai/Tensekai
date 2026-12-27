#!/usr/bin/env python3
"""Real primary native HTTP/TLS with one registered Isekai site and a Classic neighbor."""
import hashlib,http.client,json,os,pathlib,shutil,signal,socket,ssl,subprocess as sp,sys,tempfile,threading,time
assert os.geteuid()==0 and os.environ.get('GITHUB_ACTIONS')=='true' and os.environ.get('TENSEKAI_DISPOSABLE_CI')=='1'
package=pathlib.Path(sys.argv[1]).resolve();vendor=pathlib.Path(sys.argv[2]).resolve()
master_override=pathlib.Path(sys.argv[3]).resolve(strict=True) if len(sys.argv)==4 else None
assert len(sys.argv) in (3,4)
if master_override:assert os.environ.get('TENSEKAI_ENGINEERING_MASTER_OVERRIDE')=='1' and master_override.is_file()
assert vendor.is_dir() and (vendor/'autoload.php').is_file()
parent=pathlib.Path('/sys/fs/cgroup')/f'tensekai-public-registered-{os.getpid()}'
parent.mkdir()
def q(x):return json.dumps(str(x))
def write(path,data,gid,mode=0o640):
    path.write_text(data);os.chown(path,0,gid);path.chmod(mode)
def run(*args):
    return sp.run(list(map(str,args)),check=True,capture_output=True,text=True,timeout=60)
try:
    (parent/'cgroup.subtree_control').write_text('+cpu +memory +pids')
    with tempfile.TemporaryDirectory(prefix='tensekai-public-registered-',dir='/var/lib') as td:
        base=pathlib.Path(td);base.chmod(0o755)
        binaries=base/'runtime';binaries.mkdir(mode=0o755)
        for name in ('tensekai-runtime','tensekai-kami','php-cli'):
            target=binaries/name;shutil.copyfile(master_override if name=='tensekai-kami' and master_override else package/name,target);target.chmod(0o555)
        runtime=binaries/'tensekai-runtime';master=binaries/'tensekai-kami'
        cfg=base/'master.toml'
        text=f'listen="0.0.0.0:443"\nhttp_listen="0.0.0.0:80"\ntls=true\npublic_tls=true\nisolate_users=true\nrestart_workers=true\ncgroup_parent={q(parent)}\n[runtimes.php85]\nbinary={q(runtime)}\nphp_version="8.5.14"\n'
        certificates={}
        signals=base/'signals';signals.mkdir(mode=0o700);os.chown(signals,23301,23301)
        source=None
        for mode,uid in [('isekai',23301),('classic',23302)]:
            host=mode+'.tensekai.test';site=base/mode;site.mkdir(mode=0o755)
            app=site/'app';app.mkdir(mode=0o755);public=app/'htdocs';public.mkdir(mode=0o755)
            ini=site/'php.ini';shutil.copyfile(package/'php.ini',ini);os.chown(ini,0,uid);ini.chmod(0o640)
            if mode=='isekai':
                shutil.copytree(vendor,app/'vendor')
                for manifest in ('composer.json','composer.lock'):
                    shutil.copyfile(vendor.parent/manifest,app/manifest)
                (app/'version.php').write_text('<?php return "one";')
                (public/'index.php').write_text(r"""<?php
declare(strict_types=1);
use Tensekai\Adapters\Php\Php;
use Tensekai\Adapters\Php\Request;
use Tensekai\Adapters\Php\Response;
require_once dirname(__DIR__).'/vendor/autoload.php';
$boot=static fn()=>(object)['prior'=>null,'count'=>0,'release'=>require dirname(__DIR__).'/version.php'];
$handler=static function($state,Request $r):Response{
    $prior=$state->prior;$state->prior=$r->header('x-identity');
    if($r->path()==='/slow'){
        file_put_contents(__SIGNALS__ . '/started', '1');
        for($i=0;$i<400&&!is_file(__SIGNALS__ . '/finish');++$i){clearstatcache();usleep(100000);}
        if(!is_file(__SIGNALS__ . '/finish'))throw new RuntimeException('drain deadline');
    }
    return Response::json(['mode'=>'isekai','prior'=>$prior,'identity'=>$state->prior,'count'=>++$state->count,
      'release'=>$state->release,'version'=>PHP_VERSION,'pid'=>getmypid(),'https'=>$r->server['HTTPS']??'off','host'=>$r->server['HTTP_HOST']??'','port'=>(int)($r->server['SERVER_PORT']??0)]);
};
if(Php::serve($boot,$handler))return;
""".replace('__SIGNALS__',q(signals)))
                (app/'Madosho').write_text('isekai=true\nkage=true\n')
                source=site/'incoming';shutil.copytree(app,source)
                for item in [source,*source.rglob('*')]:
                    os.chown(item,uid,uid);item.chmod(0o750 if item.is_dir() else 0o640)
                for item in [app,*app.rglob('*')]:
                    os.chown(item,0,uid);item.chmod(0o750 if item.is_dir() else 0o640)
            else:
                (public/'index.php').write_text('<?php echo json_encode(["mode"=>"classic","version"=>PHP_VERSION,"pid"=>getmypid(),"https"=>$_SERVER["HTTPS"]??"off","host"=>$_SERVER["HTTP_HOST"]??"","port"=>(int)($_SERVER["SERVER_PORT"]??0)]);')
            if mode=='classic':(public/'index.php').chmod(0o644)
            crt=site/'site.crt';key=site/'site.key'
            run('openssl','req','-x509','-newkey','rsa:2048','-nodes','-days','2','-subj','/CN='+host,'-addext','subjectAltName=DNS:'+host,'-keyout',key,'-out',crt)
            for file in (crt,key):os.chown(file,0,uid);file.chmod(0o640)
            certificates[mode]=crt
            worker=site/'initial.toml'
            worker_text=f'[server]\nlisten="0.0.0.0:443"\nphp_threads={4 if mode=="isekai" else 2}\nmax_inflight=128\nhosts=["{host}"]\n[server.tls]\ncertificate={q(crt)}\nprivate_key={q(key)}\n[application]\nroot={q(app)}\npublic="htdocs"\n[php]\nini={q(ini)}\n'
            if mode=='isekai':worker_text+='persistent=true\n[php.isekai]\ncount=32\nprewarm=32\nadaptive=false\n'
            write(worker,worker_text,uid)
            marker=site/'current';write(marker,'initial.toml\n',0,0o600)
            text+=f'[[sites]]\nhosts=["{host}"]\ntransport="both"\nruntime_id="php85"\nconfig={q(worker)}\nuid={uid}\ngid={uid}\nvalidate_portable_ini=true\n[sites.limits]\ncpu_millis=2000\nmemory_mib=2048\npids_max=256\n[sites.deploy]\nmarker={q(marker)}\ngeneration_memory_mib=768\ngeneration_pids_max=128\n'
            if mode=='isekai':text+=f'require_k128=true\nsource_root={q(source)}\n'
        cfg.write_text(text);cfg.chmod(0o600)
        logfile=base/'master.log'
        def get(mode,tls,identity=None,path='/probe'):
            host=mode+'.tensekai.test';port=443 if tls else 80
            raw=socket.create_connection(('127.0.0.1',port),timeout=65 if path=='/slow' else 10)
            conn=ssl.create_default_context(cafile=str(certificates[mode])).wrap_socket(raw,server_hostname=host) if tls else raw
            try:
                extra=f'X-Identity: {identity}\r\n' if identity else ''
                conn.sendall((f'GET {path} HTTP/1.1\r\nHost: {host}\r\nConnection: close\r\n'+extra+'\r\n').encode())
                resp=http.client.HTTPResponse(conn);resp.begin();body=resp.read()
                assert resp.status==200,(mode,tls,resp.status,body)
                return json.loads(body),resp.getheader('x-tensei-world')
            finally:conn.close()
        with logfile.open('wb') as log:
            p=sp.Popen([str(master),'--config',str(cfg)],cwd='/',stdout=log,stderr=sp.STDOUT)
            t=None
            try:
                def wait_for(predicate,seconds=180):
                    until=time.monotonic()+seconds
                    while not predicate():
                        assert p.poll() is None and time.monotonic()<until,logfile.read_text()[-18000:]
                        time.sleep(.05)
                wait_for(lambda:'TENSEKAI_SOURCE_DEPLOY_ACTIVATED ' in logfile.read_text())
                a,w=get('isekai',False);b,_=get('classic',False)
                assert a['release']=='one' and w is not None
                classic_pid=b['pid']
                for mode,uid in [('isekai',23301),('classic',23302)]:
                    for tls in (False,True):
                        for i in range(96 if mode=='isekai' else 16):
                            token=f'public-canary-{i}' if i%2 else None
                            value,world=get(mode,tls,token)
                            assert value['mode']==mode and value['version']=='8.5.14'
                            assert value['https']==('on' if tls else 'off') and value['port']==(443 if tls else 80)
                            assert value['host']==mode+'.tensekai.test'
                            assert (world is not None)==(mode=='isekai')
                            if mode=='isekai':assert value['release']=='one' and value['prior'] is None and value['identity']==token and value['count']==1,value
                            status=pathlib.Path('/proc')/str(value['pid'])/'status'
                            assert next(l for l in status.read_text().splitlines() if l.startswith('Uid:')).split()[1]==str(uid)
                assert 'TENSEKAI_INTERNAL_APP_READY entrypoint=/index.php' in logfile.read_text()
                print('TENSEKAI_PUBLIC_SINGLE_ISEKAI_OK native HTTP/HTTPS, exact metadata, real tenant UID, isolated registered snapshots and Classic neighbor',flush=True)
                assert source is not None
                old_replies=[];old_errors=[]
                def slow_request():
                    try:old_replies.append(get('isekai',True,'old-in-flight','/slow')[0])
                    except Exception as e:old_errors.append(str(e))
                t=threading.Thread(target=slow_request);t.start()
                wait_for(lambda:(signals/'started').exists(),15)
                next_version=source/'version.next';next_version.write_text('<?php return "two";')
                os.chown(next_version,23301,23301);next_version.chmod(0o640);next_version.replace(source/'version.php')
                # From the first probe through the cutover, every new connection
                # must return one complete generation, without replay or outage.
                seen=[];until=time.monotonic()+60
                while True:
                    assert p.poll() is None and time.monotonic()<until,logfile.read_text()[-18000:]
                    value,world=get('isekai',len(seen)%2==0,f'during-{len(seen)}')
                    assert world is not None and value['release'] in ('one','two')
                    assert value['prior'] is None and value['count']==1 and value['identity']==f'during-{len(seen)}'
                    seen.append(value['release'])
                    if value['release']=='two':break
                    time.sleep(.03)
                assert t.is_alive() and not old_errors,old_errors
                for i in range(48):
                    value,world=get('isekai',i%2==0,f'after-{i}')
                    assert world is not None and value['release']=='two' and value['prior'] is None and value['identity']==f'after-{i}' and value['count']==1,value
                (signals/'finish').touch();os.chown(signals/'finish',23301,23301)
                t.join(15);assert not t.is_alive() and not old_errors and len(old_replies)==1,old_errors
                assert old_replies[0]['release']=='one' and old_replies[0]['identity']=='old-in-flight' and old_replies[0]['prior'] is None,old_replies
                assert get('classic',True)[0]['pid']==classic_pid
                logs=logfile.read_text()
                assert logs.count('TENSEKAI_K128_DEPLOY_BOOTSTRAP_READY owners=4 contexts=128')>=2
                assert logs.count('TENSEKAI_KAGE_PLUS_RECLAIM owner=')>=256
                assert 'TENSEKAI_DEPLOY_DRAIN_TIMEOUT' not in logs and 'ISEKAI_MEMORY_FAIL' not in logs
                group=parent/'tensekai-site-23301'
                wait_for(lambda:len(list(group.glob('generation-*')))==1,45)
                print('TENSEKAI_PUBLIC_KAGE_PLUS_HOT_DEPLOY_OK',json.dumps({'cutover_probes':len(seen),'old_inflight_completed':True,'classic_neighbor_unchanged':True,'worlds_per_generation':128,'site_peak_bytes':int((group/'memory.peak').read_text())}),flush=True)
            except Exception:
                print(logfile.read_text()[-22000:],flush=True);raise
            finally:
                if t is not None and t.is_alive():
                    (signals/'finish').touch();os.chown(signals/'finish',23301,23301)
                    t.join(5)
                if p.poll() is None:p.send_signal(signal.SIGTERM)
                try:p.wait(timeout=35)
                except sp.TimeoutExpired:p.kill();p.wait()
            assert p.returncode==0,logfile.read_text()
finally:
    for group in parent.glob('tensekai-site-*'):
        (group/'cgroup.kill').write_text('1')
        for leaf in group.glob('generation-*'):
            for _ in range(100):
                try:leaf.rmdir();break
                except OSError:time.sleep(.05)
        for _ in range(100):
            try:group.rmdir();break
            except OSError:time.sleep(.05)
    parent.rmdir()
