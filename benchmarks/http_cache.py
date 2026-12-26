#!/usr/bin/env python3
"""Matched cache on/off, warm hits, auth bypass, mixed and unique keys.
Run only on a disposable benchmark runner. Same binary, PHP ini, fixture,
worker count, concurrency, request headers and DB for every paired sample."""
import json,os,pathlib,re,signal,sqlite3,statistics,subprocess,tempfile,time,http.client
ROOT=pathlib.Path(__file__).resolve().parents[1]
OUT=ROOT/'benchmark-results'/'http-cache';OUT.mkdir(parents=True,exist_ok=True)
PORT=18161
CASES=('cheap','search','auth','mixed','unique','nocache')
ARMS=(('baseline','off'),('optimized','on'),('baseline','on'),('optimized','off'))
BINARIES={'baseline':ROOT/'target/cache-baseline/phrunner','optimized':ROOT/'target/release/phrunner'}
COUNTS={16:(1,25,100),32:(25,100)}
rows=[]
def proc(pid):
    s=(pathlib.Path('/proc')/str(pid)/'stat').read_text().rsplit(')',1)[1].split()
    return int(s[11])+int(s[12]),int(s[21])*os.sysconf('SC_PAGE_SIZE')/1048576
def get(path,headers=None):
    c=http.client.HTTPConnection('127.0.0.1',PORT,timeout=5)
    try:
        c.request('GET',path,headers=headers or {})
        r=c.getresponse();data=r.read()
        assert r.status==200,(r.status,data)
        return json.loads(data),r.getheader('Age')
    finally:c.close()
def ready(p):
    for _ in range(100):
        if p.poll() is not None:raise RuntimeError('server exited')
        try:
            assert get('/bench/cheap')[0]=={'ok':True}
            return
        except (OSError,http.client.HTTPException):time.sleep(.1)
    raise RuntimeError('readiness timeout')
def load(case,c,duration,tag,pid):
    env=dict(os.environ,SAKER_BENCH_CASE=case,SAKER_BENCH_NONCE=tag)
    cmd=['wrk','-t'+str(min(c,4)),'-c'+str(c),'-d'+str(duration)+'s','--latency','-s',str(ROOT/'benchmarks/http_cache.lua'),f'http://127.0.0.1:{PORT}']
    ticks,rss_before=proc(pid);start=time.monotonic()
    output=subprocess.run(cmd,env=env,capture_output=True,text=True,check=True).stdout
    elapsed=time.monotonic()-start;after,rss=proc(pid)
    (OUT/(tag+'.txt')).write_text(output)
    if re.search(r'Socket errors:|Non-2xx or 3xx responses: [1-9]',output):raise RuntimeError(output)
    r=re.search(r'Requests/sec:\s*([\d.]+)',output)
    q=re.search(r'CACHE_METRIC requests=(\d+) observed=(\d+) hits=(\d+) bad=(\d+) p50_us=([\d.]+) p95_us=([\d.]+) p99_us=([\d.]+)',output)
    assert r and q and int(q[2])>0 and int(q[4])==0,output
    n,h=int(q[2]),int(q[3]);assert n==int(q[1]) and 0<=h<=n,output
    return dict(rps=float(r[1]),requests=n,hits=h,hit_pct=100*h/n,p50_us=float(q[5]),p95_us=float(q[6]),p99_us=float(q[7]),cpu_cores=(after-ticks)/os.sysconf('SC_CLK_TCK')/elapsed,rss_mib_end=rss,rss_mib_before=rss_before)
