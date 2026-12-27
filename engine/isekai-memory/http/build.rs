use std::{env,path::PathBuf,process::Command};
fn config(cfg:&PathBuf,arg:&str)->String {
    let out=Command::new(cfg).arg(arg).output().expect("php-config");
    assert!(out.status.success(),"php-config {arg}");
    String::from_utf8(out.stdout).unwrap()
}
fn main() {
    println!("cargo:rerun-if-env-changed=PHP_CONFIG");
    println!("cargo:rerun-if-env-changed=TENSEKAI_NATIVE_GCC_SUPPORT");
    println!("cargo:rerun-if-changed=../http.c");
    println!("cargo:rerun-if-changed=../probe.c");
    let cfg=PathBuf::from(env::var("PHP_CONFIG").expect("disposable patched PHP SDK"));
    let mut cc=cc::Build::new();
    cc.file("../http.c").flag("-std=gnu11").flag("-Werror=implicit-function-declaration");
    for flag in config(&cfg,"--includes").split_whitespace() {
        if let Some(path)=flag.strip_prefix("-I"){cc.include(path);}else{cc.flag(flag);}
    }
    cc.compile("tensei_http_c");
    let archive=PathBuf::from(env::var("OUT_DIR").unwrap()).join("libtensei_http_c.a");
    let prefix=PathBuf::from(config(&cfg,"--prefix").trim());
    let lib=[prefix.join("lib/libphp.a"),prefix.join("lib64/libphp.a")].into_iter().find(|p|p.is_file()).unwrap();
    println!("cargo:rustc-link-arg=-Wl,--export-dynamic");
    println!("cargo:rustc-link-arg=-Wl,--start-group");
    println!("cargo:rustc-link-arg={}",archive.display());
    println!("cargo:rustc-link-arg={}",lib.display());
    for f in config(&cfg,"--ldflags").split_whitespace().chain(config(&cfg,"--libs").split_whitespace()) {println!("cargo:rustc-link-arg={f}");}
    if let Some(support)=env::var_os("TENSEKAI_NATIVE_GCC_SUPPORT"){
        let support=PathBuf::from(support);
        assert!(support.is_absolute()&&support.is_file(),"invalid GCC support archive");
        println!("cargo:rustc-link-arg={}",support.display());
        println!("cargo:rustc-link-arg=-lc");
    }
    println!("cargo:rustc-link-arg=-Wl,--end-group");
}
