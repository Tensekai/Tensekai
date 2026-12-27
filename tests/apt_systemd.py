#!/usr/bin/env python3
"""Real package/systemd smoke test, only on a disposable GitHub-hosted VM."""
import hashlib,http.client,json,os,pathlib,shutil,subprocess,tempfile,time
assert os.geteuid()==0 and os.environ.get("TENSEKAI_DISPOSABLE_CI")=="1"
ROOT=pathlib.Path(__file__).resolve().parents[1]
deb1=ROOT/"dist/tensekai_0.0.1_amd64.deb"
deb2=ROOT/"dist/tensekai_0.0.2_amd64.deb"
paths=[pathlib.Path(x) for x in ("/etc/tensekai","/var/lib/tensekai","/var/lib/tensekai-runtime","/opt/tensekai",
    "/usr/bin/tensekai","/usr/local/bin/tensekai","/usr/lib/tensekai",
    "/usr/lib/systemd/system/tensekai.service","/etc/systemd/system/tensekai.service","/var/www/tensekai")]
assert not any(os.path.lexists(p) for p in paths), "nonempty host; refuse fixture"
def run(*args):
    result=subprocess.run(list(map(str,args)),text=True,capture_output=True,timeout=400)
    if result.returncode!=0:
        print(f"FAILED {args}: {result.returncode}\n{result.stdout}\n{result.stderr}",flush=True)
        result.check_returncode()
    return result.stdout.strip()
def systemctl(*args): return run("/usr/bin/systemctl",*args)
def get():
    c=http.client.HTTPConnection("127.0.0.1",18243,timeout=3)
    try:
        c.request("GET","/",headers={"Host":"fixture.test"})
        r=c.getresponse()
        assert r.status==200,r.status
        return json.loads(r.read())
    finally:c.close()
def ready():
    assert systemctl("is-active","tensekai.service")=="active"
    return int(systemctl("show","-p","MainPID","--value","tensekai.service"))
installed=False
with tempfile.TemporaryDirectory(prefix="tensekai-apt-ci-",dir="/var/lib") as td:
    base=pathlib.Path(td);base.chmod(0o755)
    try:
        run("namei","-l","/var/lib")
        run("apt-get","install","-y",deb1);installed=True
        config=pathlib.Path("/etc/tensekai")
        state=pathlib.Path("/var/lib/tensekai")
        sha=hashlib.sha256(pathlib.Path("/usr/lib/tensekai/release-manifest.json").read_bytes()).hexdigest()
        release=pathlib.Path("/var/lib/tensekai-runtime/releases")/sha
        assert (config/"master.toml").is_file()
        assert pathlib.Path("/var/www/tensekai/htdocs/index.html").is_file()
        assert systemctl("show","-p","ActiveState","--value","tensekai.service")=="inactive"
        app=base/"app";(app/"public").mkdir(parents=True)
        script=app/"public/index.php"
        script.write_text('<?php echo json_encode(["version"=>PHP_VERSION,"pid"=>getmypid()]);')
        uid=24143
        for p in (app,app/"public",script):os.chown(p,uid,uid)
        app.chmod(0o700);(app/"public").chmod(0o700);script.chmod(0o600)
        ini=config/"site.ini";ini.write_text("memory_limit=128M\n");ini.chmod(0o644)
        worker=config/"site.toml"
        worker.write_text(f'[server]\nlisten="127.0.0.1:18243"\nphp_threads=2\nmax_inflight=16\nhosts=["fixture.test"]\n[application]\nroot={json.dumps(str(app))}\n[php]\nini={json.dumps(str(ini))}\n')
        os.chown(worker,0,uid);worker.chmod(0o640)
        cfg=config/"master.toml"
        cfg.write_text(f'''listen="127.0.0.1:18243"
isolate_users=true
restart_workers=true
cgroup_parent="/sys/fs/cgroup/system.slice/tensekai.service/sites"
process_state_dir="/var/lib/tensekai/processes"
[runtimes.php85]
binary={json.dumps(str(release/"tensekai-runtime"))}
php_version="8.5.13"
[[sites]]
hosts=["fixture.test"]
runtime_id="php85"
config={json.dumps(str(worker))}
uid={uid}
gid={uid}
[sites.limits]
cpu_millis=1000
memory_mib=512
pids_max=64
''')
        cfg.chmod(0o600)
        systemctl("enable","--now","tensekai.service")
        first=ready()
        assert get()["version"]=="8.5.13"
        assert pathlib.Path("/sys/fs/cgroup/system.slice/tensekai.service/supervisor/cgroup.procs").read_text().strip()==str(first)
        (state/"processes/fixture-state").write_text("preserve")
        before=cfg.read_bytes()
        run("apt-get","install","-y",deb2)
        second=ready()
        assert first!=second and get()["version"]=="8.5.13"
        assert cfg.read_bytes()==before and (state/"processes/fixture-state").read_text()=="preserve"
        assert not (state/".apt-restart-needed").exists()
        systemctl("restart","tensekai.service")
        assert ready()!=second and get()["version"]=="8.5.13"
        run("dpkg","-r","tensekai");installed=False
        assert cfg.read_bytes()==before and (state/"processes/fixture-state").read_text()=="preserve"
        assert release.is_dir()
        print("TENSEKAI_APT_SYSTEMD_OK",flush=True)
    except Exception:
        subprocess.run(["journalctl","-u","tensekai.service","--no-pager","-n","150"],check=False)
        raise
    finally:
        # Only on the preflight-clean disposable VM. Never use this in production.
        if installed or pathlib.Path("/usr/lib/tensekai").exists():subprocess.run(["dpkg","-r","tensekai"],check=False)
        subprocess.run(["systemctl","stop","tensekai.service"],check=False)
        subprocess.run(["systemctl","disable","tensekai.service"],check=False)
        for path in ("/etc/tensekai","/var/lib/tensekai","/var/lib/tensekai-runtime","/var/www/tensekai"):
            p=pathlib.Path(path)
            if p.is_dir() and not p.is_symlink():shutil.rmtree(p)
        subprocess.run(["userdel","tensekai-default"],check=False)
        subprocess.run(["systemctl","daemon-reload"],check=False)
