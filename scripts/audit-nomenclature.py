#!/usr/bin/env python3
"""Read-only nomenclature and manual audit of the repository checkout."""
import collections, json, pathlib, re, subprocess, sys
root=pathlib.Path(__file__).resolve().parent.parent
output=pathlib.Path(sys.argv[1] if len(sys.argv)>1 else root/'nomenclature-report')
output.mkdir(parents=True, exist_ok=True)
files=subprocess.check_output(['git','ls-files','-z'],cwd=root).decode().split('\0')
files=[f for f in files if f]
patterns={
 'phrunner':re.compile(r'phrunner',re.I),
 'franner':re.compile(r'franner',re.I),
 'saker':re.compile(r'saker',re.I),
 'old_repo':re.compile(r'StefanoV1989/Phrunner',re.I),
}
def area(path):
 if path.startswith(('experiments/','benchmark-preflight/','benchmarks/')): return 'benchmark/experiment'
 if path.startswith(('tests/','.github/workflows/')): return 'verification'
 if path.startswith(('adapters/php/','compat/')): return 'legacy or compatibility API'
 if path.startswith(('docs/','branding/')) or path.endswith('.md'): return 'documentation'
 if path.startswith(('scripts/','deployment/','packaging/','examples/','applications/')): return 'packaging/deployment'
 return 'core/runtime'
details=[]
counts=collections.Counter()
path_names=[]
for f in files:
 for term,p in patterns.items():
  if p.search(f): path_names.append({'path':f,'term':term,'area':area(f)})
 try: text=(root/f).read_text(encoding='utf-8')
 except (UnicodeDecodeError,OSError): continue
 for line_no,line in enumerate(text.splitlines(),1):
  for term,p in patterns.items():
   n=len(p.findall(line))
   if n:
    # Record location and occurrence count, not potentially sensitive values.
    details.append({'path':f,'line':line_no,'term':term,'count':n,'area':area(f)})
    counts[(area(f),term)]+=n
report={'tracked_files':len(files),'occurrences':[{'area':a,'term':t,'count':n} for (a,t),n in sorted(counts.items())],
        'paths':path_names,'locations':details}
(output/'nomenclature.json').write_text(json.dumps(report,indent=2)+'\n')
manuals=[f for f in files if f=='README.md' or f.startswith('docs/manual/') and f.endswith('.md')]
links=[]
for f in manuals:
 text=(root/f).read_text(encoding='utf-8')
 for link in re.findall(r'\]\(([^)\s]+)\)',text):
  if re.match(r'^[a-zA-Z][a-zA-Z0-9+.-]*:',link) or link.startswith(('#','//')):continue
  dest=link.split('#',1)[0]
  if dest and not ((root/f).parent/dest).exists():links.append({'document':f,'target':dest})
(output/'missing-manual-links.json').write_text(json.dumps(links,indent=2)+'\n')
strict={'README.md','docs/manual/README.md','docs/manual/quick-start.md','docs/manual/tuning.md','docs/manual/benchmarks.md','docs/manual/madosho.md','docs/manual/runtime-glossary.md'}
bad=[x for x in links if x['document'] in strict]
print(json.dumps({'counts':report['occurrences'],'old_filenames':len(path_names),'all_missing_manual_links':len(links),'new_manual_links_missing':bad},indent=2))
# Read-only branch hygiene report. A branch being unmerged is not
# permission to delete its unique work. Tag/checkpoint inventory first.
def git(*args):
 return subprocess.check_output(['git',*args],cwd=root,text=True).strip()
try:
 main=git('rev-parse','refs/remotes/origin/main')
 refs=git('for-each-ref','--format=%(refname:short)%09%(objectname)%09%(committerdate:iso8601)%09%(subject)','refs/remotes/origin').splitlines()
 tags=git('for-each-ref','--format=%(refname:short)%09%(objectname)%09%(*objectname)','refs/tags').splitlines()
 tag_targets=collections.defaultdict(list)
 for row in tags:
  name,sha,deref=row.split('\t') if row.count('\t')==2 else (row+'\t').split('\t')[:3]
  tag_targets[deref or sha].append(name)
 branches=[]
 for row in refs:
  parts=row.split('\t',3)
  if len(parts)<4 or parts[0]=='origin/HEAD':continue
  name,sha,date,subject=parts
  merged=subprocess.run(['git','merge-base','--is-ancestor',sha,main],cwd=root,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL).returncode==0
  branches.append({'name':name,'sha':sha,'date':date,'subject':subject,'merged_to_main':merged,'exact_tags':tag_targets[sha]})
 (output/'branch-inventory.json').write_text(json.dumps({'main':main,'branches':branches},indent=2)+'\n')
 print(json.dumps({'branches_total':len(branches),'merged_to_main':sum(b['merged_to_main'] for b in branches),'exact_tagged_tips':sum(bool(b['exact_tags']) for b in branches)},indent=2))
except subprocess.CalledProcessError as exc:
 print('Full branch history unavailable; no branch cleanup action authorized by this report:',exc)
if bad: sys.exit(1)
