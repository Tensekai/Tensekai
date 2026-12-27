#!/usr/bin/env python3
"""Record only complete, published-runtime qualification evidence in a no-dependency-execution job."""
import argparse,json,pathlib,re
BEGIN='<!-- BEGIN TENSEKAI UPSTREAM COMPATIBILITY -->'
END='<!-- END TENSEKAI UPSTREAM COMPATIBILITY -->'
def load(p):return json.loads(p.read_text())
def minor(v):return '.'.join(v.split('.')[:2])
def render(readme,records):
    lines=[BEGIN,'','## Automatically verified upstream releases','','Exact versions, tested PHP patches and immutable runtime tags. Previous verified entries remain historical evidence; upstream maintenance is independent.','','| Framework | Tested PHP | Runtime releases | Evidence |','|---|---|---|---|']
    for version,record in sorted(records.items(),key=lambda x:tuple(map(int,x[0].split('.')))):
        php=', '.join(row['php'] for row in record['runtime_evidence'])
        tags=', '.join(row['runtime_tag'] for row in record['runtime_evidence'])
        lines.append(f"| {version} | {php} | {tags} | [Qualification]({record['run_url']}) |")
    lines.extend(['',END])
    section='\n'.join(lines)+'\n'
    if BEGIN in readme or END in readme:
        assert readme.count(BEGIN)==1 and readme.count(END)==1 and readme.index(BEGIN)<readme.index(END)
        a,b=readme.index(BEGIN),readme.index(END)+len(END)
        return readme[:a]+section.rstrip('\n')+readme[b:]
    return readme.rstrip()+'\n\n'+section
def expected_manifest(manifest,framework,series,candidate,new_series):
    m=json.loads(json.dumps(manifest))
    if new_series:
        if framework=='laravel':m['require']['laravel/framework']+=' || ^'+candidate
        else:
            m['require']['symfony/framework-bundle']+=' || ~'+series+'.0'
            m['require']['symfony/http-foundation']+=' || ~'+series+'.0'
            m['require-dev']['symfony/console']+=' || ~'+series+'.0'
    return m
def record(plan,state,manifest,readme,artifacts,adapter_sha,run_url,result):
    assert plan['found'] and state['framework']==plan['framework']
    assert re.fullmatch(r'[0-9a-f]{40}',adapter_sha)
    assert re.fullmatch(r'https://github\.com/Tensekai/adapter-(laravel|symfony)/actions/runs/\d+',run_url)
    assert '/adapter-'+state['framework']+'/' in run_url
    fp=plan['fingerprint'];assert re.fullmatch(r'[0-9a-f]{64}',fp)
    assert fp not in state.get('attempts',{}),'Qualification already recorded'
    version=plan['candidate'];series=plan['series'];assert re.fullmatch(r'\d+\.\d+\.\d+',version)
    assert re.fullmatch(r'\d+(?:\.\d+)?',series) and version.startswith(series+'.')
    state=json.loads(json.dumps(state));attempts=state.setdefault('attempts',{})
    if result=='failure':
        attempts[fp]={'result':'failed','candidate':version,'run_url':run_url,'adapter':adapter_sha}
        return state,manifest,readme
    assert result=='success' and plan['matrix']
    evidence=[];proposed=[];seen=set()
    for expected in plan['matrix']:
        php=expected['php_version'];assert php not in seen and re.fullmatch(r'\d+\.\d+\.\d+',php);seen.add(php)
        folder=artifacts/f"framework-upstream-{state['framework']}-{php}-{version}"
        p=load(folder/'qualified.json')
        assert p['passed'] is True and p['published_runtime'] is True, 'Unpublished or incomplete runtime evidence'
        assert p['adapter']==adapter_sha and p['harness']==plan['harness_sha']
        assert p['framework']==state['framework'] and p['series']==series and p['candidate']==version and p['php']==php
        for key in ('baseline','runtime_tag','source_reference','dist_reference'):assert p[key]==expected[key],key
        assert re.fullmatch(r'[0-9a-f]{40}',p['core'])
        gate=load(folder/'framework-version-gate.json')
        assert gate['passed'] is True and gate['candidate']==version and gate['baseline']==expected['baseline'] and gate['php']==php and gate['core']==p['core']
        assert len(gate['cases'])==4 and all(c['passed'] is True for c in gate['cases'])
        native=load(folder/'native'/'summary.json')
        assert native['errors']==0 and sorted(native['modes'])==['classic','isekai'] and native['php']==php and native['framework_version']==version
        proposed.append(load(folder/'proposed-composer.json'))
        evidence.append({k:p[k] for k in ('php','runtime_tag','core','baseline','source_reference','dist_reference')})
    flag=plan['matrix'][0]['new_series'];assert all(x['new_series']==flag for x in plan['matrix'])
    exact=expected_manifest(manifest,state['framework'],series,version,flag)
    assert all(m==exact for m in proposed),'Proposed constraints differ across runners or from candidate'
    attempts[fp]={'result':'passed','candidate':version,'run_url':run_url,'adapter':adapter_sha}
    records=state.setdefault('verified_records',{})
    records[version]={'series':series,'adapter':adapter_sha,'harness':plan['harness_sha'],'runtime_evidence':evidence,'run_url':run_url}
    if version not in state.setdefault('verified',[]):state['verified'].append(version)
    prev=state['series_floor'].get(series)
    if not prev or tuple(map(int,version.split('.')))>tuple(map(int,prev.split('.'))):
        state['series_floor'][series]=version
        state['verified_series'][series]=sorted(set(minor(x['php']) for x in evidence),key=lambda v:tuple(map(int,v.split('.'))))
    return state,exact,render(readme,records)
def main():
    parser=argparse.ArgumentParser()
    for key in ('plan','state','manifest','readme','artifacts'):parser.add_argument(key,type=pathlib.Path)
    parser.add_argument('adapter_sha');parser.add_argument('run_url');parser.add_argument('result',choices=('success','failure'))
    a=parser.parse_args();manifest=load(a.manifest);readme=a.readme.read_text()
    state,new_manifest,new_readme=record(load(a.plan),load(a.state),manifest,readme,a.artifacts,a.adapter_sha,a.run_url,a.result)
    a.state.write_text(json.dumps(state,indent=2)+'\n')
    if new_manifest!=manifest:a.manifest.write_text(json.dumps(new_manifest,indent=2)+'\n')
    if new_readme!=readme:a.readme.write_text(new_readme)
    print('FRAMEWORK_UPSTREAM_RECORDED',a.result)
if __name__=='__main__':main()
