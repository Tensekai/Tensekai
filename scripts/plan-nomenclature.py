#!/usr/bin/env python3
"""Read-only semantic token migration planning, never modify historical references."""
import collections,json,pathlib,re,subprocess,sys
root=pathlib.Path(__file__).resolve().parent.parent
out=pathlib.Path(sys.argv[1]);out.mkdir(parents=True,exist_ok=True)
paths=[p for p in subprocess.check_output(['git','ls-files','-z'],cwd=root).decode().split('\0') if p]
scope=[p for p in paths if p.startswith(('src/','native/','master/src/','scripts/','deployment/','compat/','adapters/runtime/')) or p in ('Cargo.toml','Cargo.lock','master/Cargo.toml','build.rs','phrunner.toml')]
old=collections.defaultdict(set);present=collections.defaultdict(set)
rx=re.compile(r'[A-Za-z_][A-Za-z0-9_]*(?:-[A-Za-z0-9_]+)*')
for path in scope:
    if path=='scripts/audit-nomenclature.py' or path.endswith('/plan-nomenclature.py'): continue
    try:content=(root/path).read_text(encoding='utf-8')
    except (OSError,UnicodeDecodeError):continue
    for t in set(rx.findall(content)):
        if re.search(r'phrunner|saker|franner',t,re.I): old[t].add(path)
        if re.search(r'tensekai|madosho',t,re.I): present[t].add(path)
def target(t):
    # Candidate mapping only. Native ABI collisions, routing DSL name and
    # artifact names require distinct reviewed migration; no write occurs.
    for a,b in [('PHRUNNER','TENSEKAI'),('SAKER','TENSEKAI'),('PHrunner','Tensekai'),('Saker','Tensekai'),('phrunner','tensekai'),('saker','tensekai'),('franner','tensekai')]:
        t=t.replace(a,b)
    return t
groups=collections.defaultdict(list)
for t in old:groups[target(t)].append(t)
rows=[{'target':dest,'old':sorted(src),'already_present':sorted(present.get(dest,[])),'paths':sorted(set().union(*(old[x] for x in src)))} for dest,src in sorted(groups.items())]
collisions=[r for r in rows if len(r['old'])>1 or r['already_present']]
(output/'semantic-token-plan.json').write_text(json.dumps(rows,indent=2)+'\n')
(output/'collision-review.json').write_text(json.dumps(collisions,indent=2)+'\n')
print('LIVE_SCOPE_TOKEN_COUNT',len(old),'TARGET_COLLISIONS',len(collisions))
for r in collisions:print('COLLISION',r['target'],', '.join(r['old']),'existing:',','.join(r['already_present']))
print('PUBLIC ENVIRONMENT CANDIDATES')
for r in rows:
    if any(x.startswith(('PHRUNNER_','SAKER_')) for x in r['old']):print(r['target'],' <- ', ','.join(r['old']))
