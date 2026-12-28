#!/usr/bin/env python3
"""Conservative notice-file inventory of exact official PHP source tags.
Not a binary linkage attestation; embedded third-party notices can also be inline."""
import hashlib,json,pathlib,shutil,sys
src=pathlib.Path(sys.argv[1]).resolve();out=pathlib.Path(sys.argv[2]).resolve()
version,commit=sys.argv[3:5]
out.mkdir(parents=True,exist_ok=True)
records=[]
for p in sorted(src.rglob("*")):
    if not p.is_file() or p.is_symlink():continue
    rel=p.relative_to(src)
    if ".git" in rel.parts or any(x in ("tests","test","benchmarks") for x in rel.parts):continue
    name=p.name.upper()
    if not name.startswith(("LICENSE","LICENCE","COPYING","COPYRIGHT","NOTICE","UNLICENSE")):continue
    if p.stat().st_size>2*1024*1024:raise RuntimeError(f"Unexpected notice size: {rel}")
    target=out/"notices"/rel;target.parent.mkdir(exist_ok=True,parents=True)
    shutil.copyfile(p,target)
    records.append({"path":str(rel),"sha256":hashlib.sha256(target.read_bytes()).hexdigest(),"size":p.stat().st_size})
assert any(x["path"]=="LICENSE" for x in records)
(out/"php-source-notice-inventory.json").write_text(json.dumps({"version":version,"source_commit":commit,"scope":"Conservative upstream notice files outside test fixtures; not a complete linked-component or inline-header inventory.", "files":records},indent=2)+"\n")
print("PHP_SOURCE_NOTICE_INVENTORY",version,len(records))
