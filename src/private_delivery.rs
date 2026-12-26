//! Application-authorized, confined private attachments. No public URL mapping.
use axum::{body::Body,http::{header,HeaderMap,HeaderValue,Method,StatusCode,Response}};
use std::{collections::BTreeMap,fs::File,os::unix::fs::MetadataExt,path::Path,sync::Arc};
use tokio::sync::Semaphore;
use crate::{routing,static_http,Reply};
pub const DIRECTIVE:&str="x-server-internal";
const OLD_DIRECTIVE:&str="x-tensekai-internal";
const LEGACY:&str="x-accel-redirect";
// Reserved at every trust boundary, including unsupported legacy names.
pub fn is_control(name:&str)->bool{matches!(name,DIRECTIVE|OLD_DIRECTIVE|LEGACY|"x-sendfile") }
fn default_max()->u32{1024}
fn default_timeout()->u32{900}
fn default_slots()->usize{16}
#[derive(serde::Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Config{
    #[serde(default)] allow_php:bool,
    #[serde(default)] ghost_links:bool,
    #[serde(default)] dynamic_spool_mapping:Option<String>,
    mappings:BTreeMap<String,String>,
    #[serde(default="default_max")] max_file_mib:u32,
    #[serde(default="default_timeout")] stream_timeout_seconds:u32,
    #[serde(default="default_slots")] max_inflight:usize,
}
pub struct Policy{
    pub allow_php:bool,
    pub(crate) roots:BTreeMap<String,Arc<File>>,
    pub(crate) static_policy:static_http::Policy,
    pub(crate) slots:Arc<Semaphore>,
    pub(crate) dynamic_spool:Option<Arc<File>>,
    pub(crate) dynamic_memory:Arc<Semaphore>,
    pub(crate) dynamic_disk:Arc<Semaphore>,
    pub(crate) ghosts:Option<Arc<crate::download_registry::Registry<crate::ghost_delivery::GhostFile>>>,
}
fn identifier(s:&str)->bool{
    !s.is_empty()&&s.len()<=64&&s.bytes().all(|b|b.is_ascii_alphanumeric()||matches!(b,b'_'|b'-'))
}
fn safe_relative(s:&str)->bool{
    !s.is_empty()&&s.len()<=4096&&s.split('/').all(|segment|!segment.is_empty()&&!segment.starts_with('.')&&segment.len()<=255&&segment.bytes().all(|b|b.is_ascii_alphanumeric()||matches!(b,b'_'|b'-'|b'.')))
}
impl Config{
    pub fn compile(self,root:&Path,public:&Path)->Result<Arc<Policy>,Box<dyn std::error::Error>>{
        if self.mappings.is_empty()||self.mappings.len()>16||!(1..=128).contains(&self.max_inflight){return Err("invalid private delivery limits".into())}
        if self.ghost_links&&!self.allow_php{return Err("ghost_links requires allow_php".into())}
        let static_policy=static_http::Policy{max_file_mib:self.max_file_mib,stream_timeout_seconds:self.stream_timeout_seconds,precompressed:false,..Default::default()};
        static_policy.validate()?;
        let app=File::open(root)?;
        let mut roots=BTreeMap::new();
        let mut paths:Vec<std::path::PathBuf>=Vec::new();
        for (id,relative) in self.mappings{
            if !identifier(&id)||!safe_relative(&relative){return Err("invalid private delivery mapping".into())}
            let absolute=root.join(&relative);
            if absolute.starts_with(public)||public.starts_with(&absolute)||paths.iter().any(|p|p.starts_with(&absolute)||absolute.starts_with(p)){return Err("private mappings must be disjoint and outside public root".into())}
            let dir=routing::open_directory(&app,&format!("/{relative}"))?;
            if !dir.metadata()?.is_dir(){return Err("private mapping must be a directory".into())}
            paths.push(absolute);roots.insert(id,Arc::new(dir));
        }
        if self.dynamic_spool_mapping.is_some()&&!self.ghost_links{return Err("dynamic spool requires ghost_links".into())}
        let dynamic_spool=self.dynamic_spool_mapping.as_ref().map(|name|roots.get(name).cloned().ok_or("unknown dynamic spool mapping")).transpose()?;
        let ghosts=if self.ghost_links{Some(crate::download_registry::Registry::new(256).map_err(|_|"ghost registry limits")?)}else{None};
        Ok(Arc::new(Policy{allow_php:self.allow_php,roots,static_policy,slots:Arc::new(Semaphore::new(self.max_inflight)),dynamic_spool,dynamic_memory:Arc::new(Semaphore::new(64*1024)),dynamic_disk:Arc::new(Semaphore::new(512*1024)),ghosts}))
    }
}
#[derive(Clone)]
pub struct Directive(pub Option<HeaderValue>);
// Consume control headers at the trusted origin boundary; never expose them.
pub fn take(headers:&mut HeaderMap)->Option<Directive>{
    let mut iter=headers.get_all(DIRECTIVE).iter();
    let first=iter.next().cloned();
    let duplicate=iter.next().is_some();
    drop(iter);
    let obsolete=headers.contains_key(OLD_DIRECTIVE);
    headers.remove(DIRECTIVE);headers.remove(OLD_DIRECTIVE);headers.remove(LEGACY);headers.remove("x-sendfile");
    if obsolete{return Some(Directive(None))}
    first.map(|v|Directive(if duplicate{None}else{Some(v)}))
}
#[derive(Clone,Copy)]
pub struct Protected;
pub fn protect(r:&mut Reply){
    let h=r.headers_mut();
    h.insert(header::CACHE_CONTROL,HeaderValue::from_static("private, no-store"));
    h.insert(header::REFERRER_POLICY,HeaderValue::from_static("no-referrer"));
    h.insert(header::X_CONTENT_TYPE_OPTIONS,HeaderValue::from_static("nosniff"));
    for n in [header::EXPIRES,header::ETAG,header::LAST_MODIFIED]{h.remove(n);}
}
pub fn reject(status:StatusCode)->Reply{
    let mut r=Response::builder().status(status).header(header::CACHE_CONTROL,"private, no-store")
        .header(header::CONTENT_TYPE,"text/plain; charset=utf-8").body(Body::from("Private delivery unavailable")).unwrap();
    r.extensions_mut().insert(Protected);protect(&mut r);r
}
pub(crate) fn attachment(filename:&str)->HeaderValue{
    HeaderValue::from_str(&format!("attachment; filename=\"{filename}\"")).expect("validated ASCII filename")
}
pub struct Prepared{request:static_http::Request,allowed:bool}
impl Policy{
    pub fn ghosts_enabled(&self)->bool{self.ghosts.is_some()}
    pub(crate) fn resolve(&self,value:&str)->Option<(Arc<File>,String)>{
        let (id,relative)=value.split_once('/')?;
        if !identifier(id)||!safe_relative(relative){return None}
        let path=format!("/{relative}");
        if routing::normalize(&path).as_deref()!=Some(path.as_str())||relative.to_ascii_lowercase().contains(".php"){return None}
        Some((self.roots.get(id)?.clone(),path))
    }
    pub fn prepare(&self,method:&Method,h:&HeaderMap)->Prepared{
        let allowed=matches!(*method,Method::GET|Method::HEAD);
        // Private endpoints must not emit filesystem-derived validators or
        // produce a 304 based on a validator no longer exposed to the client.
        let mut clean=HeaderMap::new();
        for name in [header::RANGE,header::ACCEPT_ENCODING]{for v in h.get_all(&name).iter(){clean.append(name.clone(),v.clone());}}
        Prepared{request:static_http::Request::from_headers(&clean,*method==Method::HEAD,allowed,&self.static_policy),allowed}
    }
    #[inline(never)]
    pub async fn deliver(self:Arc<Self>,directive:Directive,prepared:Prepared)->Reply{
        if !prepared.allowed{
            let mut r=reject(StatusCode::METHOD_NOT_ALLOWED);r.headers_mut().insert(header::ALLOW,HeaderValue::from_static("GET, HEAD"));return r
        }
        let Some(value)=directive.0.as_ref().and_then(|v|v.to_str().ok())else{return reject(StatusCode::BAD_GATEWAY)};
        if !value.contains('/'){return reject(StatusCode::BAD_GATEWAY)}
        let Some((root,path))=self.resolve(value)else{return reject(StatusCode::NOT_FOUND)};
        let filename=path.rsplit('/').next().unwrap_or("download").to_owned();
        let Ok(permit)=self.slots.clone().try_acquire_owned()else{return reject(StatusCode::SERVICE_UNAVAILABLE)};
        match tokio::task::spawn_blocking(move||{
            let file=routing::open_regular(&root,&path)?;
            // Avoid aliases to unrelated inodes through existing hard links.
            if file.metadata()?.nlink()!=1{return Err(std::io::Error::other("private file link count"))}
            static_http::serve_open(&root,&path,"application/octet-stream",prepared.request,&self.static_policy,permit,file)
        }).await{
            Ok(Ok(mut r))=>{
                let h=r.headers_mut();
                h.insert(header::CACHE_CONTROL,HeaderValue::from_static("private, no-store"));
                h.remove(header::EXPIRES);
                h.insert(header::CONTENT_DISPOSITION,attachment(&filename));
                h.insert(header::X_CONTENT_TYPE_OPTIONS,HeaderValue::from_static("nosniff"));
                r.extensions_mut().insert(Protected);protect(&mut r);r
            },
            _=>reject(StatusCode::NOT_FOUND)
        }
    }
}
#[cfg(test)]
mod tests{
    use super::*;
    #[test]fn neutral_control_and_legacy_rejection(){
        let mut h=HeaderMap::new();h.insert(DIRECTIVE,HeaderValue::from_static("files/a.pdf"));
        assert_eq!(take(&mut h).unwrap().0.unwrap(),"files/a.pdf");assert!(h.is_empty());
        h.insert(OLD_DIRECTIVE,HeaderValue::from_static("files/a.pdf"));h.insert(DIRECTIVE,HeaderValue::from_static("files/b.pdf"));
        assert!(take(&mut h).unwrap().0.is_none());assert!(h.is_empty());
        h.insert("x-sendfile",HeaderValue::from_static("/secret"));h.insert(LEGACY,HeaderValue::from_static("/private"));
        assert!(take(&mut h).is_none());assert!(h.is_empty());
        assert!(is_control(DIRECTIVE)&&is_control(OLD_DIRECTIVE)&&is_control(LEGACY)&&is_control("x-sendfile"));
    }
    #[test]fn relative_path_and_directive(){
        for path in ["","/absolute","a//b","a/../b",".secret","a/%2e%2e","a\\b","a?b","a#b"]{assert!(!safe_relative(path),"{path}");}
        assert!(safe_relative("reports/2026-12.pdf"));
        let mut h=HeaderMap::new();h.append(DIRECTIVE,HeaderValue::from_static("files/a.pdf"));h.append(DIRECTIVE,HeaderValue::from_static("files/b.pdf"));h.insert(LEGACY,HeaderValue::from_static("/not-public"));
        assert!(take(&mut h).unwrap().0.is_none());assert!(!h.contains_key(DIRECTIVE)&&!h.contains_key(LEGACY));
    }
}
