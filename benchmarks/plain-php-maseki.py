#!/usr/bin/env python3
"""Matched PHP Maseki benchmark: exact packages, identical handler, no HTTP cache."""
import contextlib,http.client,json,os,pathlib,re,shutil,statistics,subprocess as sp,sys,time
root=pathlib.Path(__file__).resolve().parents[1]
runtime,baseline,adapter,out=map(lambda x:pathlib.Path(x).resolve(),sys.argv[1:5])
workload=sys.argv[5]; assert workload in ('nosql','pg5')
sql=workload=='pg5';out.mkdir(parents=True,exist_ok=True)
tmp=pathlib.Path(os.environ['RUNNER_TEMP'])/'plain-benchmark';tmp.mkdir()
cpus=sorted(os.sched_getaffinity(0));assert len(cpus)>=2
service=','.join(map(str,cpus[:-2] if len(cpus)>=4 else cpus[:-1]))
workers=min(4,len(service.split(',')));loadcpu=str(cpus[-1]);dbcpu=str(cpus[-2] if len(cpus)>=4 else cpus[-1])
assert workers>=1
env={k:v for k,v in os.environ.items() if not k.startswith(('TENSEKAI_','TENSEI_','PHRUNNER_','SAKER_'))}
env.update(PHP_INI_SCAN_DIR='',USE_ZEND_ALLOC='1')
if sql:
    env.update(PHRUNNER_DB_POOL_MAX_TOTAL='64',PHRUNNER_MYSQL_POOL_COUNT='0',PHRUNNER_PG_POOL_COUNT='1',
       PHRUNNER_PG_POOL_1_NAME='plainpg',PHRUNNER_PG_POOL_1_MAX='64',PHRUNNER_PG_POOL_1_KEEPALIVE_SECONDS='0',
       PHRUNNER_PG_POOL_1_DSN='host=127.0.0.1 port=15432 dbname=phrunner_ci sslmode=disable connect_timeout=5 user=phrunner_ci password=phrunner-ci-test-only')
    sp.run(['docker','update','--cpuset-cpus='+dbcpu,'tensekai-plain-bench-db'],check=True)
ini=tmp/'bench.ini'
# Equal JIT-off settings for every arm; PGO HTTP runtime unchanged.
ini.write_text('display_errors=0\nlog_errors=1\nvariables_order=GPCS\nrequest_order=GP\nopcache.enable=1\nopcache.enable_cli=1\nopcache.jit=disable\nopcache.jit_buffer_size=0\nopcache.validate_timestamps=1\nopcache.revalidate_freq=0\n')
template=tmp/'template';template.mkdir();(template/'public').mkdir()
(template/'composer.json').write_text(json.dumps({'name':'tensekai/plain-benchmark','require':{'tensekai/adapter-php':'dev-candidate'},
    'repositories':[{'type':'path','url':str(adapter),'options':{'symlink':False,'versions':{'tensekai/adapter-php':'dev-candidate'}}}]}))
