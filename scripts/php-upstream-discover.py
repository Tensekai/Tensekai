#!/usr/bin/env python3
"""Monitor official stable PHP minors; publish candidates only with an explicitly qualified same-minor baseline."""
import datetime,json,os,pathlib,re,urllib.request,urllib.parse
POLICY=pathlib.Path('packaging/php-release-policy.json')
TAG=re.compile(r'^runtime-php-(\d+\.\d+\.\d+)(?:-core-[0-9][0-9A-Za-z.-]*)?$')
def minor_tuple(value):
    if not re.fullmatch(r'[1-9][0-9]*\.[0-9]+',value):raise ValueError('Malformed PHP minor')
    return tuple(map(int,value.split('.')))
def version_tuple(value):
    if not re.fullmatch(r'[1-9][0-9]*\.[0-9]+\.[0-9]+',value):raise ValueError('Malformed stable PHP release')
    return tuple(map(int,value.split('.')))
def tag_version(tag):
    m=TAG.fullmatch(tag)
    return version_tuple(m.group(1)) if m else None
def supported_minors(catalog):
    result=set()
    for entry in catalog.values():
        for minor in entry.get('supported_versions',[]):
            if minor_tuple(minor)>=(8,1):result.add(minor)
    if not result:raise SystemExit('No supported PHP branches in official catalog')
    return result
def baseline_for(version,published,rule):
    target=version_tuple(version);pin=rule.get('baseline_tag')
    if not pin or pin not in published:return None
    v=tag_version(pin)
    if not v or v[:2]!=target[:2] or v>target:return None
    eligible=[(tag_version(t),t) for t in published if tag_version(t) and tag_version(t)[:2]==target[:2] and v<=tag_version(t)<target]
    if not eligible:return pin if v==target else None
    newest=max(x[0] for x in eligible)
    choices=sorted(t for n,t in eligible if n==newest)
    if len(choices)==1:return choices[0]
    # Several core builds of the same PHP patch require an explicit pin.
    return pin if pin in choices else None
def decide(version,minor,supported,published,rule):
    target=version_tuple(version)
    if minor not in supported:return 'archival',None
    if rule is None:return 'new-minor-review',None
    if any(tag_version(t)==target for t in published):return 'published',baseline_for(version,published,rule)
    if not rule.get('automatic') or not rule.get('keys'):return 'awaiting-qualified-baseline',None
    baseline=baseline_for(version,published,rule)
    return ('eligible-patch',baseline) if baseline and tag_version(baseline)<target else ('awaiting-qualified-baseline',None)
def requires_review(version,status,rule):
    if status=='new-minor-review':return True
    if status!='awaiting-qualified-baseline' or not rule:return False
    qualified=rule.get('qualified_candidate_version')
    return not qualified or version_tuple(version)>version_tuple(qualified)
def get(url,api=False):
    token=os.environ.get('GH_TOKEN','')
    headers={'User-Agent':'Tensekai-runtime-ci'}
    if api:
        headers['Accept']='application/vnd.github+json'
        if token:headers['Authorization']='Bearer '+token
    req=urllib.request.Request(url,headers=headers)
    with urllib.request.urlopen(req,timeout=30) as r:
        host=urllib.parse.urlsplit(r.geturl()).hostname
        if host not in ({'api.github.com'} if api else {'www.php.net','php.net'}):raise SystemExit('Unexpected metadata origin')
        return json.load(r)
def release_pages(repo):
    for page in range(1,101):
        result=get(f'https://api.github.com/repos/{repo}/releases?per_page=100&page={page}',True)
        yield from result
        if len(result)<100:return
    raise SystemExit('Release listing exceeds pagination bound')
