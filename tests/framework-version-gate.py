#!/usr/bin/env python3
"""Gate a framework-version change with exact lock identity and paired workload evidence."""
import json,pathlib,sys
root=pathlib.Path(sys.argv[1]); baseline,candidate=sys.argv[2:4]
report=json.loads((root/'framework-series-matched.json').read_text())
rows={(r['series'],r['route']):r for r in report['summary']}
samples=json.loads((root/'samples.json').read_text())
assert baseline!=candidate and len(rows)==4
repetitions=report.get('repetitions',3)
assert repetitions in (3,5)
assert len(samples)==8*repetitions and all(s['requests']>0 and s['checked']==s['requests'] and s['bad']==0 for s in samples)
for version in (baseline,candidate):
    assert (root/version/'framework-version.txt').read_text().strip()==version
    assert len([s for s in samples if s['series']==version])==4*repetitions
out=[]
for route in ('/probe?bench=1','/db/user'):
    a,b=rows[baseline,route],rows[candidate,route]
    for mode in ('classic','isekai'):
        ratio=b[mode]['rps']/a[mode]['rps']
        tail=b[mode]['p99_us']/a[mode]['p99_us']
        # Review substantial end-to-end regressions even if framework rather
        # than adapter is responsible. Never silently advertise compatibility.
        out.append(dict(route=route,mode=mode,rps_ratio=ratio,p99_ratio=tail,passed=ratio>=.90 and tail<=1.20))
result=dict(framework=report['framework'],php=report['php'],core=report['core'],baseline=baseline,candidate=candidate,thresholds={'rps_ratio_min':.90,'p99_ratio_max':1.20},cases=out,passed=all(x['passed'] for x in out))
(root/'framework-version-gate.json').write_text(json.dumps(result,indent=2)+'\n')
print('FRAMEWORK_VERSION_GATE',json.dumps(result),flush=True)
if not result['passed']:sys.exit('Framework performance changed materially; manual review required')
