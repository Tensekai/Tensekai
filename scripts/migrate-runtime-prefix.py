#!/usr/bin/env python3
"""Candidate-only migration of reviewed old uppercase runtime/log namespace.

Historical benchmark scripts that run frozen pre-rename binaries are intentionally
not rewritten: they belong to the checkpoint's diagnostic side, not the shipped
runtime. New PGO and release gates use the canonical namespace.
"""
import pathlib,re,subprocess
root=pathlib.Path(__file__).resolve().parent.parent
paths=[p for p in subprocess.check_output(['git','ls-files','-z'],cwd=root).decode().split('\0') if p]
active_workflows={'.github/workflows/stage19-packaged-release.yml'}
historical_fixtures={'experiments/isekai-memory/laravel.php','experiments/isekai-memory/symfony.php'}
exempt_scripts={'scripts/audit-nomenclature.py','scripts/plan-nomenclature.py','scripts/migrate-runtime-prefix.py'}
def live(p):
    return ((p.startswith(('src/','native/','master/src/','adapters/runtime/','compat/','tests/','scripts/','docs/manual/')) and p not in exempt_scripts) or p in active_workflows or p in historical_fixtures)
changes=[]
for p in paths:
    if not live(p):continue
    path=root/p
    try:old=path.read_text(encoding='utf-8')
    except (UnicodeDecodeError,OSError):continue
    # The initial-TLS flag and the log label are distinct identities.
    new=old.replace('SAKER_INITIAL_TLS_PENDING','TENSEKAI_INITIAL_TLS_PENDING_LOG').replace('PHRUNNER_','TENSEKAI_').replace('SAKER_','TENSEKAI_')
    if new!=old:path.write_text(new,encoding='utf-8');changes.append(p)
