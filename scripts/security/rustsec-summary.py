#!/usr/bin/env python3
"""Review only known dependency advisories; no exploit execution or network target testing."""
import hashlib,json,pathlib,sys
root=pathlib.Path(sys.argv[1]);reports=sorted(root.glob('*.audit.json'))
assert len(reports)==5,reports
summary=[]
for path in reports:
    data=json.loads(path.read_text())
    vulns=data['vulnerabilities'];items=vulns['list']
    assert isinstance(items,list) and vulns['count']==len(items)
    ids=[]
    for row in items:
        advisory=row['advisory'];package=row['package']
        ids.append({'id':advisory['id'],'crate':package['name'],'version':package['version']})
    warnings={kind:[{'crate':v.get('package',{}).get('name'),'version':v.get('package',{}).get('version'),'id':(v.get('advisory') or {}).get('id')} for v in rows] for kind,rows in data.get('warnings',{}).items()}
    summary.append({'crate_lock':path.name.removesuffix('.audit.json'),'vulnerability_count':len(ids),'advisories':ids,'warnings':warnings})
(root/'rustsec-summary.json').write_text(json.dumps(summary,indent=2)+'\n')
print('TENSEKAI_RUSTSEC_INVENTORY',json.dumps(summary,separators=(',',':')),flush=True)
assert all(x['vulnerability_count']==0 for x in summary),'Known vulnerable dependencies require remediation or explicit documented applicability review before release'
