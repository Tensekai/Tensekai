#!/usr/bin/env python3
"""Prepare notice-only candidate copies of signed v0.3.0 archives and debs.
Never publish or replace original assets. No PHP/Rust compilation."""
import hashlib,json,pathlib,shutil,subprocess as sp,sys,tempfile,os
root=pathlib.Path(sys.argv[1]).resolve()
rust=pathlib.Path(sys.argv[2]).resolve()
out=pathlib.Path(sys.argv[3]).resolve()
repo=pathlib.Path(__file__).resolve().parents[1]
out.mkdir(exist_ok=True)
versions=["8.1.34","8.2.37","8.3.38","8.4.29","8.5.14","8.6.1"]
records=json.loads((rust/"cargo-license-inventory.json").read_text())
def digest(path):return hashlib.sha256(path.read_bytes()).hexdigest()
def run(*args):sp.run(args,check=True)
def copy_notices(target,version):
    target.mkdir(parents=True,exist_ok=True)
    src=repo/"licenses/upstream"/("php-"+version)
    php=target/"PHP-LICENSE"
    if php.exists():assert digest(php)==digest(src/"LICENSE"),(version,php)
    shutil.copy2(src/"LICENSE",php)
    if (src/"ZEND-LICENSE").is_file():shutil.copy2(src/"ZEND-LICENSE",target/"ZEND-LICENSE")
    shutil.copy2(repo/"licenses/THIRD-PARTY-NOTICES.txt",target/"THIRD-PARTY-NOTICES.txt")
    source_root=pathlib.Path(os.environ["PHP_SOURCE_NOTICE_ROOT"])/("php-source-notices-"+version)
    source_inventory=json.loads((source_root/"php-source-notice-inventory.json").read_text())
    assert source_inventory["version"]==version
    for row in source_inventory["files"]:
        path=source_root/"notices"/row["path"]
        assert path.is_file() and digest(path)==row["sha256"]
    shutil.copytree(source_root,target/"php-source-components",dirs_exist_ok=True)
    rusttarget=target/"rust-dependencies"
    shutil.copytree(rust/"notices",rusttarget,dirs_exist_ok=True)
    shutil.copytree(repo/"licenses/rust-upstream",rusttarget,dirs_exist_ok=True)
    shutil.copy2(rust/"cargo-license-inventory.json",rusttarget/"source-license-inventory.json")
    # Emit a conservative source dependency CycloneDX inventory, not binary linkage proof.
    components=[{"type":"library","name":p["name"],"version":p["version"],
                **({"purl":"pkg:cargo/"+p["name"]+"@"+p["version"]} if p["source"] else {}),
                **({"licenses":[{"expression":p["license"].replace("MIT/Apache-2.0","MIT OR Apache-2.0")}]} if p["license"] else {})}
                for p in records["packages"]]
    (rusttarget/"source-dependencies.cdx.json").write_text(json.dumps({"bomFormat":"CycloneDX","specVersion":"1.5","version":1,"metadata":{"properties":[{"name":"tensekai:scope","value":"Frozen v0.3.0 Cargo source resolution; not verified binary linkage"}]},"components":components},indent=2)+"\n")
def inventory(base):
    return {str(f.relative_to(base)):digest(f) for f in sorted(base.rglob("*")) if f.is_file() and not f.is_symlink()}
proof=[]
for archive in sorted(root.glob("*.tar.gz")):
    version=next((v for v in versions if ("php-"+v) in archive.name),"8.5.14")
    with tempfile.TemporaryDirectory() as td:
        dest=pathlib.Path(td)
        run("tar","-xzf",str(archive),"-C",str(dest))
        payload=dest/"tensekai-linux-x86_64"
        before=inventory(payload)
        copy_notices(payload/"licenses",version)
        after=inventory(payload)
        assert all(after.get(k)==v for k,v in before.items()),archive.name
        assert before["tensekai-runtime"]==after["tensekai-runtime"]
        assert before["php-cli"]==after["php-cli"]
        candidate=out/archive.name.replace(".tar.gz","-notice-candidate.tar.gz")
        run("tar","-czf",str(candidate),"-C",str(dest),payload.name)
        proof.append({"original":archive.name,"candidate":candidate.name,"php":version,"original_files_retained":len(before),"new_files":len(after)-len(before),"runtime_sha256":before["tensekai-runtime"],"sha256":digest(candidate)})
for pkg in sorted(root.glob("*.deb")):
    with tempfile.TemporaryDirectory() as td:
        dest=pathlib.Path(td)/"deb"
        run("dpkg-deb","-R",str(pkg),str(dest))
        before=inventory(dest)
        copy_notices(dest/"usr/share/doc/tensekai","8.5.14")
        control=dest/"DEBIAN/control"
        txt=control.read_text();assert "Version: 0.3.0-1" in txt
        control.write_text(txt.replace("Version: 0.3.0-1","Version: 0.3.0-2"))
        # Regenerate package file checksums when the source package uses them.
        sums=dest/"DEBIAN/md5sums"
        if sums.exists():
            sums.write_text("".join(hashlib.md5(f.read_bytes()).hexdigest()+"  "+str(f.relative_to(dest))+"\n" for f in sorted(dest.rglob("*")) if f.is_file() and not f.is_symlink() and not f.is_relative_to(dest/"DEBIAN")))
        after=inventory(dest)
        assert all(after.get(k)==v for k,v in before.items() if k not in ("DEBIAN/control","DEBIAN/md5sums")),pkg.name
        candidate=out/pkg.name.replace("0.3.0-1","0.3.0-2").replace(".deb","-notice-candidate.deb")
        run("dpkg-deb","--root-owner-group","-b",str(dest),str(candidate))
        proof.append({"original":pkg.name,"candidate":candidate.name,"php":"8.5.14","original_payload_unchanged":True,"sha256":digest(candidate)})
(out/"notice-candidate-proof.json").write_text(json.dumps({"scope":"Candidate artifacts only; unsigned, no release publication, no change to frozen original binary files. Requires installation qualification and remaining third-party audit.","records":proof},indent=2)+"\n")
print("NOTICE_CANDIDATE_REPACK_OK",len(proof))
