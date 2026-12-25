//! Strict immutable managed K128 release admission. This runs only at
//! candidate preparation, not on HTTP requests or normal Classic deployment.
use std::{fs,io,path::Path,os::unix::fs::MetadataExt};
#[path="../../src/snapshot_admission.rs"]
mod snapshot_admission;

pub fn buffered_adapter(config:&Path,worker:&toml::Value)->bool{
    let Some(root)=worker.get("application").and_then(|a|a.get("root")).and_then(|r|r.as_str()) else{return false};
    config.parent().is_some_and(|dir|snapshot_admission::supported(&dir.join(root)))
}
fn invalid(s:&str)->io::Error{io::Error::other(s)}
pub fn validate(config:&Path,worker:&toml::Value,probe_owner:bool)->io::Result<()>{
    let app=worker.get("application").and_then(toml::Value::as_table).ok_or_else(||invalid("missing application"))?;
    let php=worker.get("php").and_then(toml::Value::as_table).ok_or_else(||invalid("missing PHP configuration"))?;
    if php.get("persistent").and_then(toml::Value::as_bool)!=Some(true)||
        php.get("persistent_auto").and_then(toml::Value::as_bool)==Some(true)||
        php.contains_key("persistent_bootstrap")||
        php.get("application_roots").and_then(toml::Value::as_table).is_some_and(|t|!t.is_empty()){
        return Err(invalid("K128 release needs one explicit native persistent application"))
    }
    if probe_owner{
        // The linked original owner currently seals one world per thread;
        // do not claim Fixed32 prewarming or silently route to the old owner.
        let server=worker.get("server").and_then(toml::Value::as_table).ok_or_else(||invalid("missing probe server"))?;
        if php.contains_key("isekai")||server.get("php_threads").is_some_and(|v|v.as_integer().is_none_or(|n|!(1..=8).contains(&n)))||
            server.get("max_inflight").is_some_and(|v|v.as_integer()!=Some(128)){
            return Err(invalid("probe release requires automatic or 1..8 owners, 128 admission slots and no legacy ISEKAI settings"))
        }
    }else{
        if let Some(settings)=php.get("isekai").and_then(toml::Value::as_table){
            if settings.get("count").and_then(toml::Value::as_integer)!=Some(32)||
               settings.get("prewarm").and_then(toml::Value::as_integer)!=Some(32){
                return Err(invalid("K128 release requires count=32 and prewarm=32"))
            }
        }else if php.contains_key("isekai")||!buffered_adapter(config,worker){
            return Err(invalid("K128 release requires explicit prewarm"))
        }
    }
    let dir=config.parent().ok_or_else(||invalid("missing revision directory"))?;
    let root=dir.join(app.get("root").and_then(toml::Value::as_str).ok_or_else(||invalid("missing application root"))?);
    if fs::canonicalize(&root)?!=root{return Err(invalid("K128 root must be canonical and immutable"))}
    crate::observer::check_dir(&root)?;
    let scope=app.get("observer_root").and_then(toml::Value::as_str).map(|p|dir.join(p)).unwrap_or_else(||root.clone());
    if fs::canonicalize(&scope)?!=scope||!root.starts_with(&scope){return Err(invalid("invalid protected observer scope"))}
    crate::observer::check_dir(&scope)?;
    let relative=root.strip_prefix(&scope).map_err(|_|invalid("invalid application scope"))?;
    let scope_fd=fs::File::open(&scope)?;
    let scope_dev=scope_fd.metadata()?.dev();
    // No tenant can alter any directory traversed by this privileged check:
    // every ancestor and each entry is root-owned and non-writable by others.
    // Reject symlinks, hard links, special files and mount crossings.
    let dev=fs::metadata(&root)?.dev();
    let mut stack=vec![(root.clone(),0usize)];
    let mut count=0usize;
    while let Some((path,depth))=stack.pop(){
        if depth>64{return Err(invalid("K128 release exceeds directory depth limit"))}
        let d=fs::File::open(&path)?;
        let settings=crate::observer_scope::settings(&d)?;
        if depth==0 {
            if settings.isekai!=Some(true){return Err(invalid("K128 root needs Madosho isekai=true"))}
            // Extra files can be outside the app only within the protected
            // observer scope. Validate existing ancestors even for absent files.
            for extra in &settings.extra{
                let mut target=scope.clone();
                let mut parts=extra.components().peekable();
                while let Some(part)=parts.next(){
                    target.push(part.as_os_str());
                    let md=match fs::symlink_metadata(&target){
                        Ok(md)=>md,
                        Err(e) if e.kind()==io::ErrorKind::NotFound=>break,
                        Err(e)=>return Err(e),
                    };
                    let bad_type=if parts.peek().is_some(){!md.is_dir()}else{!md.is_file()||md.nlink()!=1};
                    if md.uid()!=0||md.mode()&0o6022!=0||md.dev()!=scope_dev||bad_type{
                        return Err(invalid("mutable or unsupported external extra file"))
                    }
                }
            }
            crate::observer_scope::extras(&scope_fd,relative,&settings.extra,true)?;
        }else if settings.isekai.is_some(){
            return Err(invalid("K128 managed revision must not contain independent application boundaries"))
        }
        for item in fs::read_dir(&path)?{
            let item=item?;count+=1;
            if count>100_000{return Err(invalid("K128 release entry limit exceeded"))}
            let name=item.path();let md=fs::symlink_metadata(&name)?;
            if md.uid()!=0||md.mode()&0o6022!=0||md.dev()!=dev||
                (!md.is_dir()&&(!md.is_file()||md.nlink()!=1)){
                return Err(invalid("K128 release contains mutable or unsupported entry"))
            }
            if md.is_dir(){stack.push((name,depth+1));}
        }
    }
    Ok(())
}
