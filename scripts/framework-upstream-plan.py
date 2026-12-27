#!/usr/bin/env python3
"""Build the complete eligibility matrix; a missing release/baseline blocks auto qualification."""
import argparse,hashlib,json,pathlib,re,subprocess,sys
VERSION=re.compile(r'^\d+\.\d+\.\d+$')
TAG=re.compile(r'^runtime-php-(\d+\.\d+\.\d+)(?:-core-[0-9][0-9A-Za-z.-]*)?$')
def vt(value):return tuple(map(int,value.split('.')))
def semver(autoload,constraint,version):
    # Composer's real Semver implementation; no hand-written approximation
    # of PHP version constraints, no ignored platform requirements.
    code=r"require $argv[1]; exit(\Composer\Semver\Semver::satisfies($argv[2],$argv[3]) ? 0 : 1);"
    p=subprocess.run(['php','-r',code,str(autoload),version,constraint],check=False)
    if p.returncode not in (0,1):raise RuntimeError('Composer Semver evaluation failed')
    return p.returncode==0
def make_plan(discovery,state,policy,autoload,code_fingerprint,harness_sha):
    framework=discovery['framework'];assert framework==state['framework']
    assert re.fullmatch(r'[0-9a-f]{64}',code_fingerprint) and re.fullmatch(r'[0-9a-f]{40}',harness_sha)
    considered=[];blocked=[]
    for candidate in discovery['pending']:
        version=candidate['version'];assert VERSION.fullmatch(version)
        assert re.fullmatch(r'[0-9a-f]{40}',candidate['source_reference']) and re.fullmatch(r'[0-9a-f]{40}',candidate['dist_reference'])
        matrix=[];missing=[]
        for minor,desired in state['runtime_versions'].items():
            assert VERSION.fullmatch(desired) and desired.startswith(minor+'.')
            tag=policy['minors'].get(minor,{}).get('baseline_tag')
            effective=desired
            if tag:
                m=TAG.fullmatch(tag)
                assert m and m.group(1).startswith(minor+'.'),(minor,tag)
                effective=m.group(1)
                assert vt(effective)>=vt(desired),(minor,tag,desired)
            if not semver(autoload,candidate['php_constraint'],effective):continue
            if not tag:
                missing.append({'php':effective,'reason':'no published qualified runtime baseline'})
                continue
            options=[(key,floor) for key,floor in state['series_floor'].items()
                     if floor!=version and minor in state['verified_series'].get(key,[])]
            preferred=[floor for key,floor in options if key==candidate['series'] and vt(floor)<vt(version)]
            older=[floor for key,floor in options if vt(floor)<vt(version)]
            baseline=max(preferred or older or [floor for _,floor in options],key=vt,default=None)
            if not baseline:
                missing.append({'php':effective,'reason':'no previously verified framework on this runtime'})
                continue
            matrix.append(dict(framework=framework,series=candidate['series'],baseline=baseline,candidate=version,php_version=effective,runtime_tag=tag,source_reference=candidate['source_reference'],dist_reference=candidate['dist_reference'],new_series=candidate['new_series']))
        if missing or not matrix:
            blocked.append(dict(candidate=version,missing=missing,reason='incomplete qualification matrix' if missing else 'no compatible qualified PHP runtime'))
            continue
        # A failed attempt for exactly the same implementation and runtime
        # universe should not generate repeated alerts. Metadata-only README/
        # ledger edits don't alter the implementation fingerprint.
        material=dict(framework=framework,version=version,source=candidate['source_reference'],code=code_fingerprint,matrix=matrix)
        key=hashlib.sha256(json.dumps(material,sort_keys=True,separators=(',',':')).encode()).hexdigest()
        if key in state.get('attempts',{}):
            considered.append(dict(candidate=version,fingerprint=key,reason='already attempted with exact inputs'))
            continue
        return dict(found=True,framework=framework,candidate=version,series=candidate['series'],fingerprint=key,code_fingerprint=code_fingerprint,harness_sha=harness_sha,matrix=matrix,blocked=blocked,considered=considered)
    return dict(found=False,framework=framework,matrix=[],blocked=blocked,considered=considered)
def main():
    p=argparse.ArgumentParser()
    for name in ('discovery','state','policy','autoload','output'):p.add_argument(name,type=pathlib.Path)
    p.add_argument('code_fingerprint');p.add_argument('harness_sha')
    a=p.parse_args()
    result=make_plan(*[json.loads(x.read_text()) for x in (a.discovery,a.state,a.policy)],a.autoload.resolve(),a.code_fingerprint,a.harness_sha)
    a.output.write_text(json.dumps(result,indent=2)+'\n');print(json.dumps(result,indent=2))
if __name__=='__main__':main()
