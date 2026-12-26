#!/usr/bin/env python3
"""Candidate-only lower-case runtime and native ABI naming migration."""
import pathlib,re,subprocess
root=pathlib.Path(__file__).resolve().parent.parent
paths=[p for p in subprocess.check_output(['git','ls-files','-z'],cwd=root).decode().split('\0') if p]
exempt={'scripts/audit-nomenclature.py','scripts/plan-nomenclature.py','scripts/migrate-runtime-prefix.py','scripts/migrate-runtime-symbols.py',
        'tests/public_php_cli.sh','src/routing.rs','benchmarks/plain-php-maseki.py'}
fixtures={'experiments/isekai-memory/laravel.php','experiments/isekai-memory/symfony.php'}
def live(p):
    return (p not in exempt and (p.startswith(('src/','native/','master/src/','adapters/runtime/','compat/','tests/','scripts/','docs/manual/','deployment/','applications/','examples/','extensions/')) or p in fixtures or p in ('Cargo.toml','master/Cargo.toml','build.rs','ROADMAP.md')))
def names(s):
    for a,b in [('phrunner-master-linux-x86_64','tensekai-kami-linux-x86_64'),('phrunner-linux-x86_64','tensekai-linux-x86_64'),
                ('phrunner-master','tensekai-kami'),('phrunner.toml','tensekai.toml'),('phrunner.php','tensekai.php'),
                ('.phrunner-generation','.tensekai-generation'),('phrunner::','tensekai_runtime::'),
                ('PHRUNNER-HANDOFF','TENSEKAI-HTTP-HANDOFF'),('SAKER-HANDOFF','TENSEKAI-KAMI-HANDOFF'),
                ('phrunner_','tensekai_'),('saker_','tensekai_'),('saker-test-','tensekai-test-'),
                ('sakerphp','tensekai'),('sakerserver','tensekai'),('PHrunner','Tensekai'),('Franner','Tensekai')]:
        s=s.replace(a,b)
    s=re.sub(r'(?<![A-Za-z0-9_])phrunner(?![A-Za-z0-9_])','tensekai-runtime',s)
    s=re.sub(r'(?<![A-Za-z0-9_])saker(?![A-Za-z0-9_])','tensekai',s)
    s=re.sub(r'(?<![A-Za-z0-9_])Saker(?![A-Za-z0-9_])','Tensekai',s)
    return s
changes=[]
for p in paths:
    if not live(p):continue
    f=root/p
    try:old=f.read_text(encoding='utf-8')
    except (OSError,UnicodeDecodeError):continue
    # Remove aliases before both old spellings converge to the same symbol.
    if p=='native/bridge.c':
        old=re.sub(r'^\s*PHP_FALIAS\(saker_(?:run_once|on_request),[^\n]+\)\s*\n','\n',old,flags=re.M)
        old=old.replace('(!zend_string_equals_literal_ci(Z_STR_P(name),"saker_on_request")&&\n        !zend_string_equals_literal_ci(Z_STR_P(name),"phrunner_on_request"))','!zend_string_equals_literal_ci(Z_STR_P(name),"phrunner_on_request")')
    if p=='compat/phrunner.php':
        old=old.split('// Public Saker names, also usable with older native runtimes via this helper.')[0].rstrip()+'\n'
    new=names(old)
    if p=='native/bridge.c':
        new=new.replace('php_embed_module.name="tensekai-runtime";','php_embed_module.name="tensekai";')
    if p=='tests/classic_pgo_gate.py':new=new.replace('data["sapi"] == "tensekai-runtime"','data["sapi"] == "tensekai"')
    if p in ('scripts/build.sh','scripts/probe-product-pgo.sh'):
        new=new.replace('ab1cf6c9452dc5c35c3d5698d962fd2f8ae699f5','cd224ecd3b0ef20dbfd625c4b37e335d88efbfef')
    # Bare executable/CLI paths already renamed, avoid accidental crate name
    # replacement inside new target names. Preserve actual generated outputs.
    if new!=f.read_text(encoding='utf-8'):
        f.write_text(new,encoding='utf-8');changes.append(p)
# Rename tracked live file paths, not historical benchmark-preflight artifacts.
for p in paths:
    if not live(p):continue
    if p.startswith(('deployment/','tests/fixtures/','compat/')) and re.search(r'phrunner|saker',p):
        dest=names(p)
        if dest!=p:
            x=root/dest;x.parent.mkdir(parents=True,exist_ok=True)
            (root/p).rename(x)
# Prefer the semantically named roadmap; old tag keeps original.
old=root/'docs/SAKER-NATIVE-ROADMAP.md';new=root/'docs/TENSEKAI-NATIVE-ROADMAP.md'
if old.exists():
    new.write_text(names(old.read_text()));old.unlink()
p=root/'ROADMAP.md';p.write_text(p.read_text().replace('SAKER-NATIVE-ROADMAP.md','TENSEKAI-NATIVE-ROADMAP.md'))
for name in ('ROADMAP.md','scripts/probe-product-pgo.sh'):
    p=root/name; text=p.read_text(); p.write_text('\n'.join(line.rstrip() for line in text.split('\n')))
print('SYMBOL_NAMESPACE_CHANGED_FILES',len(changes))
for p in changes:print(p)