# The old prefix rule allowed only the former branded namespace. The new
# namespace already contains privileged private selectors. Do not widen
# operator-controlled sites.env, even if the operator can edit root config.
p=root/'master/src/supervisor.rs';s=p.read_text()
needle='if site.env.keys().any(|k|!k.starts_with("TENSEKAI_")||matches!(k.as_str(),'
start=s.index(needle)
end=s.index(')){return Err("invalid worker env key".into())}',start)+2
s=s[:start]+'if site.env.keys().any(|k|!approved_worker_env(k))'+s[end:]
helper=r'''
// Namespaced operator settings only. Internal CI, snapshot, scheduler,
// runtime, descriptor and handoff flags are never accepted via sites.env.
// Indexed pool validation still runs in the worker and checks valid ranges,
// contiguous indices, profile identity and total limits.
fn approved_worker_env(key:&str)->bool{
    if key.starts_with("TENSEKAI_APP_"){return true}
    match key {
        "TENSEKAI_DB_POOL_MAX_TOTAL"|"TENSEKAI_MYSQL_POOL_COUNT"|"TENSEKAI_PG_POOL_COUNT"|
        "TENSEKAI_PG_POOL_DSN"|"TENSEKAI_PG_POOL_SIZE"|"TENSEKAI_NATIVE_MYSQL"|
        "TENSEKAI_NATIVE_PHYSICAL"|"TENSEKAI_NATIVE_LEGACY_HANDSHAKE"|"TENSEKAI_NATIVE_BATCH_RESET"|
        "TENSEKAI_NATIVE_MYSQL_SYNC_RESET"|"TENSEKAI_NATIVE_MYSQL_POLL_READ"|
        "TENSEKAI_NATIVE_MYSQL_FIBER_WAIT"|"TENSEKAI_NATIVE_MYSQLI_SCOPED"|
        "TENSEKAI_NATIVE_MYSQL_KEEPALIVE_SECONDS"|"TENSEKAI_NATIVE_MYSQL_KEEPALIVE_WARM"|
        "TENSEKAI_NATIVE_MYSQL_KEEPALIVE_TIMEOUT_MS"|"TENSEKAI_NATIVE_PG_KEEPALIVE_SECONDS"|
        "TENSEKAI_NATIVE_PG_KEEPALIVE_WARM"|"TENSEKAI_NATIVE_PG_KEEPALIVE_TIMEOUT_MS"|
        "TENSEKAI_PROXY_DB"|"TENSEKAI_PROXY_LISTEN"|"TENSEKAI_PROXY_MAX"|
        "TENSEKAI_PROXY_PASSWORD"|"TENSEKAI_PROXY_PROFILE"|"TENSEKAI_PROXY_UPSTREAM"|
        "TENSEKAI_PROXY_UPSTREAM_PASSWORD"|"TENSEKAI_PROXY_USER"|
        "TENSEKAI_LIBPQ_TRACE"|"TENSEKAI_SAPI_PROFILE"|"TENSEKAI_TEST_SITE"=>return true,
        _=>{}
    }
    for (prefix,fields) in [
        ("TENSEKAI_MYSQL_POOL_",&["NAME","MAX","IDLE_SECONDS","UPSTREAM","USER","DB","PASSWORD","RSA_PUBLIC_KEY","KEEPALIVE_SECONDS","KEEPALIVE_TIMEOUT_MS","KEEPALIVE_WARM"][..]),
        ("TENSEKAI_PG_POOL_",&["NAME","MAX","IDLE_SECONDS","DSN","KEEPALIVE_SECONDS","KEEPALIVE_TIMEOUT_MS","KEEPALIVE_WARM"][..]),
    ] {
        if let Some((index,field))=key.strip_prefix(prefix).and_then(|s|s.split_once('_')){
            if index.parse::<usize>().is_ok_and(|n|(1..=16).contains(&n)) &&
               index.parse::<usize>().is_ok_and(|n|n.to_string()==index) && fields.contains(&field){return true}
        }
    }
    false
}
#[cfg(test)]
mod worker_env_namespace_tests{
    use super::approved_worker_env;
    #[test] fn operator_namespace_does_not_admit_privileged_selectors(){
        for key in ["TENSEKAI_CI_PROBE_OWNER","TENSEKAI_PROBE_FIBER_SLOTS","TENSEKAI_CORE_PROFILE",
            "TENSEKAI_NATIVE_RESOURCE_OVERRIDE","TENSEKAI_SNAPSHOT_RESTART","TENSEKAI_REQUIRE_K128_DEPLOY",
            "TENSEKAI_MADOSHO_RULES_STATE_FD","TENSEKAI_HANDOFF_READY_ACK","TENSEKAI_EXPECTED_PHP_VERSION",
            "TENSEKAI_EXPERIMENTAL_FIXED32","TENSEKAI_PG_POOL_01_MAX","TENSEKAI_PG_POOL_17_MAX",
            "TENSEKAI_PG_POOL_1_UNKNOWN","PHRUNNER_PG_POOL_COUNT"]{
            assert!(!approved_worker_env(key),"unexpected operator admission {key}");
        }
        for key in ["TENSEKAI_APP_NAME","TENSEKAI_TEST_SITE","TENSEKAI_PG_POOL_COUNT",
            "TENSEKAI_DB_POOL_MAX_TOTAL","TENSEKAI_PG_POOL_1_DSN","TENSEKAI_MYSQL_POOL_16_RSA_PUBLIC_KEY"]{
            assert!(approved_worker_env(key),"missing operator key {key}");
        }
    }
}
'''
s+=helper
p.write_text(s)
# Preserve exact old preflight source for the exact old diagnostic binary;
# current training and current lifecycle gates use canonical environment names.
p=root/'.github/workflows/stage19-packaged-release.yml';s=p.read_text()
anchor='      - uses: actions/download-artifact@v4\n        with:\n          name: probe-owner-pgo-runtime\n          run-id: 51947958884'
assert s.count(anchor)==1
s=s.replace(anchor,'      - uses: actions/checkout@v4\n        with:\n          ref: 3a6c9bb3ec0d303f86a6b79d2bb77d054baa6336\n          path: _legacy_preflight\n          persist-credentials: false\n'+anchor)
s=s.replace('python3 tests/symfony_native_lifecycle.py --official-only --vendor "$root/training-vendor/vendor" --export-app "$root/training-app" --output "$PWD/results/training-fixture"','python3 _legacy_preflight/tests/symfony_native_lifecycle.py --official-only --vendor "$root/training-vendor/vendor" --export-app "$root/training-app" --output "$PWD/results/training-fixture"')
s=s.replace('TENSEKAI_TRAIN_PREFLIGHT=1 python3 -u tests/stage13-pgo-actual-product.py "$PWD/runtime/phrunner"','TENSEKAI_TRAIN_PREFLIGHT=1 python3 -u _legacy_preflight/tests/stage13-pgo-actual-product.py "$PWD/runtime/phrunner"')
p.write_text(s)
# Docs explain current candidate public namespace, not a compatibility alias.
p=root/'docs/manual/configuration.md';s=p.read_text()
s=s.replace('Admin-controlled TENSEKAI_ variables only; internal handoff flags reserved','Admin-controlled documented database/profiling keys and TENSEKAI_APP_*; private runtime, CI, snapshot and handoff flags rejected')
p.write_text(s)
p=root/'docs/manual/php-databases.md';s=p.read_text()
s=s.replace('The first checkpoint still contains historical callback/config and database environment identifiers. The tables below show the **actual accepted names for this checkpoint**; they will be renamed in a separately qualified migration.','The canonical namespace candidate uses TENSEKAI_ database environment settings. The immutable first checkpoint has its own matching historical documentation; the new namespace is not an alias. The tables below describe the canonical candidate, subject to its release qualification.')
p.write_text(s)
print('NAMESPACE_MIGRATION_FILES',len(changes))
for p in changes:print(p)
