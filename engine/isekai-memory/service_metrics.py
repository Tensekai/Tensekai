"""Service-tree CPU/fault/PSS snapshots; includes reaped child usage.

Only for controlled benchmark processes; not an atomic cgroup sample.
A changed process tree is recorded, and negative deltas are rejected.
"""
import os,pathlib
def snapshot(root):
    records={}
    for p in pathlib.Path('/proc').iterdir():
        if not p.name.isdigit():continue
        try:s=(p/'stat').read_text().rsplit(')',1)[1].split()
        except (FileNotFoundError,ProcessLookupError,PermissionError):continue
        records[int(p.name)]=(int(s[1]),s)
    if root not in records:raise RuntimeError('service disappeared')
    ids={root}
    while True:
        new=ids|{pid for pid,(ppid,s) in records.items() if ppid in ids}
        if new==ids:break
        ids=new
    cpu=minor=major=rss=pss=0
    switches={}
    for pid in ids:
        _,s=records[pid]
        cpu+=sum(map(int,s[11:15]))
        minor+=int(s[7])+int(s[8]);major+=int(s[9])+int(s[10])
        for line in pathlib.Path(f'/proc/{pid}/smaps_rollup').read_text().splitlines():
            if line.startswith('Rss:'):rss+=int(line.split()[1])
            if line.startswith('Pss:'):pss+=int(line.split()[1])
        if os.getenv('SQL_REACTOR_SWEEP')=='1':
            for task in pathlib.Path(f'/proc/{pid}/task').iterdir():
                try:
                    lines=(task/'status').read_text().splitlines()
                    switches[f"{pid}:{task.name}"]=sum(int(line.split()[1]) for line in lines if line.startswith(('voluntary_ctxt_switches:','nonvoluntary_ctxt_switches:')))
                except (FileNotFoundError,ProcessLookupError,PermissionError):continue
    return dict(task_switches=switches,cpu_ticks=cpu,minor=minor,major=major,rss_kib=rss,pss_kib=pss,pids=sorted(ids))
def delta(a,b,n):
    assert n>0
    cpu=b['cpu_ticks']-a['cpu_ticks'];minor=b['minor']-a['minor'];major=b['major']-a['major']
    assert min(cpu,minor,major)>=0,(a,b)
    return dict(cpu_us_per_response=cpu*1e6/os.sysconf('SC_CLK_TCK')/n,minor_faults=minor,major_faults=major,rss_kib=b['rss_kib'],pss_kib=b['pss_kib'],service_pids_before=a['pids'],service_pids_after=b['pids'])
