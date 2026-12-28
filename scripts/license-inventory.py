#!/usr/bin/env python3
"""Inventory resolved Cargo dependencies and their packaged license files.
This is a source dependency inventory, not proof of linkage or legal compliance."""
import hashlib, json, pathlib, shutil, subprocess, sys
root=pathlib.Path(sys.argv[1]).resolve()
out=pathlib.Path(sys.argv[2]).resolve()
out.mkdir(parents=True, exist_ok=True)
records={}
for name,manifest,features in [("runtime","Cargo.toml",["probe-owner-integration"]),("kami","master/Cargo.toml",[])]:
    cmd=["cargo","metadata","--locked","--format-version=1","--filter-platform","x86_64-unknown-linux-gnu","--manifest-path",str(root/manifest)]
    if features:cmd+=["--features",",".join(features)]
    data=json.loads(subprocess.check_output(cmd,cwd=root,text=True))
    (out/(name+"-metadata.json")).write_text(json.dumps(data,indent=2)+"\n")
    selected={n["id"] for n in data["resolve"]["nodes"]}
    for p in data["packages"]:
        if p["id"] not in selected:continue
        key=p["name"]+"-"+p["version"]
        row=records.setdefault(key,{"name":p["name"],"version":p["version"],"source":p["source"],"license":p["license"],"license_file":p["license_file"],"roots":[],"notice_files":[]})
        row["roots"].append(name)
        pdir=pathlib.Path(p["manifest_path"]).parent
        candidates={x for x in pdir.iterdir() if x.is_file() and x.name.upper().startswith(("LICENSE","LICENCE","COPYING","COPYRIGHT","NOTICE","UNLICENSE"))}
        if p["license_file"]:
            lf=(pdir/p["license_file"]).resolve()
            if lf.is_file() and lf.is_relative_to(pdir.resolve()):candidates.add(lf)
        for f in sorted(candidates):
            target=out/"notices"/key/f.name;target.parent.mkdir(exist_ok=True,parents=True)
            shutil.copyfile(f,target)
            item={"file":str(target.relative_to(out)),"sha256":hashlib.sha256(target.read_bytes()).hexdigest()}
            if item not in row["notice_files"]:row["notice_files"].append(item)
missing=[k for k,row in records.items() if row["source"] and (not row["license"] or not row["notice_files"])]
(out/"cargo-license-inventory.json").write_text(json.dumps({"scope":"Exact release source dependency resolution; not a verified binary linkage list; missing files need review","release":"v0.3.0","packages":list(records.values()),"review_required":missing},indent=2)+"\n")
print("RUST_LICENSE_INVENTORY",len(records),"review_required",len(missing))
print("REVIEW_REQUIRED",json.dumps(missing))
