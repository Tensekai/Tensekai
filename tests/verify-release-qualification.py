#!/usr/bin/env python3
"""Verify the gate matcher refuses missing/failed/ambiguous areas."""
import importlib.util,pathlib
src=pathlib.Path(__file__).resolve().parents[1]/"scripts/verify-release-qualification.py"
spec=importlib.util.spec_from_file_location("qualification",src)
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
def job(name,conclusion="success"):
    return dict(name=name,status="completed",conclusion=conclusion)
names=["verified-source","inventory / rustsec","inventory / php","canonical / tokenize","canonical / preflight","canonical / build","canonical / plain-maseki","canonical / routing-rules","public-managed / native-ingress","apt / package","apt / native-tls","apt / signed-apt-and-timer","appimage / image"]
for group in ("declared-stream","native-shutdown","native-session"):
    names += [f"canonical / {group} ({f}, commit)" for f in ("laravel","symfony")]
names+=["canonical / mixed (laravel, commit)"]
names += [f"other-php / native ({v}, hash)" for v in m.OTHER]
names += [f"kage-plus / matched ({v}, fixture)" for v in ("matched-laravel","matched-symfony","wide-laravel")]
names += [f"protected / protected ({v})" for v in m.AREAS]
names += [f"php-plain / plain-maseki ({v})" for v in m.OTHER]
names += [f"frameworks / native ({v}, {f}, series, commit)" for v,f in m.FRAMEWORKS]
names += [f"docker / images ({v})" for v in m.PHPS]
assert len(m.verify_core([job(n) for n in names]))==55
assert len(m.verify_core([job(n,"failure" if n=="appimage / image" else "success") for n in names],True))==54
assert len(m.verify_core([job(n,"failure" if n.startswith("kage-plus / matched (matched-laravel,") or n=="appimage / image" else "success") for n in names],True,True))==53
for bad in ([job(n) for n in names[1:]],[job(n,"failure" if n=="inventory / rustsec" else "success") for n in names],
            [job(n) for n in names]+[job("canonical / build")]):
    try:m.verify_core(bad)
    except SystemExit:pass
    else:raise AssertionError("incomplete or failed core accepted")
native=["unchanged-core"]+[f"native-pgo / native-pgo ({d}, dockerfile)" for d in ("arch","fedora44")]+[f"native-packages / package ({d}, file, backend)" for d in ("arch","fedora44")]+[f"native-packages / transaction ({d}, {t})" for d in ("arch","fedora44") for t in ("direct","signed-repository")]
assert len(m.verify_native([job(n) for n in native],True))==9
assert len(m.verify_native([job(n,"failure" if ", direct)" in n else "success") for n in native],True,True))==7
try:m.verify_native([job(n,"failure" if n=="unchanged-core" else "success") for n in native],True)
except SystemExit:pass
else:raise AssertionError("unverified native repair accepted")
print("TENSEKAI_RELEASE_QUALIFICATION_AGGREGATOR_TEST_OK")
