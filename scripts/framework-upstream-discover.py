#!/usr/bin/env python3
"""Select exact stable framework releases from official Packagist metadata.
A discovered version is not a qualification or a publication instruction."""
import argparse,datetime as dt,json,pathlib,re,sys,urllib.request
PACKAGES={'laravel':'laravel/framework','symfony':'symfony/framework-bundle'}
VERSION=re.compile(r'^v?(\d+)\.(\d+)\.(\d+)$')
def version(value):
    m=VERSION.fullmatch(value)
    return tuple(map(int,m.groups())) if m else None
def series(framework,value):
    return '.'.join(map(str,value[:1 if framework=='laravel' else 2]))
def timestamp(value):
    parsed=dt.datetime.fromisoformat(value.replace('Z','+00:00'))
    if parsed.tzinfo is None:raise ValueError('timestamp has no timezone')
    return parsed
def extract(framework,payload):
    package=payload['package']
    assert package['name']==PACKAGES[framework],package['name']
    releases={}
    for key,row in package['versions'].items():
        v=version(row.get('version',key))
        if not v:continue
        # Exact stable releases only; aliases, RCs, branches, beta and dev are excluded.
        req=row.get('require',{})
        reference=(row.get('source') or {}).get('reference')
        digest=(row.get('dist') or {}).get('reference')
        if not isinstance(req,dict) or not req.get('php') or not reference or not digest:continue
        if not re.fullmatch(r'[a-f0-9]{40}',reference) or not re.fullmatch(r'[a-f0-9]{40}',digest):continue
        normalized='.'.join(map(str,v))
        releases[normalized]={'version':normalized,'series':series(framework,v),'php_constraint':req['php'],'source_reference':reference,'dist_reference':digest,'released_at':row['time']}
    return releases
def discover(framework,state,releases,requested=None):
    assert state['framework']==framework
    cutoff=timestamp(state['watch_since'])
    floors={k:version(v) for k,v in state['series_floor'].items()}
    minimum=tuple(state['minimum'])
    verified=set(state.get('verified',[]))
    out=[]
    for name,row in releases.items():
        v=version(name);s=row['series']
        if v<minimum:continue
        if requested:
            if name!=requested:continue
        else:
            if name in verified:continue
            # Known series: detect all later releases even if published in a burst.
            # Unknown series: consider a stable release published since watch began.
            if s in floors:
                if v<=floors[s]:continue
            elif timestamp(row['released_at'])<cutoff:continue
        same=[(version(x),x) for x,r in releases.items() if r['series']==s and version(x)<v]
        # A known verified floor is the default comparison. Never pretend a
        # prior unqualified patch is a verified baseline.
        baseline=state['series_floor'].get(s)
        if baseline and (version(baseline)>=v or baseline not in releases):baseline=None
        out.append({**row,'baseline':baseline,'new_series':s not in floors,'prior_release':max(same)[1] if same else None})
    return sorted(out,key=lambda x:version(x['version']))
def main():
    p=argparse.ArgumentParser()
    p.add_argument('framework',choices=PACKAGES)
    p.add_argument('state',type=pathlib.Path)
    p.add_argument('--metadata-file',type=pathlib.Path)
    p.add_argument('--requested')
    p.add_argument('--output',type=pathlib.Path,required=True)
    a=p.parse_args()
    state=json.loads(a.state.read_text())
    if a.requested and not re.fullmatch(r'\d+\.\d+\.\d+',a.requested):raise SystemExit('Requested version must be exact stable x.y.z')
    if a.metadata_file:
        payload=json.loads(a.metadata_file.read_text())
    else:
        url='https://packagist.org/packages/'+PACKAGES[a.framework]+'.json'
        req=urllib.request.Request(url,headers={'Accept':'application/json','User-Agent':'Tensekai-framework-qualification/1.0'})
        with urllib.request.urlopen(req,timeout=45) as response:payload=json.load(response)
    releases=extract(a.framework,payload)
    assert releases,'No valid stable releases from registry; do not update compatibility'
    pending=discover(a.framework,state,releases,a.requested)
    if a.requested and not pending:raise SystemExit('Requested stable version not found or outside supported search range')
    result={'framework':a.framework,'metadata_source':'Packagist','pending':pending,'count':len(pending)}
    a.output.write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps(result,indent=2))
if __name__=='__main__':main()
