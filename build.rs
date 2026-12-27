use std::{env, path::PathBuf, process::Command};
fn config(binary: &PathBuf, flag: &str) -> String {
    let out = Command::new(binary).arg(flag).output().expect("run php-config");
    assert!(out.status.success(), "php-config failed: {flag}");
    String::from_utf8(out.stdout).unwrap()
}
fn main() {
    println!("cargo:rerun-if-changed=native/bridge.c");
    println!("cargo:rerun-if-changed=native/bridge.h");
    println!("cargo:rerun-if-changed=native/php_minor_compat.h");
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
    println!("cargo:rerun-if-env-changed=TENSEKAI_NATIVE_GCC_SUPPORT");
    let cfg = PathBuf::from(env::var("PHP_CONFIG").expect("set PHP_CONFIG to the ZTS embed php-config"));
    let mut builder = cc::Build::new();
    builder.file("native/bridge.c").file("native/mysqlnd_bridge.c").file("native/isekai_wait.c").file("native/isekai_epoch.c").file("native/isekai_zend_epoch.c").file("native/mysqlnd_handle_pool.c").file("native/libpq_probe.c").file("native/libpq_wait.c").define("_GNU_SOURCE",None).debug(true).flag("-std=gnu11").flag("-Werror=implicit-function-declaration");
    if env::var_os("CARGO_FEATURE_EXPERIMENTAL_FIXED32").is_some() {
        builder.define("TENSEKAI_FIXED32",None);
    }
    if env::var_os("CARGO_FEATURE_PROBE_OWNER_INTEGRATION").is_some() {
        println!("cargo:rerun-if-changed=engine/isekai-memory/http.c");
        println!("cargo:rerun-if-changed=engine/isekai-memory/probe_scheduler.inc");
        println!("cargo:rerun-if-changed=engine/isekai-memory/native_session.inc");
        println!("cargo:rerun-if-changed=engine/isekai-memory/native_stream.inc");
        println!("cargo:rerun-if-changed=engine/isekai-memory/probe.c");
        // Link the original owner/restore implementation, not another copy.
        builder.define("TENSEKAI_PRODUCT_PROBE",None).file("engine/isekai-memory/http.c");
    }
    for flag in config(&cfg, "--includes").split_whitespace() {
        if let Some(dir) = flag.strip_prefix("-I") { builder.include(dir); }
        else { builder.flag(flag); }
    }
    let pg_include = Command::new("pg_config").arg("--includedir").output().expect("run pg_config");
    assert!(pg_include.status.success(), "pg_config failed");
    builder.include(String::from_utf8(pg_include.stdout).unwrap().trim());
    // Explicitly link the C archive to the executable, not the Rust library.
    builder.cargo_metadata(false).compile("tensekai_bridge");
    let bridge = PathBuf::from(env::var("OUT_DIR").expect("OUT_DIR")).join("libtensekai_bridge.a");
    assert!(bridge.is_file(), "native bridge archive missing");
    let prefix = PathBuf::from(config(&cfg, "--prefix").trim());
    let lib = [prefix.join("lib/libphp.a"), prefix.join("lib64/libphp.a")].into_iter()
        .find(|p| p.is_file()).expect("static libphp.a missing");
    println!("cargo:rustc-link-arg-bin=tensekai-runtime=-Wl,--export-dynamic");
    // PHP 8.4's separate OPcache IR JIT imports the real upstream GDB
    // descriptor from Zend. A static archive otherwise discards the
    // unreferenced object when linking the embedded executable.
    let php_version = config(&cfg, "--version");
    if php_version.trim().starts_with("8.4.") {
        println!("cargo:rustc-link-arg-bin=tensekai-runtime=-Wl,--undefined=__jit_debug_descriptor");
    }
    for symbol in ["PQconnectdb","PQconnectdbParams","PQconnectStart","PQconnectStartParams","PQfinish","PQreset","PQresetStart","PQtrace","PQsetNoticeProcessor","PQsetNoticeReceiver","PQexec","PQexecParams","PQprepare","PQexecPrepared"] {
        println!("cargo:rustc-link-arg-bin=tensekai-runtime=-Wl,--wrap={symbol}");
    }
    println!("cargo:rustc-link-arg-bin=tensekai-runtime=-Wl,--start-group");
    println!("cargo:rustc-link-arg-bin=tensekai-runtime={}", bridge.display());
    println!("cargo:rustc-link-arg-bin=tensekai-runtime={}", lib.display());
    for flag in config(&cfg, "--ldflags").split_whitespace().chain(config(&cfg, "--libs").split_whitespace()) {
        println!("cargo:rustc-link-arg-bin=tensekai-runtime={flag}");
    }
    // Only the instrumented PHP training build links the GCC profile runtime.
    if let Some(gcov) = env::var_os("TENSEKAI_PGO_GCOV") {
        let gcov = PathBuf::from(gcov);
        assert!(gcov.is_absolute() && gcov.is_file(), "invalid PGO runtime archive");
        println!("cargo:rustc-link-arg-bin=tensekai-runtime={}", gcov.display());
    }
    // Native GCC distributions may resolve PHP static CPU dispatch and libc
    // nonshared symbols after Rust emitted its ordinary system libraries.
    if let Some(support) = env::var_os("TENSEKAI_NATIVE_GCC_SUPPORT") {
        let support = PathBuf::from(support);
        assert!(support.is_absolute() && support.is_file(), "invalid GCC support archive");
        println!("cargo:rustc-link-arg-bin=tensekai-runtime={}", support.display());
        println!("cargo:rustc-link-arg-bin=tensekai-runtime=-lc");
    }
    println!("cargo:rustc-link-arg-bin=tensekai-runtime=-Wl,--end-group");
}

