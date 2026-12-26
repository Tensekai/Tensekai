#!/usr/bin/env python3
"""Disposable native startup validation of the reviewed portable subset."""
import os,pathlib,subprocess,tempfile
ROOT=pathlib.Path(__file__).resolve().parents[1]
assert os.geteuid()!=0
for binary,version in [(ROOT/'target/php84/release/tensekai-runtime','8.4.28'),(ROOT/'target/release/tensekai-runtime','8.5.13')]:
    with tempfile.TemporaryDirectory() as td:
        p=pathlib.Path(td)
        (p/'php.ini').write_text('memory_limit=777M\n')
        env=dict(os.environ,PHPRC=td,PHP_INI_SCAN_DIR=td)
        def run(body,ver=version):
            return subprocess.run([str(binary),'--ini-check',ver],input=body,text=True,capture_output=True,cwd=td,env=env,timeout=15)
        r=run('memory_limit=256M\nprecision=12\ndate.timezone=Asia/Tokyo\ndisplay_errors=Off\nlog_errors=On\n')
        assert r.returncode==0 and r.stdout.strip()=='TENSEKAI_INI_CHECK_OK',(r.stdout,r.stderr)
        for invalid in ['','extension=/tmp/forbidden.so\n','auto_prepend_file=/tmp/forbidden.php\n','memory_limit=garbage\n','precision=12\nprecision=14\n','date.timezone=Invalid/Timezone\n','memory_limit=1M\n[PATH=/tmp]\nprecision=12\n']:
            r=run(invalid)
            assert r.returncode!=0,(invalid,r.stdout,r.stderr)
            assert 'TENSEKAI_INI_CHECK_OK' not in r.stdout
        assert run('precision=12\n','0.0.0').returncode!=0
        assert run(';'+('a'*65536)).returncode!=0
        print(f'{version}: native portable startup validation passed',flush=True)
