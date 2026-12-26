// Composer-installed packages advertise the native buffered registration ABI.
// The advertisement is only a startup selection. Every world must actually
// register and seal its neutral callback before the HTTP listener is opened.
use std::{fs,io::Read,path::Path};

pub fn supported(root:&Path)->bool {
    let vendor=root.join("vendor");let composer=vendor.join("composer");let manifest=composer.join("installed.json");
    if ![&vendor,&composer].iter().all(|p|fs::symlink_metadata(p).is_ok_and(|m|m.is_dir()))||
        !fs::symlink_metadata(&manifest).is_ok_and(|m|m.is_file()){return false}
    let Ok(file)=fs::File::open(manifest) else{return false};
    let mut bytes=Vec::new();
    if file.take(8*1024*1024+1).read_to_end(&mut bytes).is_err()||bytes.len()>8*1024*1024{return false}
    let Ok(value)=serde_json::from_slice::<serde_json::Value>(&bytes) else{return false};
    let Some(packages)=value.get("packages").and_then(|v|v.as_array()).or_else(||value.as_array()) else{return false};
    packages.iter().any(|p|matches!(p.get("name").and_then(|v|v.as_str()),Some("tensekai/adapter-laravel"|"tensekai/adapter-symfony"))
        &&p.pointer("/extra/tensekai/snapshot-abi").and_then(|v|v.as_u64())==Some(1))
}
