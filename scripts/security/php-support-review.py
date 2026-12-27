#!/usr/bin/env python3
"""Compare exact candidate PHP source versions with official supported inventory."""
import datetime,json,pathlib
policy=json.loads(pathlib.Path('packaging/php-release-policy.json').read_text())
watch=json.loads(pathlib.Path('php-upstream-watch.json').read_text())
rows=[]
for item in watch['releases']:
    minor=item['minor'];rule=policy['minors'].get(minor)
    if rule is None:
        rows.append(dict(minor=minor,official=item['version'],status='new-minor-review'))
        continue
    candidate=rule.get('qualified_candidate_version')
    end=datetime.date.fromisoformat(rule['upstream_security_end'])
    maintained=item['upstream_supported'] and datetime.date.today()<=end
    status='current-maintained-candidate' if maintained and candidate==item['version'] else 'outdated-maintained-candidate' if maintained else 'archival-no-upstream-security-guarantee'
    rows.append(dict(minor=minor,official=item['version'],candidate=candidate,support_end=end.isoformat(),status=status))
pathlib.Path('php-security-support.json').write_text(json.dumps(rows,indent=2)+'\n')
print('TENSEKAI_PHP_SUPPORT_REVIEW',json.dumps(rows,separators=(',',':')),flush=True)
assert not any(r['status']=='outdated-maintained-candidate' for r in rows),'Maintained PHP patch version is not current'