sp.run([str(runtime/'php-cli'),'-n',shutil.which('composer'),'--working-dir='+str(template),'install','--no-dev','--no-scripts','--prefer-dist','--no-interaction'],check=True)
assert (template/'vendor/tensekai/adapter-php/src/Php.php').read_bytes()==(adapter/'src/Php.php').read_bytes()
shutil.copy2(template/'composer.lock',out/'composer.lock')
common=r"""<?php
declare(strict_types=1);
use Tensekai\Adapters\Php\Php;
use Tensekai\Adapters\Php\Request;
use Tensekai\Adapters\Php\Response;
require_once dirname(__DIR__).'/vendor/autoload.php';
$bootstrap=static function(){
    $routes=[];for($i=0;$i<256;$i++){$routes['route-'.$i]=['id'=>$i,'label'=>'route-'.$i];}
    return $routes;
};
$handler=static function($app,Request $request):Response{
    if($request->path()==='/probe')return Response::text('ready');
    if($request->path()==='/ping')return Response::text('plain-'.$app['route-127']['id']);
    if($request->path()==='/sql'){
        $pdo=new PDO('pgsql:host=127.0.0.1;port=15432;dbname=phrunner_ci;sslmode=disable','phrunner_ci','phrunner-ci-test-only',[PDO::ATTR_ERRMODE=>PDO::ERRMODE_EXCEPTION,PDO::ATTR_EMULATE_PREPARES=>false,PDO::ATTR_TIMEOUT=>5]);
        try{$value=(int)$pdo->query('SELECT 42 FROM pg_sleep(0.005)')->fetchColumn();return Response::text('sql-'.$value);}
        finally{unset($pdo);}
    }
    return Response::text('not found',404);
};
"""
stock=common+"if(Php::serve($bootstrap,$handler))return;\n"
warm=common+r"""$state=$bootstrap();
while(frankenphp_handle_request(static function()use($state,$handler){
    $response=Response::normalize($handler($state,Request::fromGlobals()));
    http_response_code($response->status);
    foreach($response->headers as [$key,$value]) header($key.': '.$value,false);
    echo $response->body;
})){}
"""
arms=['rc-classic','tensekai-classic','nginx-fpm','apache-classic','franken-classic','tensekai-isekai','franken-worker']
def command(*args):return sp.check_output(args,text=True,stderr=sp.STDOUT,timeout=120).strip()
def request_http(path):
    c=http.client.HTTPConnection('127.0.0.1',18080,timeout=5)
    try:
        c.request('GET',path);r=c.getresponse();return r.status,r.read(),{k.lower():v for k,v in r.getheaders()}
    finally:c.close()
def snapshot(pids):
    ticks=0;rss=pss=0;known=0
    for pid in pids:
        try:
            raw=pathlib.Path('/proc',str(pid),'stat').read_text().rsplit(')',1)[1].split()
            ticks+=int(raw[11])+int(raw[12])
            sm=sp.check_output(['sudo','-n','cat',f'/proc/{pid}/smaps_rollup'],text=True,stderr=sp.DEVNULL,timeout=2)
            rss+=int(re.search(r'^Rss:\s+(\d+)',sm,re.M)[1]);pss+=int(re.search(r'^Pss:\s+(\d+)',sm,re.M)[1]);known+=1
        except (OSError,sp.SubprocessError,TypeError):pass
    assert known,('no accessible memory samples',pids)
    return ticks, rss, pss
def bench(path,expected,duration):
    s=command('taskset','-c',loadcpu,os.environ['DRAINED_HTTP'],'http://127.0.0.1:18080'+path,'GET',expected,'64',str(duration))
    m=re.search(r'BENCH_METRIC (.*)',s);assert m,s
    d={k:int(v) for k,v in [pair.split('=') for pair in m[1].split()]}
    assert d['bad']==0 and d['checked']==d['requests'] and d['requests']>0,s
    return d
