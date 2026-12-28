#!/usr/bin/env python3
"""Fail-closed final qualification evidence across core and native-only retries.

A failed CI is never silently reclassified as successful. The only accepted
split here is the named native-distro build-environment repair with an equal
runtime source fingerprint and its own complete native qualification run.
"""
import argparse,hashlib,io,json,pathlib,re,statistics,zipfile,subprocess as sp
REPO="Tensekai/Tensekai"
CORE_WORKFLOW=".github/workflows/release-final-qualification.yml"
NATIVE_WORKFLOW=".github/workflows/native-distro-env-retry.yml"
NATIVE_DIRECT_WORKFLOW=".github/workflows/native-distro-final-transaction-retry.yml"
NATIVE_DIRECT_PATHS={NATIVE_DIRECT_WORKFLOW,".github/workflows/native-distro-final-packages.yml","tests/native-distro-package.py"}
APPIMAGE_WORKFLOW=".github/workflows/final-appimage-env-retry.yml"
APPIMAGE_REPAIR_PATHS={".github/workflows/final-appimage-qualification.yml",APPIMAGE_WORKFLOW}
KAGE_REPLICATION_WORKFLOW=".github/workflows/kage-plus-final-replication.yml"
KAGE_REPLICATION_PATHS={KAGE_REPLICATION_WORKFLOW,"scripts/kage-plus-replication-report.py"}
RUNTIME_PATHS=("src","native","engine","master","Cargo.toml","Cargo.lock","build.rs","php.ini")
NATIVE_REPAIR_PATHS={"scripts/probe-product-pgo.sh",".github/workflows/native-distro-env-retry.yml",
    ".github/workflows/native-distro-pgo.yml",".github/workflows/native-distro-load-driver-preflight.yml",
    "packaging/native-distro/Fedora.PGO.Dockerfile","packaging/native-distro/Arch.PGO.Dockerfile",
    "scripts/native-pgo-load-smoke.sh"}
PHPS=("8.1.34","8.2.37","8.3.38","8.4.29","8.5.14","8.6.1")
OTHER=tuple(v for v in PHPS if v!="8.5.14")
FRAMEWORKS=(("8.1.34","symfony"),("8.2.37","symfony"),("8.3.38","symfony"),("8.4.29","symfony"),
            ("8.2.37","laravel"),("8.3.38","laravel"),("8.4.29","laravel"),("8.5.14","symfony"),
            ("8.6.1","symfony"),("8.5.14","laravel"),("8.6.1","laravel"))
AREAS=("static-access","tenant-lifecycle","tls","http3","private-delivery")

def git(*args):
    return sp.check_output(["git",*args],timeout=30)
def api(path):
    return json.loads(sp.check_output(["gh","api",path],text=True,timeout=45))
def pages(path,key):
    data=json.loads(sp.check_output(["gh","api","--paginate","--slurp",path],text=True,timeout=60))
    return [item for page in data for item in page[key]]
def fail(message):
    raise SystemExit(message)
def require(condition,message):
    if not condition:fail(message)

def run_info(runid,sha,workflow):
    info=api(f"repos/{REPO}/actions/runs/{runid}")
    require(info["head_sha"]==sha,f"wrong source on run {runid}")
    require(info["status"]=="completed",f"run {runid} not completed")
    require(info["path"].split("@")[0]==workflow,f"wrong workflow on run {runid}")
    jobs=pages(f"repos/{REPO}/actions/runs/{runid}/jobs?per_page=100&filter=latest","jobs")
    require(len({j["name"] for j in jobs})==len(jobs),f"ambiguous job names on {runid}")
    arts=pages(f"repos/{REPO}/actions/runs/{runid}/artifacts?per_page=100","artifacts")
    return info,jobs,arts

def jobset(jobs,pred,label,count):
    this=[j for j in jobs if pred(j["name"])]
    require(len(this)==count,f"{label}: {len(this)} not {count}")
    for job in this:
        require(job["status"]=="completed" and job["conclusion"]=="success",
                f"{label}: {job['name']} is {job['conclusion']}")
    return this

def exact(jobs,name):
    return jobset(jobs,lambda n:n==name,name,1)
def prefix(jobs,p,n):
    return jobset(jobs,lambda s:s.startswith(p),p,n)
def keyed(jobs,p,keys):
    result=prefix(jobs,p,len(keys))
    for tokens in keys:
        require(sum(all(t in j["name"] for t in tokens) for j in result)==1,f"missing or ambiguous {p} {tokens}")
    return result

