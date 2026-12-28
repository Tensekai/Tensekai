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
# Green native jobs plus a separately verified Kage replacement. The
# replacement name can enter this helper only after the exact replication
# manifest, original failure, complete green successor and artifacts checks.
kage=next(n for n in names if n.startswith("kage-plus / matched (matched-laravel,"))
all_names=names+native[1:]
original=[job(n,"failure" if n==kage else "success") for n in all_names]
good=[j for j in original if j["conclusion"]=="success"]
m.verify_original_completion({"conclusion":"failure"},original,good,{kage})
all_green=[job(n) for n in all_names]
m.verify_original_completion({"conclusion":"success"},all_green,all_green,set())
for info,jobs,verified,repaired in (
    ({"conclusion":"failure"},original,good,set()),
    ({"conclusion":"failure"},original+[job("unexpected", "failure")],good,{kage}),
    ({"conclusion":"failure"},[j for j in original if j["name"]!="inventory / rustsec"],good,{kage}),
    ({"conclusion":"failure"},[dict(j,conclusion="cancelled") if j["name"]==kage else j for j in original],good,{kage}),
    ({"conclusion":"failure"},[dict(j,conclusion="failure") if j["name"]=="inventory / rustsec" else j for j in original],good,{kage}),
    ({"conclusion":"success"},original,good,{kage}),
):
    try:m.verify_original_completion(info,jobs,verified,repaired)
    except SystemExit:pass
    else:raise AssertionError("unverified failure accepted")
print("TENSEKAI_RELEASE_QUALIFICATION_AGGREGATOR_TEST_OK")

import copy
report={"passes":False,"blocks":{k:{"within_performance_budget":v} for k,v in zip(("original","replication-a","replication-b"),(False,False,True))},
        "pooled":[{"route":route,"rps_ratio":1.0,"p99_ratio":1.0,"pss_ratio":.59,
                   "pairs":[{"rps_ratio":1.0,"p99_ratio":1.0,"pss_ratio":.59} for _ in range(15)]}
                  for route in ("/probe?bench=1","/db/user")]}
assert len(m.verify_kage_exception_report(report))==2
for mutation in ("missing","ratio","security","strict"):
    bad=copy.deepcopy(report)
    if mutation=="missing":bad["pooled"][0]["pairs"].pop()
    if mutation=="ratio":bad["pooled"][0]["rps_ratio"]=1.01
    if mutation=="security":bad["blocks"]["replication-a"]["within_performance_budget"]=True
    if mutation=="strict":bad["passes"]=True
    try:m.verify_kage_exception_report(bad)
    except SystemExit:pass
    else:raise AssertionError("invalid exception evidence accepted")
print("TENSEKAI_KAGE_EXACT_EXCEPTION_REPORT_TEST_OK")
