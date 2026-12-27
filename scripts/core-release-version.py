#!/usr/bin/env python3
"""Single upstream core tag -> monotonically ordered native release versions.

Only stable tags and numbered release candidates are public channels.
No commits, arbitrary labels, epochs or build metadata are release versions.
"""
import argparse,json,re

def versions(tag,revision=1,php_version='8.5.14'):
    match=re.fullmatch(r"v(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})(?:-rc\.([1-9][0-9]{0,5}))?",tag)
    if match is None or type(revision) is not int or not 1<=revision<=999999:
        raise ValueError("expected vMAJOR.MINOR.PATCH[-rc.N] and positive package revision")
    if not re.fullmatch(r"8\.(0|[1-9][0-9]{0,2})\.(0|[1-9][0-9]{0,5})",php_version):
        raise ValueError("expected exact PHP 8.x.y stable version")
    base=".".join(match.groups()[:3]);rc=match.group(4)
    version=base+("-rc."+rc if rc else "")
    native=base+("~rc"+rc if rc else "")
    arch=base+("rc"+rc if rc else "")
    return dict(tag=tag,channel="preview" if rc else "stable",core_version=version,
                debian=native+"-"+str(revision),rpm_version=native,rpm_release=str(revision),
                arch_pkgver=arch,arch_pkgrel=str(revision),oci_tag=version,
                php_version=php_version,oci_php_tag=version+"-php"+php_version,
                appimage_filename="Tensekai-"+version+"-php"+php_version+"-x86_64.AppImage",
                stable_alias=None if rc else "latest")

if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag")
    parser.add_argument("--revision",type=int,default=1)
    parser.add_argument("--php-version",default="8.5.14")
    args=parser.parse_args()
    try: print(json.dumps(versions(args.tag,args.revision,args.php_version),sort_keys=True))
    except ValueError as exc: parser.error(str(exc))