def verify_core(jobs,appimage_retry=False,kage_replication=False):
    expected=[]
    for name in ("verified-source","inventory / rustsec","inventory / php","canonical / tokenize","canonical / preflight","canonical / build",
                 "canonical / plain-maseki","canonical / routing-rules","public-managed / native-ingress","apt / package","apt / native-tls",
                 "apt / signed-apt-and-timer"):
        expected+=exact(jobs,name)
    if not appimage_retry:expected+=exact(jobs,"appimage / image")
    for p in ("canonical / declared-stream (","canonical / native-shutdown (","canonical / native-session ("):
        expected+=keyed(jobs,p,[("laravel",),("symfony",)])
    expected+=keyed(jobs,"canonical / mixed (",[("laravel",)])
    expected+=keyed(jobs,"other-php / native (",[(v,) for v in OTHER])
    kage_names=("matched-symfony","wide-laravel") if kage_replication else ("matched-laravel","matched-symfony","wide-laravel")
    kage_jobs=[j for j in jobs if not(kage_replication and j["name"].startswith("kage-plus / matched (matched-laravel,"))]
    expected+=keyed(kage_jobs,"kage-plus / matched (",[(s,) for s in kage_names])
    expected+=keyed(jobs,"protected / protected (",[(v,) for v in AREAS])
    expected+=keyed(jobs,"php-plain / plain-maseki (",[(v,) for v in OTHER])
    expected+=keyed(jobs,"frameworks / native (",FRAMEWORKS)
    expected+=keyed(jobs,"docker / images (",[(v,) for v in PHPS])
    require(len(expected)==55-int(appimage_retry)-int(kage_replication),f"core gate count {len(expected)}")
    return expected

def verify_native(jobs,has_repair,direct_retry=False):
    expected=exact(jobs,"unchanged-core") if has_repair else []
    expected+=keyed(jobs,"native-pgo / native-pgo (",[(d,) for d in ("arch","fedora44")])
    expected+=keyed(jobs,"native-packages / package (",[(d,) for d in ("arch","fedora44")])
    transaction_jobs=[j for j in jobs if not(direct_retry and j["name"].startswith("native-packages / transaction (") and ", direct)" in j["name"])]
    expected+=keyed(transaction_jobs,"native-packages / transaction (",[(d,t) for d in ("arch","fedora44") for t in (("signed-repository",) if direct_retry else ("direct","signed-repository"))])
    return expected

def verify_original_completion(info,jobs,verified,repaired):
    good={j["name"] for j in verified}
    require(not (good & repaired),"repaired job also classified as green")
    require(len(jobs)==len({j["name"] for j in jobs}),"ambiguous original final jobs")
    require({j["name"] for j in jobs}==good|repaired,"unexpected or missing original final jobs")
    require(all(j["status"]=="completed" for j in jobs),"original final jobs incomplete")
    failures={j["name"] for j in jobs if j["conclusion"]!="success"}
    require(failures==repaired,"uncovered original final failure")
    require(all(j["conclusion"]=="failure" for j in jobs if j["name"] in repaired),"replacement requires a failed original job")
    require(info["conclusion"]==("failure" if repaired else "success"),"original final run conclusion inconsistent with verified gates")

def artifact_list(arts,names):
    result=[]
    for name in names:
        found=[a for a in arts if a["name"]==name and not a["expired"] and a["size_in_bytes"]>0]
        require(len(found)==1,f"artifact missing or ambiguous: {name}")
        x=found[0];result.append({k:x.get(k) for k in ("id","name","size_in_bytes","digest","expires_at")})
    return result

def fingerprint(sha):
    return hashlib.sha256(git("ls-tree","-r","-z",sha,"--",*RUNTIME_PATHS)).hexdigest()
def view(j):
    return {k:j.get(k) for k in ("id","name","status","conclusion","html_url")}

# One measured, owner-approved performance-only exception. It is not inherited
# by subsequent commits, runs, versions, or any functional/security failure.
KAGE_EXCEPTION_SCOPE=("94bfb2e3c7aabfb1c1f5734f1cc2419aa1bdbd44",52227878526,
                      "3ac7529ab127e1eed484e92091bca18e583e7cd6",52233508078)
