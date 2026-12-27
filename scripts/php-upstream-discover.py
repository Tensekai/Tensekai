#!/usr/bin/env python3
"""Resolve only stable official PHP patch releases. Never trust executable metadata."""
import datetime,json,os,pathlib,re,sys,urllib.request,urllib.error,urllib.parse
policy=json.loads(pathlib.Path("packaging/php-release-policy.json").read_text())
manual=os.getenv("REQUESTED_PHP_MINOR","").strip()
repo=os.environ["GITHUB_REPOSITORY"]
token=os.environ.get("GH_TOKEN","")
headers={"Accept":"application/vnd.github+json","User-Agent":"Tensekai-runtime-ci"}
if token:headers["Authorization"]="Bearer "+token
def get(url,api=False):
    req=urllib.request.Request(url,headers=headers if api else {"User-Agent":"Tensekai-runtime-ci"})
    with urllib.request.urlopen(req,timeout=30) as r:return json.load(r)
releases=get(f"https://api.github.com/repos/{repo}/releases?per_page=100",True)
published={r["tag_name"] for r in releases if not r["draft"]}
candidates=[]
for minor,rule in policy["minors"].items():
    if manual and minor!=manual:continue
    if not manual and not rule["automatic"]:continue
    data=get(f"https://www.php.net/releases/index.php?json&version={minor}")
    version=data["version"]
    if not re.fullmatch(re.escape(minor)+r"\.[0-9]+",version):
        raise SystemExit("Upstream release is not stable or does not match the minor")
    if minor not in data["supported_versions"]:
        # An EOL branch must not block supported branches or acquire false
        # security-maintenance status. Only explicit archival qualification is allowed.
        end=rule.get("upstream_security_end")
        if not end or datetime.date.today()<=datetime.date.fromisoformat(end):
            raise SystemExit(f"Unexpected upstream support status for PHP {minor}")
        if not manual:
            print(f"PHP {minor} is upstream EOL; skip automatic polling")
            continue
    filename="php-"+version+".tar.xz"
    source=[x for x in data["source"] if x["filename"]==filename]
    if len(source)!=1 or not re.fullmatch(r"[0-9a-f]{64}",source[0]["sha256"]):
        raise SystemExit("Missing exact published SHA256")
    tag=policy["release_tag_prefix"]+version
    if tag in published and not manual:continue
    marker="php-upstream-blocked-"+os.environ["GITHUB_SHA"]+"-"+version+"-"+source[0]["sha256"]
    if not manual:
        query=urllib.parse.urlencode({"name":marker,"per_page":100})
        attempts=get(f"https://api.github.com/repos/{repo}/actions/artifacts?{query}",True)
        if any(a["name"]==marker and not a["expired"] for a in attempts["artifacts"]):
            print(f"Previous failed exact PHP candidate {version}; wait for a new upstream source/core or manual request")
            continue
    earlier=[x for x in published if re.fullmatch(re.escape(policy["release_tag_prefix"]+minor)+r"\.[0-9]+",x)
             and int(x.rsplit(".",1)[1])<int(version.rsplit(".",1)[1])]
    baseline=max(earlier,key=lambda x:int(x.rsplit(".",1)[1])) if earlier else rule["baseline_tag"]
    candidates.append((version,source[0]["sha256"],tag,baseline or "",minor,marker,tag in published))
if manual and manual not in policy["minors"]:raise SystemExit("Unknown PHP minor")
# One exact build per automatic execution avoids matrix artifact collision.
with open(os.environ["GITHUB_OUTPUT"],"a") as out:
    if not candidates:
        out.write("found=false\n")
    else:
        version,sha,tag,baseline,minor,marker,already=candidates[0]
        for k,v in {"found":"true","version":version,"sha256":sha,"tag":tag,"baseline":baseline,"minor":minor,"marker":marker,"already_published":str(already).lower()}.items():
            out.write(f"{k}={v}\n")
        print(f"Official upstream PHP {version}; baseline={baseline or 'not yet qualified'}")
