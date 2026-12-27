#!/usr/bin/env python3
"""One-shot maintenance, no modification of main or release tags."""
import json, os, subprocess as sp, pathlib, sys
REPO='Tensekai/Tensekai'
BRANCH='maintenance/archive-prune-20261227'
TAG='archive/branch-prune-20261227'
assert os.environ['GITHUB_REPOSITORY'].lower()==REPO.lower()
assert os.environ['GITHUB_REF_NAME']==BRANCH and os.environ['GITHUB_EVENT_NAME']=='push'
plan=json.loads(pathlib.Path('scripts/archive-prune-20261227.json').read_text())
evidence=pathlib.Path('branch-prune-evidence.json')
def git(*args, input=None):
    return sp.check_output(['git',*args],input=input,text=True).strip()
def api(path,key=None):
    pages=[]
    for page in range(1,20):
        sep='&' if '?' in path else '?'
        raw=json.loads(sp.check_output(['gh','api',path+sep+f'per_page=100&page={page}'],text=True))
        items=raw[key] if key else raw
        pages.extend(items)
        if len(items)<100:return pages
    raise RuntimeError('Incomplete GitHub inventory; no deletion')
def inventory():
    return {r['name']:r for r in api(f'repos/{REPO}/branches')}
def active():
    protected=set(plan['keep'])
    for p in api(f'repos/{REPO}/pulls?state=open'):
        for side in ('head','base'):
            ref=p[side]
            if (ref.get('repo') or {}).get('full_name','').lower()==REPO.lower():protected.add(ref['ref'])
    for status in ('queued','in_progress','waiting','requested','pending'):
        for run in api(f'repos/{REPO}/actions/runs?status={status}','workflow_runs'):
            if run.get('head_branch') and str(run['id'])!=os.environ['GITHUB_RUN_ID']:
                protected.add(run['head_branch'])
    return protected
git('fetch','--prune','--no-tags','origin','+refs/heads/*:refs/remotes/origin/*')
git('config','user.name','Tensekai maintenance')
git('config','user.email','41898282+github-actions[bot]@users.noreply.github.com')
live=inventory()
protected=active()
candidates=[]
skipped=[]
for item in plan['candidates']:
    name,sha=item['name'],item['sha']
    assert name!='main' and name not in plan['keep']
    git('check-ref-format','refs/heads/'+name)
    if name not in live or live[name]['commit']['sha']!=sha or live[name]['protected'] or name in protected:
        skipped.append(item)
        continue
    assert git('rev-parse',f'refs/remotes/origin/{name}')==sha
    candidates.append(item)
# The maintenance ref is removed last in the same atomic transaction; its exact
# tip is also archived. No unrelated/new branch is ever added to the plan.
own=live[BRANCH]
assert not own['protected'] and own['commit']['sha']==os.environ['GITHUB_SHA'] and BRANCH not in protected
targets=candidates+[{'name':BRANCH,'sha':own['commit']['sha']}]
manifest={'schema':1,'repository':REPO,'archive_tag':TAG,'main_at_check':live['main']['commit']['sha'],
          'original_branch_count':len(live),'retained':sorted(protected),'skipped':skipped,'archived':targets}
blob=git('hash-object','-w','--stdin',input=json.dumps(manifest,indent=2)+'\n')
tree=git('mktree',input=f'100644 blob {blob}\tbranch-archive.json\n')
# Chain batches of merge parents to keep each commit small and retain every
# unique tip, even work not yet merged to main.
parent=live['main']['commit']['sha']
tips=list(dict.fromkeys(x['sha'] for x in targets))
for start in range(0,len(tips),20):
    batch=[sha for sha in tips[start:start+20] if sha!=parent]
    args=['commit-tree',tree,'-p',parent]
    for sha in batch:args+=['-p',sha]
    parent=git(*args,input='Archive superseded Tensekai branch tips (no main changes)\n')
for item in targets:git('merge-base','--is-ancestor',item['sha'],parent)
assert not git('ls-remote','--tags','origin','refs/tags/'+TAG),'Archive tag already exists; do not overwrite'
git('tag',TAG,parent)
git('push','origin','refs/tags/'+TAG)
assert git('ls-remote','--tags','origin','refs/tags/'+TAG).split()[0]==parent
manifest['archive_commit']=parent
evidence.write_text(json.dumps(manifest,indent=2)+'\n')
# Recheck status, open PRs, branch leases, and protection immediately before
# the only deleting operation. Atomically fail rather than partially deleting.
final=inventory(); protected_now=active()
for item in targets:
    name,sha=item['name'],item['sha']
    assert name not in protected_now and name in final and not final[name]['protected']
    assert final[name]['commit']['sha']==sha
args=['push','--atomic']
for item in targets:args+=['--force-with-lease=refs/heads/'+item['name']+':'+item['sha']]
args+=['origin']+[':refs/heads/'+item['name'] for item in targets]
git(*args)
remaining=inventory()
assert all(x['name'] not in remaining for x in targets)
assert all(name in remaining for name in plan['keep'])
assert remaining['main']['commit']['sha']==final['main']['commit']['sha']
manifest.update(deleted=len(targets),remaining=sorted(remaining),remaining_count=len(remaining))
evidence.write_text(json.dumps(manifest,indent=2)+'\n')
print('TENSEKAI_PRUNE_OK',json.dumps({'deleted':len(targets),'remaining':len(remaining),'archive':TAG}),flush=True)
