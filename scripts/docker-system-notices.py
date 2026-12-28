#!/usr/bin/env python3
"""Audit actual dynamic libraries and distribution copyright files in an exact Docker image.
Only runs on disposable GitHub CI containers; no external requests."""
import hashlib,json,os,pathlib,re,subprocess as sp,sys
assert os.environ.get("GITHUB_ACTIONS")=="true"
image,output=sys.argv[1:3]
out=pathlib.Path(output);out.mkdir(exist_ok=True,parents=True)
def read(*args):
    return sp.check_output(["docker","run","--rm","--network","none","--read-only","--entrypoint","/bin/sh",image,"-c",args[0]],text=True)
pk=read("dpkg-query -W -f='${binary:Package}\\t${Version}\\t${Architecture}\\n'").splitlines()
packages=[]
for row in pk:
    name,version,arch=row.split("\t")
    packages.append({"package":name,"version":version,"architecture":arch})
libs=read("ldd /opt/tensekai/tensekai-runtime; ldd /opt/tensekai/php-cli; ldd /opt/tensekai/tensekai-kami")
assert "not found" not in libs
(out/"ldd.txt").write_text(libs)
paths=sorted(set(re.findall(r'(?m)(/[^\s]+?\.so(?:\.[^\s(]+)*)(?:\s|$)',libs)))
assert paths
linked=[]
for path in paths:
    assert re.fullmatch(r"/[A-Za-z0-9/._+-]+",path),path
    owner=read(f'dpkg-query -S "{path}" 2>/dev/null || dpkg-query -S "$(readlink -f "{path}")" 2>/dev/null || true').strip()
    if not owner:
        # Merged /usr can have the reverse spelling in dpkg metadata.
        alternative=path.removeprefix("/usr") if path.startswith("/usr/lib/") else "/usr"+path
        owner=read(f'dpkg-query -S "{alternative}" 2>/dev/null || true').strip()
    assert owner,(path,"no distribution package owner")
    # dpkg-query may print a usrmerge diversion line before the actual owner.
    names=[]
    for line in owner.splitlines():
        if line.startswith("diversion by "):
            match=re.match(r"diversion by ([a-z0-9+.-]+(?::[a-z0-9]+)?) (?:from|to):",line)
            if match:names.append(match.group(1))
        elif ": " in line:names.extend(line.split(": ",1)[0].split(", "))
    package=next((p for name in names for p in packages if p["package"]==name or p["package"].split(":")[0]==name.split(":")[0]),None)
    assert package,(path,owner)
    linked.append({"library":path,"package":package["package"],"version":package["version"]})
cid=sp.check_output(["docker","create",image],text=True).strip()
try:
    docs=out/"distribution-copyright"
    docs.mkdir()
    sp.run(["docker","cp",cid+":/usr/share/doc/.",str(docs)],check=True)
finally:sp.run(["docker","rm",cid],check=True,stdout=sp.DEVNULL)
missing=[]
for row in packages:
    name=row["package"].split(":")[0]
    p=docs/name/"copyright"
    if p.is_file() and p.resolve().is_relative_to(docs.resolve()):
        row["copyright_sha256"]=hashlib.sha256(p.read_bytes()).hexdigest()
    else:missing.append(row["package"])
required={l["package"] for l in linked}
assert not required.intersection(missing),required.intersection(missing)
(out/"distribution-package-inventory.json").write_text(json.dumps({"scope":"Installed distro packages and actual ldd link owners, not proof of all dynamically loaded modules","image":image,"packages":packages,"linked_libraries":linked,"missing_distribution_copyright":missing},indent=2)+"\n")
print("DOCKER_SYSTEM_NOTICE_INVENTORY",len(packages),"linked",len(linked),"missing non-linked",len(missing),json.dumps(missing))
