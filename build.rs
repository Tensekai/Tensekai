use std::{env, path::PathBuf, process::Command};
fn config(binary: &PathBuf, flag: &str) -> String {
    let out = Command::new(binary).arg(flag).output().expect("run php-config");
    assert!(out.status.success(), "php-config failed: {flag}");
    String::from_utf8(out.stdout).unwrap()
}
fn main() {
    println!("cargo:rerun-if-changed=native/bridge.c");
    println!("cargo:rerun-if-changed=native/bridge.h");
    println!("cargo:rerun-if-changed=native/isekai_wait.c");
    println!("cargo:rerun-if-changed=native/isekai_wait.h");
    println!("cargo:rerun-if-changed=native/isekai_epoch.c");
    println!("cargo:rerun-if-changed=native/isekai_epoch.h");
    println!("cargo:rerun-if-changed=native/isekai_zend_epoch.c");
    println!("cargo:rerun-if-changed=native/isekai_zend_epoch.h");
    println!("cargo:rerun-if-changed=native/mysqlnd_bridge.c");
    println!("cargo:rerun-if-changed=native/mysqlnd_handle_pool.c");
    println!("cargo:rerun-if-changed=native/libpq_probe.c");
    println!("cargo:rerun-if-changed=native/libpq_wait.c");
    println!("cargo:rerun-if-env-changed=PHP_CONFIG");
    println!("cargo:rerun-if-env-changed=TENSEKAI_PGO_GCOV");
    println!("cargo:rerun-if-env-changed=TENSEKAI_PGO_BRIDGE_DIR");
    println!("cargo:rerun-if-env-changed=TENSEKAI_PGO_BRIDGE_FLAGS");
    let cfg = PathBuf::from(env::var("PHP_CONFIG").expect("set PHP_CONFIG to the ZTS embed php-config"));
    let mut builder = cc::Build::new();
    builder.file("native/bridge.c").file("native/mysqlnd_bridge.c").file("native/isekai_wait.c").file("native/isekai_epoch.c").file("native/isekai_zend_epoch.c").file("native/mysqlnd_handle_pool.c").file("native/libpq_probe.c").file("native/libpq_wait.c").define("_GNU_SOURCE",None).debug(true).flag("-std=gnu11").flag("-Werror=implicit-function-declaration");
    if env::var_os("CARGO_FEATURE_EXPERIMENTAL_FIXED32").is_some() {
        builder.define("SAKER_FIXED32",None);
    }
    if env::var_os("CARGO_FEATURE_PROBE_OWNER_INTEGRATION").is_some() {
        println!("cargo:rerun-if-changed=experiments/isekai-memory/http.c");
        println!("cargo:rerun-if-changed=experiments/isekai-memory/probe_scheduler.inc");
        println!("cargo:rerun-if-changed=experiments/isekai-memory/probe.c");
        println!("cargo:rerun-if-changed=experiments/isekai-memory/probe_buffered.inc");
        // Link the original owner/restore implementation, not another copy.
        builder.define("TENSEKAI_PRODUCT_PROBE",None).file("experiments/isekai-memory/http.c");
    }
    for flag in config(&cfg, "--includes").split_whitespace() {
        if let Some(dir) = flag.strip_prefix("-I") { builder.include(dir); }
        else { builder.flag(flag); }
    }
    let pg_include = Command::new("pg_config").arg("--includedir").output().expect("run pg_config");
    assert!(pg_include.status.success(), "pg_config failed");
    builder.include(String::from_utf8(pg_include.stdout).unwrap().trim());
    // Explicitly link the C archive to the executable, not the Rust library.
    let bridge_dir = if let Some(dir) = env::var_os("TENSEKAI_PGO_BRIDGE_DIR") {
        let dir = PathBuf::from(dir);
        assert!(dir.is_absolute() && dir.is_dir(), "invalid native PGO output directory");
        let flags = env::var("TENSEKAI_PGO_BRIDGE_FLAGS").expect("native PGO flags");
        builder.compiler("gcc").out_dir(&dir).flags(flags.split_whitespace());
        dir
    } else {
        PathBuf::from(env::var("OUT_DIR").expect("OUT_DIR"))
    };
    builder.cargo_metadata(false).compile("phrunner_bridge");
    let bridge = bridge_dir.join("libphrunner_bridge.a");
    assert!(bridge.is_file(), "native bridge archive missing");
    let prefix = PathBuf::from(config(&cfg, "--prefix").trim());
    let lib = [prefix.join("lib/libphp.a"), prefix.join("lib64/libphp.a")].into_iter()
        .find(|p| p.is_file()).expect("static libphp.a missing");
    println!("cargo:rustc-link-arg-bin=phrunner=-Wl,--export-dynamic");
    for symbol in ["PQconnectdb","PQconnectdbParams","PQconnectStart","PQconnectStartParams","PQfinish","PQreset","PQresetStart","PQtrace","PQsetNoticeProcessor","PQsetNoticeReceiver","PQexec","PQexecParams","PQprepare","PQexecPrepared"] {
        println!("cargo:rustc-link-arg-bin=phrunner=-Wl,--wrap={symbol}");
    }
    println!("cargo:rustc-link-arg-bin=phrunner=-Wl,--start-group");
    println!("cargo:rustc-link-arg-bin=phrunner={}", bridge.display());
    println!("cargo:rustc-link-arg-bin=phrunner={}", lib.display());
    for flag in config(&cfg, "--ldflags").split_whitespace().chain(config(&cfg, "--libs").split_whitespace()) {
        println!("cargo:rustc-link-arg-bin=phrunner={flag}");
    }
    // Only the instrumented PHP training build links the GCC profile runtime.
    if let Some(gcov) = env::var_os("TENSEKAI_PGO_GCOV") {
        let gcov = PathBuf::from(gcov);
        assert!(gcov.is_absolute() && gcov.is_file(), "invalid PGO runtime archive");
        println!("cargo:rustc-link-arg-bin=phrunner={}", gcov.display());
    }
    println!("cargo:rustc-link-arg-bin=phrunner=-Wl,--end-group");
}