def main():
    policy=json.loads(POLICY.read_text());manual=os.getenv('REQUESTED_PHP_MINOR','').strip()
    repo=os.environ['GITHUB_REPOSITORY'];core=os.environ['GITHUB_SHA']
    releases=list(release_pages(repo))
    published={r['tag_name'] for r in releases if not r['draft'] and not r.get('prerelease') and
               {'tensekai-linux-x86_64.tar.gz','tensekai-linux-x86_64.tar.gz.sha256'}.issubset({a['name'] for a in r.get('assets',[])})}
    supported=supported_minors(get('https://www.php.net/releases/index.php?json'))
    eligible=supported|set(policy['minors'])
    if manual:
        if manual not in policy['minors']:raise SystemExit('PHP minor lacks an explicit ABI and signing-key policy; discovery is review-only')
        eligible={manual}
    records=[];candidates=[];reviews=[]
    for minor in sorted(eligible,key=minor_tuple):
        rule=policy['minors'].get(minor)
        data=get('https://www.php.net/releases/index.php?json&version='+urllib.parse.quote(minor))
        version=data['version']
        if version_tuple(version)[:2]!=minor_tuple(minor):raise SystemExit('Upstream stable version does not match branch')
        source=[x for x in data['source'] if x['filename']=='php-'+version+'.tar.xz']
        if len(source)!=1 or not re.fullmatch(r'[0-9a-f]{64}',source[0]['sha256']):raise SystemExit('Missing exact official source SHA256')
        sha=source[0]['sha256'];status,baseline=decide(version,minor,supported,published,rule)
        if status=='archival' and (not rule or not rule.get('upstream_security_end') or datetime.date.today()<=datetime.date.fromisoformat(rule['upstream_security_end'])):
            raise SystemExit('Unexpected upstream branch support status '+minor)
        tag='runtime-php-'+version
        marker='php-upstream-blocked-'+core+'-'+version+'-'+sha
        records.append(dict(minor=minor,version=version,sha256=sha,status=status,baseline=baseline,upstream_supported=minor in supported))
        if requires_review(version,status,rule):
            review_marker='php-upstream-review-'+version+'-'+sha
            query=urllib.parse.urlencode({'name':review_marker,'per_page':100})
            attempts=get(f'https://api.github.com/repos/{repo}/actions/artifacts?{query}',True)
            if not any(a['name']==review_marker and not a['expired'] for a in attempts['artifacts']):
                reviews.append(dict(minor=minor,version=version,sha256=sha,status=status,marker=review_marker))
        if manual:
            # Explicit engineering build may be performed without a baseline.
            # Downstream release gate must deny publication without a prior
            # qualified same-minor package and all benchmark/compatibility gates.
            candidates.append((version,sha,tag,baseline or '',minor,marker,any(tag_version(t)==version_tuple(version) for t in published),status=='eligible-patch'))
        elif status=='eligible-patch':
            query=urllib.parse.urlencode({'name':marker,'per_page':100})
            attempts=get(f'https://api.github.com/repos/{repo}/actions/artifacts?{query}',True)
            if any(a['name']==marker and not a['expired'] for a in attempts['artifacts']):
                records[-1]['status']='previous-exact-attempt-failed';continue
            candidates.append((version,sha,tag,baseline,minor,marker,False,True))
    path=pathlib.Path(os.getenv('PHP_UPSTREAM_REPORT','php-upstream-watch.json'))
    path.write_text(json.dumps(dict(supported=sorted(supported,key=minor_tuple),releases=records,reviews_pending=reviews),indent=2)+'\n')
    print(path.read_text())
    with open(os.environ['GITHUB_OUTPUT'],'a') as out:
        out.write('review_pending='+str(bool(reviews)).lower()+'\n')
        out.write('reviews='+json.dumps(reviews,separators=(',',':'))+'\n')
        if not candidates:out.write('found=false\n')
        else:
            version,sha,tag,baseline,minor,marker,already,allowed=candidates[0]
            for k,v in {'found':'true','version':version,'sha256':sha,'tag':tag,'baseline':baseline,'minor':minor,'marker':marker,'already_published':str(already).lower(),'publish_allowed':str(allowed).lower()}.items():out.write(f'{k}={v}\n')
if __name__=='__main__':main()
