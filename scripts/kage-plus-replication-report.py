#!/usr/bin/env python3
"""Predeclared three-block replication; never discard the failed first block."""
import json,pathlib,statistics,sys
root,out=map(pathlib.Path,sys.argv[1:]);out.mkdir(parents=True,exist_ok=True)
blocks={}
for name in ('original','replication-a','replication-b'):
    p=root/name
    summaries=list(p.rglob('kage-plus-summary.json'));samples=list(p.rglob('kage-plus-samples.json'))
    assert len(summaries)==len(samples)==1,name
    summary=json.loads(summaries[0].read_text());rows=json.loads(samples[0].read_text())
    assert summary['framework']=='laravel' and summary['php']=='8.5.14' and summary['worlds']==128 and summary['repetitions']==5 and len(rows)==15
    for row in rows:
        assert row['worlds']==128 and all(c['bad']==0 and c['requests']==c['checked'] and c['requests']>0 for c in row['cases'])
    found=next(a for a in summary['summary'] if a['arm']=='kage-plus')
    blocks[name]={'summary':found,'rows':rows}
report={'method':'two independent fixed replications plus original failed block; require both replications and median of all 15 paired ratios','blocks':{k:v['summary'] for k,v in blocks.items()},'pooled':[]}
for route in ('/probe?bench=1','/db/user'):
    combined=[]
    for b in blocks.values():
        for rep in range(5):
            a=next(c for r in b['rows'] if r['arm']=='kage-plus' and r['repetition']==rep for c in r['cases'] if c['route']==route)
            f=next(c for r in b['rows'] if r['arm']=='frozen' and r['repetition']==rep for c in r['cases'] if c['route']==route)
            combined.append({'rps_ratio':a['rps']/f['rps'],'p99_ratio':a['p99_us']/f['p99_us'],'pss_ratio':a['memory']['pss_kib']/f['memory']['pss_kib']})
    pooled={k:statistics.median(r[k] for r in combined) for k in combined[0]}
    report['pooled'].append({'route':route,**pooled,'pairs':combined})
report['passes']=all(blocks[k]['summary']['within_performance_budget'] and all(c['pss_ratio']<.8 for c in blocks[k]['summary']['cases']) for k in ('replication-a','replication-b')) and all(c['rps_ratio']>=.99 and c['p99_ratio']<=1.10 and c['pss_ratio']<.8 for c in report['pooled'])
(out/'report.json').write_text(json.dumps(report,indent=2));print(json.dumps(report,indent=2))
assert report['passes'],'replication did not establish cumulative budget'
