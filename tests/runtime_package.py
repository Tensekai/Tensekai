#!/usr/bin/env python3
"""Pinned native runtime package checks, with no publication or request work."""
import hashlib,os,pathlib,platform,shutil,subprocess,tempfile
ROOT=pathlib.Path(__file__).resolve().parents[1]
MASTER=ROOT/'target/master/release/tensekai-kami'
assert os.geteuid()==0
def sha(path):return hashlib.sha256(path.read_bytes()).hexdigest()
with tempfile.TemporaryDirectory(prefix='tensekai-package-',dir='/var/lib') as td:
    base=pathlib.Path(td);base.chmod(0o755)
    for version,binary in [('8.4.28',ROOT/'target/php84/release/tensekai-runtime'),('8.5.13',ROOT/'target/release/tensekai-runtime')]:
        directory=base/version;directory.mkdir(mode=0o755)
        runtime=directory/'runtime';shutil.copyfile(binary,runtime);runtime.chmod(0o555)
        defaults=directory/'defaults.ini';defaults.write_text('memory_limit=256M\nprecision=14\ndate.timezone=UTC\n')
        manifest=directory/'manifest.toml'
        original=f'schema=1\nphp_version="{version}"\narchitecture="{platform.machine()}"\nbinary_sha256="{sha(runtime)}"\ndefaults_sha256="{sha(defaults)}"\n'
        manifest.write_text(original)
        def run(digest=None):
            return subprocess.run([str(MASTER),'runtime-package-check',str(manifest),digest or sha(manifest)],capture_output=True,text=True,timeout=20)
        r=run();assert r.returncode==0 and 'TENSEKAI_RUNTIME_PACKAGE_VERIFIED' in r.stdout,(r.stdout,r.stderr)
        assert run('0'*64).returncode!=0
        defaults.write_text('memory_limit=999M\n')
        r=run();assert r.returncode!=0 and 'defaults checksum mismatch' in r.stderr,r.stderr
        defaults.write_text('memory_limit=256M\nprecision=14\ndate.timezone=UTC\n')
        manifest.write_text(original.replace(version,'0.0.0'))
        assert run().returncode!=0
        manifest.write_text(original.replace(sha(runtime),'0'*64))
        r=run();assert r.returncode!=0 and 'binary checksum mismatch' in r.stderr,r.stderr
        defaults.write_text('memory_limit=256M\nunknown_tensekai_directive=1\n')
        manifest.write_text(original.replace(original.split('defaults_sha256="')[1].split('"')[0],sha(defaults)))
        r=run();assert r.returncode!=0 and 'unregistered directives' in r.stderr,r.stderr
        defaults.write_text('memory_limit=256M\nprecision=14\ndate.timezone=UTC\n');manifest.write_text(original)
        runtime.chmod(0o755)
        assert run().returncode!=0
        runtime.chmod(0o555)
        assert run().returncode==0
    # Verify actual build-generated schema-2 artifacts under protected paths.
    for version,wrong_version in [('8.4.28','8.5.13'),('8.5.13','8.4.28')]:
        source=ROOT/f'dist/runtime-php-{version}-linux-x86_64'
        directory=base/f'v2-{version}';shutil.copytree(source,directory)
        directory.chmod(0o755)
        manifest=directory/'manifest.toml';manifest.chmod(0o644)
        cli=directory/'php-cli'
        original=manifest.read_text()
        def check():
            return subprocess.run([str(MASTER),'runtime-package-check',str(manifest),sha(manifest)],capture_output=True,text=True,timeout=30)
        r=check();assert r.returncode==0 and 'cli=true' in r.stdout,(r.stdout,r.stderr)
        original_cli=sha(cli)
        # A digest-correct CLI from the wrong PHP version must be rejected
        # by native unprivileged startup verification, not just checksum.
        cli.chmod(0o755)
        shutil.copyfile(ROOT/f'dist/runtime-php-{wrong_version}-linux-x86_64/php-cli',cli)
        cli.chmod(0o555)
        manifest.write_text(original.replace(original_cli,sha(cli)))
        r=check();assert r.returncode!=0 and 'PHP CLI version' in r.stderr,r.stderr
        manifest.write_text(original)
        r=check();assert r.returncode!=0 and 'binary checksum mismatch' in r.stderr,r.stderr
        manifest.write_text(original.replace('schema=2','schema=1'))
        assert check().returncode!=0
        cli.unlink()
        manifest.write_text(original)
        assert check().returncode!=0
print('TENSEKAI_RUNTIME_PACKAGE_OK exact binary, PHP version, architecture, defaults, CLI companion integrity and immutable mode',flush=True)
