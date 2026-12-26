#!/usr/bin/env python3
"""Matched HTTP process topology and independent crash recovery on the real master."""
import http.client,json,os,pathlib,re,shutil,signal,socket,statistics,subprocess,sys,tempfile,time
ROOT=pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'experiments/isekai-memory'))
from service_metrics import snapshot,delta
binary,master,client,out=map(lambda x:pathlib.Path(x).resolve(),sys.argv[1:5])
assert os.geteuid()==0
out.mkdir(parents=True,exist_ok=True)
uid=gid=23591
parent=pathlib.Path('/sys/fs/cgroup')/f'tensekai-pool-{os.getpid()}'
parent.mkdir()
(parent/'cgroup.subtree_control').write_text('+cpu +memory +pids')
rows=[]
try:
    with tempfile.TemporaryDirectory(prefix='tensekai-http-pool-',dir='/var/lib') as tmp:
        base=pathlib.Path(tmp);base.chmod(0o755)
        for src,name in ((binary,'phrunner'),(master,'master')):
            shutil.copy2(src,base/name);(base/name).chmod(0o755)
        app=base/'app';(app/'public').mkdir(parents=True)
        (app/'public/index.php').write_text('<?php header("Content-Type: application/json"); echo json_encode(isset($_GET["pid"])?["pid"=>getmypid()]:["ok"=>true], JSON_THROW_ON_ERROR);')
        (app/'public/other.php').write_text('<?php echo json_encode(["pid"=>getmypid()]);')
        for path in [app,*app.rglob('*')]:
            os.chown(path,0,gid);path.chmod(0o750 if path.is_dir() else 0o640)
        ini=base/'php.ini';ini.write_text('max_execution_time=0\nmax_input_time=-1\nopcache.enable=1\nopcache.enable_cli=1\nopcache.jit=tracing\nopcache.jit_buffer_size=64M\nrealpath_cache_size=4M\n')
        ini.chmod(0o644)
        topologies=[(1,4),(2,4),(4,4)]
        # Fixed CPU and admission budgets on the same runner. This measures oversubscription, not 16-core scaling.
        cpu_millis=min(4000,1000*len(os.sched_getaffinity(0)))
        print("POOL_SCALE_CPU_BUDGET",cpu_millis,"runner_cpus",sorted(os.sched_getaffinity(0)),flush=True)
        # Same aggregate admission budget at every topology. C256 must not
        # run exactly at the admission boundary; keep bounded headroom for
        # retiring responses, and still require zero failed requests.
        admission_total=512
        for rep in range(2):
            for count,threads in (topologies if rep%2==0 else topologies[::-1]):
                with socket.socket() as sock:sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
                worker=base/'worker.toml'
                worker.write_text(f'[server]\nlisten="127.0.0.1:{port}"\nphp_threads={threads}\nmax_inflight={admission_total//count}\nhosts=["127.0.0.1"]\n[application]\nroot="{app}"\n[php]\nini="{ini}"\nentrypoints=["/index.php","/other.php"]\n')
                os.chown(worker,0,gid);worker.chmod(0o640)
                config=base/'master.toml'
                config.write_text(f'listen="127.0.0.1:{port}"\nisolate_users=true\nrestart_workers=true\ncgroup_parent="{parent}"\n[[sites]]\nhosts=["127.0.0.1"]\nruntime="{base}/phrunner"\nconfig="{worker}"\nuid={uid}\ngid={gid}\nhttp_processes={count}\n[sites.limits]\ncpu_millis={cpu_millis}\nmemory_mib=4096\npids_max=256\n')
                config.chmod(0o600)
                log=out/f'{rep}-{count}x{threads}.log'
                with log.open('w') as stream:
                    proc=subprocess.Popen([str(base/'master'),'--config',str(config)],stdout=stream,stderr=subprocess.STDOUT)
                    try:
                        def wait(pred):
                            deadline=time.monotonic()+90
                            while not pred():
                                assert proc.poll() is None and time.monotonic()<deadline,log.read_text()[-8000:]
                                time.sleep(.05)
                        wait(lambda:'PHRUNNER_MASTER_WORKERS_READY' in log.read_text())
                        def call(path):
                            c=http.client.HTTPConnection('127.0.0.1',port,timeout=5)
                            try:
                                c.request('GET',path,headers={'Connection':'close'})
                                r=c.getresponse();body=r.read();assert r.status==200,(path,r.status,body,log.read_text()[-8000:])
                                return json.loads(body)
                            finally:c.close()
                        pids={call('/?pid=1')['pid'] for _ in range(4*count)}
                        assert len(pids)==count,pids
                        assert {call('/other.php')['pid'] for _ in range(4*count)}==pids
                        for c in (64,128,256):
                            before=snapshot(proc.pid)
                            raw=subprocess.check_output([str(client),f'http://127.0.0.1:{port}/','GET','{"ok":true}',str(c),'5'],text=True,timeout=45)
                            m=re.search(r'BENCH_METRIC requests=(\d+) checked=(\d+) bad=(\d+) duration_us=(\d+) p50_us=(\d+) p95_us=(\d+) p99_us=(\d+)',raw)
                            assert m,raw
                            n,checked,bad,d,_,p95,p99=map(int,m.groups());assert n==checked and n>0,(count,threads,c,raw)
                            row=dict(repeat=rep,processes=count,threads=threads,admission_total=admission_total,c=c,rps=n*1e6/d,p95_ms=p95/1000,p99_ms=p99/1000,errors=bad)
                            row.update(delta(before,snapshot(proc.pid),n));row['cpu_millis']=cpu_millis;rows.append(row)
                            print('CLASSIC_POOL_SCALE_SAMPLE',json.dumps(row),flush=True)
                            (out/'samples.json').write_text(json.dumps(rows,indent=2))
                    finally:
                        if proc.poll() is None:proc.send_signal(signal.SIGTERM)
                        proc.wait(timeout=60)
                        assert proc.returncode==0,log.read_text()[-6000:]
    summary=[]
    for count,threads in topologies:
        for c in (64,128,256):
            group=[r for r in rows if (r['processes'],r['threads'],r['c'])==(count,threads,c)]
            assert len(group)==2
            summary.append(dict(processes=count,threads=threads,c=c,**{k:statistics.median(r[k] for r in group) for k in ('rps','p95_ms','p99_ms','cpu_us_per_response','rss_kib','pss_kib')},errors=sum(r['errors'] for r in group),min_rps=min(r['rps'] for r in group),max_rps=max(r['rps'] for r in group)))
    (out/'summary.json').write_text(json.dumps(summary,indent=2))
    print('CLASSIC_POOL_SCALE_SUMMARY',json.dumps(summary),flush=True)
    assert all(r['errors']==0 for r in rows),'At least one topology produced HTTP errors; see all recorded results.'
finally:
    parent.rmdir()