with tempfile.TemporaryDirectory(prefix='saker-cache-bench-') as td:
    base=pathlib.Path(td);app=base/'app';public=app/'public';public.mkdir(parents=True)
    db=sqlite3.connect(app/'data.sqlite')
    db.executescript('CREATE TABLE authors(id INTEGER PRIMARY KEY,name TEXT);CREATE TABLE posts(id INTEGER PRIMARY KEY,author INTEGER,title TEXT);CREATE INDEX post_author ON posts(author,id);')
    db.executemany('INSERT INTO authors VALUES (?,?)',[(i,'author-'+str(i)) for i in range(1,101)])
    db.executemany('INSERT INTO posts VALUES (?,?,?)',[(i,1+i%100,'title-'+str(i)) for i in range(1,10001)])
    db.commit();db.close()
    (public/'index.php').write_text('''<?php
header("Cache-Control: public, s-maxage=3600");
header("Content-Type: application/json");
if (parse_url($_SERVER["REQUEST_URI"],PHP_URL_PATH)==="/bench/cheap") {echo '{"ok":true}';return;}
$db=new PDO("sqlite:".dirname(__DIR__)."/data.sqlite");
$s=$db->prepare("SELECT posts.id,posts.title,authors.name FROM posts JOIN authors ON authors.id=posts.author WHERE posts.author=? ORDER BY posts.id LIMIT 25");
$s->execute([42]);
echo json_encode(["ok"=>true,"items"=>$s->fetchAll(PDO::FETCH_ASSOC)]);
''')
    cfg=base/'worker.toml';rules=app/'Madosho.rules'
    for workers,concurrencies in COUNTS.items():
        for pass_number,order in enumerate((ARMS,tuple(reversed(ARMS))),1):
            for version,mode in order:
                # Keep policy snapshot nonempty in both arms and match routing rules.
                rules.write_text('Authorization On\nCache '+('On' if mode=='on' else 'Off')+'\nCache Prefix /bench TTL=3600\nNoCache Exact /bench/excluded\nDeny ^/never$\n')
                cfg.write_text(f'[server]\nlisten="127.0.0.1:{PORT}"\nphp_threads={workers}\nmax_inflight=256\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ROOT/"php.ini"))}\n')
                tag=f'w{workers}-p{pass_number}-{version}-{mode}'
                with (OUT/(tag+'-server.log')).open('wb') as log:
                    p=subprocess.Popen([str(BINARIES[version]),'--config',str(cfg)],cwd=ROOT,stdout=log,stderr=subprocess.STDOUT)
                    try:
                        ready(p)
                        a,_=get('/bench/search');b,age=get('/bench/search')
                        assert a==b and len(a['items'])==25 and a['items'][0]['name']=='author-42',a
                        assert (age is not None)==(mode=='on'),(mode,age)
                        for c in concurrencies:
                            for case in CASES:
                                prefix=f'{tag}-c{c}-{case}'
                                load(case,c,1,prefix+'-warm',p.pid)
                                result=load(case,c,4,prefix,p.pid)
                                h=result['hit_pct']
                                if mode=='off' or case in ('auth','nocache'):assert h==0,(prefix,result)
                                elif case in ('cheap','search'):assert h>=99,(prefix,result)
                                elif case=='mixed':assert 85<=h<=95,(prefix,result)
                                elif case=='unique':assert h<1,(prefix,result)
                                result.update(workers=workers,pass_number=pass_number,version=version,mode=mode,c=c,case=case)
                                rows.append(result)
                                (OUT/'samples.json').write_text(json.dumps(rows,indent=2))
                                print('CACHE_SAMPLE '+json.dumps(result),flush=True)
                    finally:
                        if p.poll() is None:p.send_signal(signal.SIGTERM)
                        try:p.wait(timeout=20)
                        except subprocess.TimeoutExpired:p.kill();p.wait()
                    assert p.returncode==0,tag
assert len(rows)==240,len(rows)
lines=['# Matched cache optimization benchmark','','Two versions of the same runtime, baseline 2c4d876503c4385f3de2cec4a74162c2519c9138 and optimized current commit, built with identical SDK and release profile. Same runner, SQLite read-only fixture (10,000 posts, indexed join, 25 records), classic PHP, HTTP/1.1, four-second measures, one-second warmups, opposite-order passes. Age headers count hits; status/body markers verified. NoCache excludes a unique-URL workload with identical database work to unique. CPU/RSS are worker only.','','| PHP threads | C | Case | Base OFF RPS | Opt OFF RPS | Base ON RPS | Opt ON RPS | Opt/Base ON | Opt ON/OFF | Opt hit % | Base ON p95 ms | Opt ON p95 ms | Base ON p99 ms | Opt ON p99 ms | Base ON CPU | Opt ON CPU | Base ON RSS MiB | Opt ON RSS MiB |','|---:|---:|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
for w,cs in COUNTS.items():
    for c in cs:
        for case in CASES:
            arms=(('baseline','off'),('optimized','off'),('baseline','on'),('optimized','on'))
            groups=[[s for s in rows if (s['workers'],s['c'],s['case'],s['version'],s['mode'])==(w,c,case,v,m)] for v,m in arms]
            assert all(len(g)==2 for g in groups)
            def med(i,k):return statistics.median(s[k] for s in groups[i])
            a,b,d,e=[med(i,'rps') for i in range(4)]
            vals=[str(w),str(c),case,f'{a:.2f}',f'{b:.2f}',f'{d:.2f}',f'{e:.2f}',f'{e/d:.3f}x',f'{e/b:.3f}x',f'{med(3,"hit_pct"):.2f}']
            for k in ('p95_us','p99_us','cpu_cores','rss_mib_end'):
                scale=1000 if k.endswith('_us') else 1
                vals.extend(f'{med(i,k)/scale:.3f}' for i in (2,3))
            lines.append('| '+' | '.join(vals)+' |')
report='\n'.join(lines)+'\n'
(OUT/'report.md').write_text(report)
print(report,flush=True)
print('PHRUNNER_HTTP_CACHE_OPTIMIZATION_BENCH_OK samples='+str(len(rows)),flush=True)
