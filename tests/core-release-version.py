#!/usr/bin/env python3
"""Compare release version ordering with the real distro comparators."""
import importlib.util,pathlib,subprocess,sys
p=pathlib.Path(__file__).resolve().parents[1]/"scripts/core-release-version.py"
spec=importlib.util.spec_from_file_location("core_release_version",p)
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
versions=module.versions
for bad in ("main","v01.2.3","v1.2","v1.2.3-rc.0","v1.2.3-beta.1","v1.2.3+metadata","v1.2.3\n"):
    try:versions(bad)
    except ValueError:pass
    else:raise AssertionError(bad)
sequence=[versions("v0.3.0-rc.2"),versions("v0.3.0-rc.3"),versions("v0.3.0-rc.3",2),
    versions("v0.3.0"),versions("v0.3.0",2),versions("v0.3.1"),
    versions("v0.4.0-rc.1"),versions("v0.4.0-rc.10"),versions("v0.4.0"),versions("v1.0.0")]
assert sequence[0]["channel"]=="preview" and sequence[0]["stable_alias"] is None
assert sequence[3]["channel"]=="stable" and sequence[3]["stable_alias"]=="latest"
assert versions("v1.0.0",php_version="8.5.15")["oci_php_tag"]=="1.0.0-php8.5.15"
mode=sys.argv[1]
for a,b in zip(sequence,sequence[1:]):
    if mode=="apt":
        for x in (a,b):subprocess.run(["dpkg","--validate-version",x["debian"]],check=True)
        subprocess.run(["dpkg","--compare-versions",a["debian"],"lt",b["debian"]],check=True)
    elif mode=="arch":
        z=lambda x:x["arch_pkgver"]+"-"+x["arch_pkgrel"]
        assert int(subprocess.check_output(["vercmp",z(a),z(b)],text=True))<0,(a,b)
    elif mode=="rpm":
        import rpm
        z=lambda x:("0",x["rpm_version"],x["rpm_release"])
        assert rpm.labelCompare(z(a),z(b))<0,(a,b)
    else:raise AssertionError(mode)
print("TENSEKAI_VERSION_ORDER_OK",mode)