def run(arm,rep):
    folder=tmp/f'{arm}-{rep}';folder.mkdir()
    app=folder/'app';shutil.copytree(template,app)
    (app/'public/index.php').write_text(warm if arm=='franken-worker' else stock)
    (app/'Madosho').write_text('isekai=' + ('true' if arm=='tensekai-isekai' else 'false')+'\n')
    is_native=arm in ('rc-classic','tensekai-classic','tensekai-isekai')
    proc=None;log=None;name='tensekai-plain-bench-service';started=False
    def pids():
        if proc:return [proc.pid]
        return [int(x.strip()) for x in command('docker','top',name,'-eo','pid').splitlines()[1:] if x.strip()]
    try:
        if is_native:
            binary=(baseline if arm=='rc-classic' else runtime)/'phrunner'
            cfg=folder/'worker.toml';cfg.write_text(f'[server]\nlisten="127.0.0.1:18080"\nphp_threads={workers}\nmax_inflight=128\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\nentrypoints=["/index.php"]\n')
            log=(folder/'runtime.log').open('w');proc=sp.Popen(['taskset','-c',service,str(binary),'--config',str(cfg)],env=env,stdout=log,stderr=sp.STDOUT)
        else:
            args=['docker','run','-d','--name',name,'--network','host','--cpuset-cpus='+service,'-v',f'{app}:/app:ro','-v',f'{ini}:/usr/local/etc/php/conf.d/zzzz-tensekai.ini:ro']
            if arm in ('nginx-fpm','apache-classic'):
                fpm=folder/'fpm.conf';fpm.write_text(f'[www]\nlisten=127.0.0.1:19000\npm=static\npm.max_children={workers}\npm.max_requests=0\nclear_env=no\ncatch_workers_output=yes\n')
                args+=['-v',f'{fpm}:/usr/local/etc/php-fpm.d/zzzz-benchmark.conf:ro']
                if arm=='nginx-fpm':
                    args+=['-v',f'{root}/benchmark-preflight/docker/nginx.conf:/etc/nginx/nginx.conf:ro','saker-competitive-fpm']
                else:
                    conf=folder/'apache.conf';conf.write_text('Listen 127.0.0.1:18080\n<VirtualHost 127.0.0.1:18080>\nDocumentRoot /app/public\nProxyTimeout 15\n<Directory /app/public>\nAllowOverride None\nRequire all granted\nDirectoryIndex index.php\nFallbackResource /index.php\n</Directory>\n<FilesMatch "\\.php$">\nSetHandler "proxy:fcgi://127.0.0.1:19000"\n</FilesMatch>\n</VirtualHost>\n')
                    args+=['-v',f'{conf}:/etc/apache2/sites-enabled/000-default.conf:ro','saker-competitive-apache']
            else:
                worker=arm=='franken-worker';conf=folder/'Caddyfile'
                conf.write_text('{\n auto_https off\n admin off\n frankenphp {\n num_threads '+str(1 if worker else workers)+'\n max_threads '+str(workers+int(worker))+'\n'+(' worker /app/public/index.php '+str(workers)+'\n' if worker else '')+' }\n}\nhttp://127.0.0.1:18080 {\n root * /app/public\n php_server\n}\n')
                args+=['-v',f'{conf}:/etc/caddy/Caddyfile:ro','saker-competitive-franken']
            command(*args);started=True
        end=time.monotonic()+150
        while time.monotonic()<end:
            if proc:assert proc.poll() is None,(arm,(folder/'runtime.log').read_text()[-4000:])
            try:
                st,b,h=request_http('/probe')
                if st==200 and b==b'ready':break
            except (OSError,http.client.HTTPException):pass
            time.sleep(.2)
        else:raise AssertionError(('not ready',arm))
        assert ('x-tensei-world' in h)==(arm=='tensekai-isekai'),(arm,h)
        path,expected=('/sql','sql-42') if sql else ('/ping','plain-127')
        assert request_http(path)[:2]==(200,expected.encode())
        bench(path,expected,2)
        before=snapshot(pids())
        d=bench(path,expected,5)
        after=snapshot(pids())
        d.update(arm=arm,rep=rep,rps=d['requests']*1000000/d['duration_us'],cpu_us_per_response=(after[0]-before[0])*1000000/os.sysconf('SC_CLK_TCK')/d['requests'],rss_mib=after[1]/1024,pss_mib=after[2]/1024)
        print(json.dumps(d),flush=True)
        return d
    finally:
        if proc:
            if proc.poll() is None:proc.terminate()
            try:proc.wait(timeout=45)
            except sp.TimeoutExpired:proc.kill();proc.wait()
            log.close();shutil.copy2(folder/'runtime.log',out/f'{arm}-{rep}.log')
        if started:
            sp.run(['docker','stop','-t','15',name],capture_output=True,timeout=30)
            logs=sp.run(['docker','logs',name],capture_output=True,text=True)
            (out/f'{arm}-{rep}.log').write_text(logs.stdout+logs.stderr)
            sp.run(['docker','rm','-f',name],check=True,capture_output=True)
        time.sleep(.2)
rows=[]
for rep in range(4):
    for arm in (arms if rep%2==0 else list(reversed(arms))):
        rows.append(run(arm,rep))
        (out/'rows.json').write_text(json.dumps(rows,indent=2))
summary={a:{k:statistics.median(d[k] for d in rows if d['arm']==a) for k in ['rps','p95_us','p99_us','cpu_us_per_response','rss_mib','pss_mib']} for a in arms}
print('TENSEKAI_PHP_MASEKI_BENCHMARK '+json.dumps(summary),flush=True)
(out/'summary.json').write_text(json.dumps({'workload':workload,'service_cpus':service,'load_cpu':loadcpu,'db_cpu':dbcpu,'php_workers':workers,'concurrency':64,'summary':summary},indent=2))
