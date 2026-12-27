#!/usr/bin/env python3
"""Inventory exact verified runtime payload and platform-linked libraries.

Cargo lock packages are resolved build dependencies, not a claim that every
crate is loaded at runtime. Dynamic OS library versions describe this audited
platform; a deployment on another supported host still needs its own updates.
No network or vulnerability exploitation is performed.
"""
import argparse,hashlib,json,pathlib,re,subprocess as sp,tomllib

def sha(path):
    h=hashlib.sha256()
    with path.open("rb") as stream:
        for part in iter(lambda:stream.read(1024*1024),b""):h.update(part)
    return h.hexdigest()
def command(args):
    return sp.run(args,check=True,text=True,capture_output=True,timeout=30).stdout
def platform():
    values={}
    for line in pathlib.Path("/etc/os-release").read_text().splitlines():
        if "=" not in line:continue
        key,val=line.split("=",1)
        if key in ("ID","VERSION_ID","VERSION_CODENAME"):values[key]=val.strip('"')
    return values
def dpkg_owner(path):
    paths=[str(path),str(path.resolve())]
    for v in list(paths):
        if v.startswith("/usr/"):paths.append(v[4:])
        elif v.startswith(("/lib/","/lib64/")):paths.append("/usr"+v)
    for v in dict.fromkeys(paths):
        r=sp.run(["dpkg-query","-S",v],text=True,capture_output=True,timeout=10)
        if r.returncode:continue
        for line in r.stdout.splitlines():
            if ": " not in line:continue
            name=line.rsplit(": ",1)[0]
            if name.startswith("diversion") or "," in name:continue
            q=sp.run(["dpkg-query","-W","-f","${binary:Package}\t${Version}\t${Architecture}",name],text=True,capture_output=True,timeout=10)
            if q.returncode==0:
                n,version,arch=q.stdout.split("\t")
                return dict(manager="dpkg",package=n,version=version,architecture=arch)
    return None
def rpm_owner(path):
    for v in dict.fromkeys([str(path),str(path.resolve())]):
        r=sp.run(["rpm","-qf","--qf","%{NAME}\t%{EPOCHNUM}:%{VERSION}-%{RELEASE}\t%{ARCH}",v],text=True,capture_output=True,timeout=10)
        if r.returncode==0:
            name,version,arch=r.stdout.split("\t")
            return dict(manager="rpm",package=name,version=version,architecture=arch)
    return None
def pacman_owner(path):
    for v in dict.fromkeys([str(path),str(path.resolve())]):
        r=sp.run(["pacman","-Qoq",v],text=True,capture_output=True,timeout=10)
        if r.returncode:continue
        name=r.stdout.strip()
        if not name or "\n" in name:continue
        line=command(["pacman","-Q",name]).strip();n,version=line.split(maxsplit=1)
        return dict(manager="pacman",package=n,version=version)
    return None
def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument("--runtime",required=True,type=pathlib.Path)
    p.add_argument("--source",required=True,type=pathlib.Path)
    p.add_argument("--core-sha",required=True)
    p.add_argument("--php-version",required=True)
    p.add_argument("--output",required=True,type=pathlib.Path)
    args=p.parse_args()
    root=args.runtime.resolve(strict=True)
    manifest_path=root/"release-manifest.json";manifest=json.loads(manifest_path.read_text())
    assert re.fullmatch(r"[0-9a-f]{40}",args.core_sha) and manifest["release"]==args.core_sha
    assert re.fullmatch(r"8\.[0-9]+\.[0-9]+",args.php_version)
    payload={}
    for name,info in manifest["files"].items():
        assert "/" not in name and name not in (".","..")
        path=root/name
        assert path.is_file() and not path.is_symlink() and sha(path)==info["sha256"],name
        payload[name]={"sha256":info["sha256"],"bytes":path.stat().st_size}
    for name in ("tensekai-runtime","tensekai-kami","php-cli","tensekai","php.ini"):assert name in payload
    php=[str(root/"php-cli"),"-n"]
    if "opcache.so" in payload:php+=["-d","zend_extension="+str(root/"opcache.so")]
    php+=["-r",'$e=[];foreach(array_unique(array_merge(get_loaded_extensions(false),get_loaded_extensions(true))) as $name){$e[$name]=phpversion($name)?:null;}ksort($e);echo json_encode(["version"=>PHP_VERSION,"zts"=>(bool)PHP_ZTS,"extensions"=>$e],JSON_THROW_ON_ERROR);']
    phpinfo=json.loads(command(php));assert phpinfo["version"]==args.php_version and phpinfo["zts"]
    osinfo=platform()
    owner=dpkg_owner if pathlib.Path("/usr/bin/dpkg-query").is_file() else rpm_owner if pathlib.Path("/usr/bin/rpm").is_file() else pacman_owner
    libraries={}
    binaries=["tensekai-runtime","tensekai-kami","php-cli"]+(["opcache.so"] if "opcache.so" in payload else [])
    for binary in binaries:
        data=command(["ldd",str(root/binary)])
        assert "not found" not in data,(binary,data)
        for line in data.splitlines():
            line=line.strip()
            if "=>" in line:
                name,target=line.split("=>",1);name=name.strip();path=target.strip().split()[0]
            else:
                fields=line.split()
                if not fields or not fields[0].startswith("/"):continue
                path=fields[0];name=pathlib.Path(path).name
            if not path.startswith("/"):continue
            lib=pathlib.Path(path).resolve(strict=True)
            key=str(lib)
            if key not in libraries:
                libraries[key]={"name":name,"sha256":sha(lib),"owner":owner(pathlib.Path(path)),"used_by":[]}
            libraries[key]["used_by"].append(binary)
    locks={}
    for key,n in (("runtime","Cargo.lock"),("kami","master/Cargo.lock"),("epoch","engine/isekai-tsrm/tokio/Cargo.lock"),
                  ("admission","engine/isekai-memory/admission-observer/Cargo.lock"),("control","engine/isekai-memory/http/Cargo.lock")):
        lock=args.source/n;data=tomllib.loads(lock.read_text())
        packages=[{k:pkg[k] for k in ("name","version","source","checksum") if k in pkg} for pkg in data["package"]]
        locks[key]={"sha256":sha(lock),"resolved_build_dependencies":packages}
    result={"inventory_schema":1,"kind":"runtime payload, exact linked system libraries and resolved Rust lock graph",
            "core_sha":args.core_sha,"manifest_sha256":sha(manifest_path),"php":phpinfo,"platform":osinfo,
            "payload":payload,"linked_system_libraries":libraries,"rust_locks":locks,
            "unresolved_system_package_owners":[k for k,v in libraries.items() if v["owner"] is None],
            "notes":["Linked shared libraries describe this platform, not all future installations.",
                     "Resolved Rust locks may contain dev and other-target packages; not all are runtime-linked.",
                     "Inventory is not a vulnerability clearance or runtime defense."]}
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(result,indent=2,sort_keys=True)+"\n")
    print("TENSEKAI_RUNTIME_INVENTORY_OK",args.php_version,len(libraries),"unresolved",len(result["unresolved_system_package_owners"]))
if __name__=="__main__":main()