KAGE_EXCEPTION_ARTIFACT=18025652525
KAGE_EXCEPTION_DIGEST="0c61461dcb855594fcd9a46275d37af3a13668c859831d7d96a489cbd1ef7c0b"
def verify_kage_exception_report(report):
    require(report.get("passes") is False,"exception applies only to the failed strict report")
    blocks=report["blocks"]
    require(set(blocks)=={"original","replication-a","replication-b"},"unexpected replication blocks")
    require([blocks[k]["within_performance_budget"] for k in ("original","replication-a","replication-b")]==[False,False,True],"unexpected individual results")
    rows=report["pooled"]
    require([row["route"] for row in rows]==["/probe?bench=1","/db/user"],"unexpected benchmark routes")
    for row in rows:
        pairs=row["pairs"]
        require(len(pairs)==15,"missing paired measurements")
        for key in ("rps_ratio","p99_ratio","pss_ratio"):
            require(all(isinstance(x[key],(int,float)) and 0<x[key]<10 for x in pairs),"invalid paired measurement")
            require(statistics.median(x[key] for x in pairs)==row[key],"inconsistent pooled ratio")
        require(row["rps_ratio"]>=.99 and row["p99_ratio"]<=1.10 and row["pss_ratio"]<.8,"pooled measurements exceed original budget")
    return [{k:row[k] for k in ("route","rps_ratio","p99_ratio","pss_ratio")} for row in rows]

