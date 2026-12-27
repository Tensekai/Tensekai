"""Strict drain telemetry parser. Never accept missing or corrupted records."""
import re
NATIVE=('thread','window','requests','dispatch_ns','reset_ns','samples','sampled_cpu_ns','sampled_minflt','sampled_majflt')
RUST=('owner','thread','window','requests','ingress_ns','queue_ns','native_call_ns','response_ns','canceled')
def _records(text,tag,keys):
    pattern=re.compile(re.escape(tag)+' '+ ' '.join(k+r'=([0-9]+)' for k in keys))
    result=[]
    for line in text.splitlines():
        if tag not in line:continue
        m=pattern.fullmatch(line)
        if m is None:raise ValueError('corrupt '+tag+': '+line[:500])
        result.append(dict(zip(keys,map(int,m.groups()))))
    if not result:raise ValueError('missing '+tag)
    return result
def parse_windows(text,owners,adaptive=False):
    native=_records(text,'TENSEI_NATIVE_WINDOW',NATIVE)
    rust=_records(text,'TENSEI_RUST_WINDOW',RUST)
    def index(rows):
        result={}
        for row in rows:
            key=(row['thread'],row['window'])
            if key in result or not 0<=row['window']<64 or row['requests']<=0:
                raise ValueError('duplicate or invalid window: '+repr(row))
            result[key]=row
        return result
    n,r=index(native),index(rust)
    if n.keys()!=r.keys() or any(n[k]['requests']!=r[k]['requests'] for k in n):
        raise ValueError('native/Rust window coverage mismatch')
    owner_threads={(x['owner'],x['thread']) for x in rust}
    if len(owner_threads)!=owners or {o for o,t in owner_threads}!=set(range(owners)) or len({t for o,t in owner_threads})!=owners:
        raise ValueError('owner/thread coverage mismatch')
    drained=[int(x) for x in re.findall(r'^TENSEI_HTTP_OWNER_DRAINED requests=([0-9]+) ',text,re.M)]
    totals=[sum(x['requests'] for x in native if x['thread']==t) for o,t in owner_threads]
    if sorted(drained)!=sorted(totals):
        raise ValueError('drain/window request counts mismatch')
    phase=[]
    for line in text.splitlines():
        if not line.startswith('TENSEI_PHASE '):continue
        row={}
        for field in line.split()[1:]:
            k,v=field.split('=',1)
            if k in row:raise ValueError('duplicate phase field')
            row[k]=[int(x) for x in v.split(',')] if k.endswith('_hist') else int(v)
        phase.append(row)
    if phase:
        seen=set();counts={}
        for x in phase:
            key=(x['thread'],x['window']);ph=key+(x['phase'],)
            if key not in n or ph in seen or x['world']!=0 or x['owner']!=r[key]['owner'] or x['K'] not in (1,8,32,64,128) or not 0<=x['phase']<x['K'] or not 0<=x['samples']<=x['jobs'] or not 0<=x['verified']<=x['jobs'] or not (0<=x['rearmed']<=x['jobs'] if adaptive and 7<=x['phase']<x['K']-1 else x['rearmed']==(x['jobs'] if x['phase']==x['K']-1 else 0)) or x['gen_last']-x['gen_first']<x['jobs']-1:
                raise ValueError('invalid phase record: '+repr(x))
            for hist in ('dispatch_hist','reset_hist'):
                if len(x[hist])!=24 or min(x[hist])<0 or sum(x[hist])!=x['samples']:raise ValueError('invalid phase histogram')
            seen.add(ph)
            totals=counts.setdefault(key,[0,0]);totals[0]+=x['jobs'];totals[1]+=x['samples']
        if counts!={k:[v['requests'],v['samples']] for k,v in n.items()}:raise ValueError('phase coverage mismatch')
    # The adaptive experiment must reconcile early and total rearm counts
    # with independent owner shutdown records; fixed mode remains strict.
    if adaptive:
        if not phase:raise ValueError('missing adaptive phase telemetry')
        early=[(int(a),int(b)) for a,b in re.findall(r'^TENSEI_Z25_ADAPTIVE enabled=([0-9]+) early_rearms=([0-9]+)$',text,re.M)]
        if len(early)!=owners or any(a!=1 for a,b in early):raise ValueError('missing adaptive owner summary')
        if sum(b for a,b in early)!=sum(x['rearmed'] for x in phase if x['phase']<x['K']-1):raise ValueError('early rearm accounting mismatch')
        rearms=[int(x) for x in re.findall(r'^TENSEI_EPOCH_PROFILE .*?\brearms=([0-9]+) ',text,re.M)]
        if len(rearms)!=owners or sum(rearms)!=sum(x['rearmed'] for x in phase):raise ValueError('total rearm accounting mismatch')
    # Population-weighted phase means; refuse to extrapolate an unsampled stratum.
    weighted={}
    for w in sorted({x['window'] for x in phase}):
        a=[x for x in phase if x['window']==w];groups={}
        for x in a:
            g=groups.setdefault(x['phase'],dict(jobs=0,samples=0,minflt=0,dispatch_ns=0,reset_ns=0,dispatch_cpu_ns=0,reset_cpu_ns=0))
            for k in g:g[k]+=x[k]
        total=sum(g['jobs'] for g in groups.values())
        weighted[w]={k:sum(g['jobs']*g[k]/g['samples'] for g in groups.values())/total if all(g['samples'] for g in groups.values()) else None for k in ('minflt','dispatch_ns','reset_ns','dispatch_cpu_ns','reset_cpu_ns')}
    ingress={}
    for x in _records(text,'TENSEI_INGRESS',('window','accepted','rejected','received','timeout','closed')) if 'TENSEI_INGRESS ' in text else []:
        w=x['window'];rr=[v for v in rust if v['window']==w]
        if w in ingress or x['accepted']!=sum(v['requests'] for v in rr) or x['rejected'] or x['timeout'] or x['closed']:
            raise ValueError('ingress/drain mismatch '+repr(x))
        x['canceled']=sum(v['canceled'] for v in rr)
        if x['received']>x['accepted']-x['canceled']:raise ValueError('invalid delivery counts')
        ingress[w]=x
    if ingress and set(ingress)!={x['window'] for x in rust}:raise ValueError('missing ingress window')
    return dict(native=native,rust=rust,phase=phase,phase_weighted=weighted,ingress=ingress)
if __name__=='__main__':
    def record(tag,keys,values):
        return tag+' '+' '.join(f'{k}={v}' for k,v in zip(keys,values))
    lines=[]
    for owner in range(4):
        thread=100+owner
        lines.append(record('TENSEI_RUST_WINDOW',RUST,(owner,thread,0,10,20,30,40,50,0)))
        lines.append(record('TENSEI_NATIVE_WINDOW',NATIVE,(thread,0,10,20,30,1,5,0,0)))
        lines.append('TENSEI_HTTP_OWNER_DRAINED requests=10 dispatch_mean_us=1.0 reset_mean_us=1.0')
    good='\n'.join(lines)
    assert len(parse_windows(good,4)['native'])==4
    for bad in (good.replace('canceled=0','canceled=0TENSEI_HTTP_PROFILE',1),
                good.replace('requests=10','requests=11',1),
                '\n'.join(lines[1:]),good+'\n'+lines[0]):
        try:parse_windows(bad,4)
        except ValueError:pass
        else:raise AssertionError('accepted corrupt or incomplete telemetry')
    print('TENSEI_WINDOW_PARSER_SELFTEST_OK')