def verify_kage_exception(args,info,jobs,artifacts,original):
    require((args.core_sha,args.core_run,args.kage_sha,args.kage_run)==KAGE_EXCEPTION_SCOPE,"exception scope mismatch")
    require(original["id"]==161516608511,"wrong original failed job")
    require(info["conclusion"]=="failure","unexpected replication conclusion")
    require({j["id"]:j["conclusion"] for j in jobs}=={161526465318:"failure",161526465574:"success",161530871736:"failure"},"unexpected replication job outcome")
    require(all(j["status"]=="completed" for j in jobs),"replication incomplete")
    for job in jobs:
        failed=[s["name"] for s in job["steps"] if s["conclusion"]=="failure"]
        expected={161526465318:["Exact candidate, longer matched or all-world workload"],161526465574:[],161530871736:["Run python3 scripts/kage-plus-replication-report.py evidence report"]}[job["id"]]
        require(failed==expected,"unexpected failure step")
    found=artifact_list(artifacts,["kage-plus-replication-report"])[0]
    require(found["id"]==KAGE_EXCEPTION_ARTIFACT and found["digest"]=="sha256:"+KAGE_EXCEPTION_DIGEST,"unexpected report artifact")
    archive=sp.check_output(["gh","api",f"repos/{REPO}/actions/artifacts/{KAGE_EXCEPTION_ARTIFACT}/zip"],timeout=45)
    require(hashlib.sha256(archive).hexdigest()==KAGE_EXCEPTION_DIGEST,"replication artifact digest mismatch")
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        require(z.namelist()==["report.json"],"unexpected report archive")
        report=json.loads(z.read("report.json"))
    return {"scope":"performance only; original strict gate failed; owner accepted measured tradeoff on 2026-12-28",
            "strict_gate_passed":False,"pooled":verify_kage_exception_report(report),"artifact":found,
            "replication_jobs":[view(j) for j in jobs]}

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--core-run",required=True,type=int)
    parser.add_argument("--core-sha",required=True)
    parser.add_argument("--native-run",type=int)
    parser.add_argument("--native-sha")
    parser.add_argument("--appimage-run",type=int)
    parser.add_argument("--appimage-sha")
    parser.add_argument("--kage-run",type=int)
    parser.add_argument("--kage-sha")
    parser.add_argument("--kage-approved-exception",action="store_true")
    parser.add_argument("--native-direct-run",type=int)
    parser.add_argument("--native-direct-sha")
    parser.add_argument("--output",required=True)
    args=parser.parse_args()
    require(re.fullmatch(r"[0-9a-f]{40}",args.core_sha),"invalid core SHA")
    require((args.native_run is None)==(args.native_sha is None),"native run and source must be provided together")
    core_info,core_jobs,core_arts=run_info(args.core_run,args.core_sha,CORE_WORKFLOW)
    require((args.appimage_run is None)==(args.appimage_sha is None),"AppImage run and SHA must be paired")
    require((args.kage_run is None)==(args.kage_sha is None),"Kage replication run and SHA must be paired")
    good_core=verify_core(core_jobs,args.appimage_run is not None,args.kage_run is not None)
    require(not args.kage_approved_exception or args.kage_run is not None,"exception requires exact replication evidence")
    kage_evidence=None
    if args.kage_run is not None:
        require(re.fullmatch(r"[0-9a-f]{40}",args.kage_sha),"invalid Kage replication SHA")
        require(sp.run(["git","merge-base","--is-ancestor",args.core_sha,args.kage_sha]).returncode==0,"Kage replication not a descendant")
        changed=set(git("diff","--name-only",args.core_sha,args.kage_sha).decode().splitlines())
        require(changed==KAGE_REPLICATION_PATHS,"unexpected Kage replication inputs")
        require(fingerprint(args.kage_sha)==fingerprint(args.core_sha),"Kage runtime inputs differ")
        old=[j for j in core_jobs if j["name"].startswith("kage-plus / matched (matched-laravel,")]
        require(len(old)==1 and old[0]["conclusion"]=="failure","Kage replication requires original failed gate")
        ki,kj,ka=run_info(args.kage_run,args.kage_sha,KAGE_REPLICATION_WORKFLOW)
        exception=None
        if args.kage_approved_exception:
            exception=verify_kage_exception(args,ki,kj,ka,old[0])
            qualified=[]
        else:
            require(ki["conclusion"]=="success","Kage replication not green")
            qualified=keyed(kj,"matched (",[(n,) for n in ("replication-a","replication-b")])+exact(kj,"pooled")
            require(len(kj)==3,"unexpected Kage replication jobs")
        require(str(args.core_run) in git("show",f"{args.kage_sha}:{KAGE_REPLICATION_WORKFLOW}").decode(),"Kage replication not linked to original artifact run")
        kage_evidence={"run":args.kage_run,"sha":args.kage_sha,"original":view(old[0]),"qualified":[view(j) for j in qualified],"approved_performance_exception":exception,"artifacts":artifact_list(ka,["kage-plus-release-replication-a","kage-plus-release-replication-b","kage-plus-replication-report"])}
    appimage_evidence=None
    if args.appimage_run is not None:
        require(re.fullmatch(r"[0-9a-f]{40}",args.appimage_sha),"invalid AppImage SHA")
        require(sp.run(["git","merge-base","--is-ancestor",args.core_sha,args.appimage_sha]).returncode==0,"AppImage repair not a descendant")
        changed=set(git("diff","--name-only",args.core_sha,args.appimage_sha).decode().splitlines())
        require(changed and changed<=APPIMAGE_REPAIR_PATHS,"unexpected AppImage repair inputs")
        require(fingerprint(args.appimage_sha)==fingerprint(args.core_sha),"AppImage runtime inputs differ")
        old=[j for j in core_jobs if j["name"]=="appimage / image"]
        require(len(old)==1 and old[0]["conclusion"]=="failure","AppImage retry requires original failed gate")
        ai,aj,aa=run_info(args.appimage_run,args.appimage_sha,APPIMAGE_WORKFLOW)
        require(ai["conclusion"]=="success","AppImage retry not green")
        qualified=exact(aj,"image")
        require(len(aj)==1,"unexpected AppImage retry jobs")
        # This repair workflow downloads and checks the original image archive and runs the identical test.
        require(str(args.core_run) in git("show",f"{args.appimage_sha}:{APPIMAGE_WORKFLOW}").decode(),"AppImage retry not linked to original artifact run")
        appimage_evidence={"run":args.appimage_run,"sha":args.appimage_sha,"original":view(old[0]),"qualified":view(qualified[0]),"artifacts":artifact_list(aa,["qualified-exact-appimage"])}
    core_names={j["name"] for j in good_core}
    if appimage_evidence:core_names.add("appimage / image")
    if kage_evidence:core_names.add(kage_evidence["original"]["name"])
    core_fp=fingerprint(args.core_sha)
    require((args.native_direct_run is None)==(args.native_direct_sha is None),"native direct retry run and SHA must be paired")
    native_direct_evidence=None
    if args.native_run is None:
        require(args.native_direct_run is None,"native direct retry requires native build run")
        native_info,native_jobs,native_arts=core_info,core_jobs,core_arts
        good_native=verify_native(native_jobs,False)
        # Original native jobs are already green. Only independently verified
        # named AppImage/Kage replacements can account for a red overall run.
        repaired={e["original"]["name"] for e in (appimage_evidence,kage_evidence) if e is not None}
        verify_original_completion(core_info,core_jobs,good_core+good_native,repaired)
        native_sha=args.core_sha
        original_native=[]
    else:
        require(re.fullmatch(r"[0-9a-f]{40}",args.native_sha),"invalid native SHA")
        native_sha=args.native_sha
        require(sp.run(["git","merge-base","--is-ancestor",args.core_sha,native_sha]).returncode==0,"native repair not a descendant")
        changed=set(git("diff","--name-only",args.core_sha,native_sha).decode().splitlines())
        require(changed and changed<=NATIVE_REPAIR_PATHS,f"unexpected native repair inputs: {changed}")
        require(fingerprint(native_sha)==core_fp,"native and canonical runtime sources differ")
        native_info,native_jobs,native_arts=run_info(args.native_run,native_sha,NATIVE_WORKFLOW)
        if args.native_direct_run is None:
            require(native_info["conclusion"]=="success","native repair run not green")
        else:
            require(native_info["conclusion"]=="failure","native direct retry requires original failed run")
            require(re.fullmatch(r"[0-9a-f]{40}",args.native_direct_sha),"invalid native direct retry SHA")
            require(sp.run(["git","merge-base","--is-ancestor",native_sha,args.native_direct_sha]).returncode==0,"native direct repair not a descendant")
            changed_direct=set(git("diff","--name-only",native_sha,args.native_direct_sha).decode().splitlines())
            require(changed_direct==NATIVE_DIRECT_PATHS,"unexpected native direct repair inputs")
            require(fingerprint(args.native_direct_sha)==core_fp,"native direct runtime differs")
            old=[j for j in native_jobs if j["name"].startswith("native-packages / transaction (") and ", direct)" in j["name"]]
            require(len(old)==2 and all(j["conclusion"]=="failure" for j in old),"missing original failed direct tests")
            di,dj,da=run_info(args.native_direct_run,args.native_direct_sha,NATIVE_DIRECT_WORKFLOW)
            require(di["conclusion"]=="success","native direct retry not green")
            qualified=keyed(dj,"transaction (",[(d,) for d in ("arch","fedora44")])
            require(len(dj)==2,"unexpected native direct retry jobs")
            require(str(args.native_run) in git("show",f"{args.native_direct_sha}:{NATIVE_DIRECT_WORKFLOW}").decode(),"native direct retry not linked to package artifacts")
            native_direct_evidence={"run":args.native_direct_run,"sha":args.native_direct_sha,"original":[view(j) for j in old],"qualified":[view(j) for j in qualified]}
        good_native=verify_native(native_jobs,True,native_direct_evidence is not None)
        native_names={j["name"] for j in good_native}
        if native_direct_evidence:native_names.update(j["name"] for j in native_direct_evidence["original"])
        require({j["name"] for j in native_jobs}==native_names,"unexpected native repair jobs")
        original_native=[j for j in core_jobs if j["name"] not in core_names]
        require(all(j["name"].startswith(("native-pgo / ","native-packages / ")) or (j["name"]=="native-packages" and j["conclusion"]=="skipped") for j in original_native),
                "an unqualified non-native area is present")
        require(len([j for j in original_native if j["name"].startswith("native-pgo / native-pgo (")])==2,
                "missing original native build evidence")
        require(core_info["conclusion"]=="failure","repair only applies to an original failed run")
    core_artifacts=artifact_list(core_arts,["packaged-unified-release","probe-owner-pgo-runtime","security-dependency-inventory",
         "php-security-support-inventory","final-debian-candidates","candidate-tensekai-appimage"]+
         [f"php-minor-pgo-package-{v}" for v in OTHER]+[f"docker-candidate-{v}" for v in PHPS]+
         [f"protected-release-{a}" for a in AREAS])
    native_artifacts=artifact_list(native_arts,[f"native-pgo-{d}" for d in ("arch","fedora44")]+[f"final-native-candidate-{d}" for d in ("arch","fedora44")])
    proof={"native_direct_retry":native_direct_evidence,"kage_replication":kage_evidence,"appimage_retry":appimage_evidence,"qualification":("all functional, security and other gates green; exact Kage+ performance-only exception approved" if args.kage_approved_exception else "all expected gates green across verified equivalent runtime inputs"),
           "core_run":args.core_run,"core_sha":args.core_sha,"native_run":args.native_run or args.core_run,"native_sha":native_sha,
           "runtime_source_fingerprint":core_fp,"core_jobs":[view(j) for j in good_core],
           "native_jobs":[view(j) for j in good_native],"superseded_native_jobs":[view(j) for j in original_native],
           "core_artifacts":core_artifacts,"native_artifacts":native_artifacts}
    path=pathlib.Path(args.output);path.parent.mkdir(parents=True,exist_ok=True);path.write_text(json.dumps(proof,indent=2,sort_keys=True)+"\n")
    print("TENSEKAI_RELEASE_QUALIFICATION_AGGREGATE_OK",core_fp,len(good_core)+int(appimage_evidence is not None)+int(kage_evidence is not None),len(good_native)+(2 if native_direct_evidence else 0))

if __name__=="__main__":
    main()
