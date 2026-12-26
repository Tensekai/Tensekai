//! Bounded static HTTP semantics; invoked only after confined routing and
//! admission. No PHP response modification or work on the PHP request path.
use crate::{Reply,admitted_body,routing};
use axum::{body::{Body,Bytes},http::{header,HeaderMap,StatusCode,Response}};
use serde::Deserialize;
use std::{fs::{File,Metadata},io::{self,Write},os::unix::fs::{FileExt,MetadataExt},sync::{Arc,OnceLock},time::{Duration,Instant,SystemTime,UNIX_EPOCH}};
use tokio::sync::{OwnedSemaphorePermit,Semaphore};
const CHUNK:usize=64*1024;
const COMPRESS_MIN:u64=256;
const COMPRESS_MAX:u64=1024*1024;
const COMPRESS_SLOTS:usize=4;
static COMPRESS_ADMISSION:OnceLock<Arc<Semaphore>>=OnceLock::new();
#[derive(Clone,Debug,Deserialize)]
#[serde(default,deny_unknown_fields)]
pub struct Policy{
    pub cache_max_age:u32,
    pub max_file_mib:u32,
    pub stream_timeout_seconds:u32,
    pub gzip:bool,
    pub brotli:bool,
    pub precompressed:bool,
    pub index_files:Vec<String>,
    pub mime_types:std::collections::BTreeMap<String,String>,
    pub directory_redirect:bool,
    pub directory_listing_prefixes:Vec<String>,
    pub spa_prefixes:Vec<String>,
    pub spa_index:String,
}
impl Default for Policy{
    fn default()->Self{Self{cache_max_age:0,max_file_mib:1024,stream_timeout_seconds:900,gzip:false,brotli:false,precompressed:true,index_files:vec!["index.html".into()],mime_types:Default::default(),directory_redirect:false,directory_listing_prefixes:Vec::new(),spa_prefixes:Vec::new(),spa_index:"/index.html".into()}}
}
impl Policy{
    pub fn validate(&self)->Result<(),&'static str>{
        if self.cache_max_age>31_536_000{return Err("static.cache_max_age must be 0..31536000 seconds")}
        if !(1..=16384).contains(&self.max_file_mib){return Err("static.max_file_mib must be 1..16384")}
        if !(30..=3600).contains(&self.stream_timeout_seconds){return Err("static.stream_timeout_seconds must be 30..3600")}
        self.validate_routes()?;
        Ok(())
    }

    fn validate_routes(&self)->Result<(),&'static str>{
        fn html_name(n:&str)->bool{
            !n.is_empty()&&n.len()<=128&&n.bytes().all(|b|b.is_ascii_alphanumeric()||matches!(b,b'_'|b'-'|b'.'))&&
            (n.ends_with(".html")||n.ends_with(".htm"))&&routing::normalize(&format!("/{n}")).is_some()
        }
        if self.index_files.len()>16||self.index_files.iter().enumerate().any(|(i,n)|!html_name(n)||self.index_files[..i].contains(n)){
            return Err("invalid static.index_files")
        }
        if self.mime_types.len()>64||self.mime_types.iter().any(|(ext,mime)|{
            let Some((major,minor))=mime.split_once('/')else{return true};
            let token=|s:&str|!s.is_empty()&&s.bytes().all(|b|b.is_ascii_lowercase()||b.is_ascii_digit()||matches!(b,b'_'|b'.'|b'+'|b'-'));
            ext.is_empty()||ext.len()>24||!ext.bytes().all(|b|b.is_ascii_lowercase()||b.is_ascii_digit())||
            ["php","phtml","phar","phps","gz","br","rs","toml","ini","sql","bak","env","pem","key","crt","cer","p12","pfx","log","conf","config","lock","sh","py","rb","pl","cgi","exe","dll","so","htaccess","yaml","yml"].contains(&ext.as_str())||
            routing::mime(std::path::Path::new(&format!("asset.{ext}"))).is_some()||mime.len()>127||!token(major)||!token(minor)
        }){return Err("invalid static.mime_types")}
        if self.directory_listing_prefixes.len()>32||self.directory_listing_prefixes.iter().enumerate().any(|(i,n)|{
            !n.ends_with('/')||n.len()>512||!n.bytes().all(|b|b.is_ascii_alphanumeric()||matches!(b,b'/'|b'_'|b'-'))||
            routing::normalize(n).as_deref()!=Some(n.as_str())||self.directory_listing_prefixes[..i].contains(n)
        }){return Err("invalid static.directory_listing_prefixes")}
        if self.spa_prefixes.len()>32||self.spa_prefixes.iter().enumerate().any(|(i,n)|{
            !n.ends_with('/')||n.len()>512||!n.bytes().all(|b|b.is_ascii_alphanumeric()||matches!(b,b'/'|b'_'|b'-'))||
            routing::normalize(n).as_deref()!=Some(n.as_str())||self.spa_prefixes[..i].contains(n)
        }){return Err("invalid static.spa_prefixes")}
        let Some((_,name))=self.spa_index.rsplit_once('/')else{return Err("invalid static.spa_index")};
        if !html_name(name)||!self.spa_index.bytes().all(|b|b.is_ascii_alphanumeric()||matches!(b,b'/'|b'_'|b'-'|b'.'))||
            routing::normalize(&self.spa_index).as_deref()!=Some(self.spa_index.as_str()){return Err("invalid static.spa_index")}
        Ok(())
    }
    pub fn mime<'a>(&'a self,path:&str)->Option<&'a str>{
        if let Some(mime)=routing::mime(std::path::Path::new(path)){return Some(mime)}
        if self.mime_types.is_empty(){return None}
        let ext=std::path::Path::new(path).extension()?.to_str()?.to_ascii_lowercase();
        self.mime_types.get(&ext).map(String::as_str)
    }
    pub fn spa_matches(&self,path:&str)->bool{
        !path.contains('.')&&self.spa_prefixes.iter().any(|prefix|path.starts_with(prefix))
    }
    fn max_bytes(&self)->u64{u64::from(self.max_file_mib)*1024*1024}
}
#[derive(Debug)]
pub struct Request{
    head:bool,allowed:bool,if_none_match:Option<String>,if_none_match_present:bool,
    if_modified_since:Option<String>,range:Option<String>,range_present:bool,if_range:Option<String>,if_range_present:bool,
    encodings:Encodings,
}
fn single(headers:&HeaderMap,name:header::HeaderName)->Option<String>{
    let mut values=headers.get_all(name).iter();
    let first=values.next()?;
    if values.next().is_some()||first.as_bytes().len()>4096{return None}
    first.to_str().ok().map(str::to_owned)
}
impl Request{
    pub fn from_headers(headers:&HeaderMap,head:bool,allowed:bool,policy:&Policy)->Self{
        // Multiple If-None-Match lines form a list, within a strict total
        // budget. Invalid/present INM suppresses IMS per precedence.
        let mut tags=String::new();let mut valid=true;
        for v in headers.get_all(header::IF_NONE_MATCH).iter(){
            let Ok(v)=v.to_str()else{valid=false;break};
            if tags.len().saturating_add(v.len()).saturating_add(1)>4096{valid=false;break}
            if !tags.is_empty(){tags.push(',')}tags.push_str(v);
        }
        let present=headers.contains_key(header::IF_NONE_MATCH);
        Self{head,allowed,if_none_match:(valid&&present).then_some(tags),if_none_match_present:present,
            if_modified_since:single(headers,header::IF_MODIFIED_SINCE),range:single(headers,header::RANGE),range_present:headers.contains_key(header::RANGE),
            if_range:single(headers,header::IF_RANGE),if_range_present:headers.contains_key(header::IF_RANGE),
            encodings:Encodings::parse(headers,policy)}
    }
}
// Weak metadata validator, not a content digest. ctime detects ordinary
// in-place edits even if mtime is restored; identity includes inode/device.
// Never use this weak validator as a strong If-Range validator.
fn metadata_id(m:&Metadata)->String{
    format!("{:x}-{:x}-{:x}-{:x}-{:x}-{:x}-{:x}",m.dev(),m.ino(),m.len(),m.mtime(),m.mtime_nsec(),m.ctime(),m.ctime_nsec())
}
fn etag(source:&Metadata,encoding:Encoding,variant:Option<&Metadata>)->String{
    // Distinguish identity, encoded on demand and precompressed file bytes.
    // Encoder revision is included so a future encoder configuration change
    // can invalidate the dynamic representation's weak validator.
    let id=metadata_id(source);
    match variant{
        Some(m)=>format!("W/\"{id}-{}-pre-{}\"",encoding.name(),metadata_id(m)),
        None=>format!("W/\"{id}-{}-v1\"",encoding.name()),
    }
}
fn same(a:&Metadata,b:&Metadata)->bool{
    a.dev()==b.dev()&&a.ino()==b.ino()&&a.len()==b.len()&&a.mtime()==b.mtime()&&a.mtime_nsec()==b.mtime_nsec()&&a.ctime()==b.ctime()&&a.ctime_nsec()==b.ctime_nsec()
}
fn weak_match(value:&str,current:&str)->bool{
    let value=value.trim();
    if value=="*"{return true}
    // Parse quoted opaque tags without splitting commas inside a tag.
    let mut rest=value;let mut matched=false;
    let current=current.strip_prefix("W/").unwrap_or(current);
    loop{
        rest=rest.trim_start();
        let r=rest.strip_prefix("W/").unwrap_or(rest);
        let Some(quoted)=r.strip_prefix('"')else{return false};
        let Some(end)=quoted.find('"')else{return false};
        let opaque=&quoted[..end];
        if opaque.bytes().any(|b|b<=32||b==127){return false}
        if &r[..end+2]==current{matched=true}
        rest=r[end+2..].trim_start();
        if rest.is_empty(){return matched}
        let Some(next)=rest.strip_prefix(',')else{return false};
        rest=next;
    }
}
fn seconds(t:SystemTime)->Option<SystemTime>{
    UNIX_EPOCH.checked_add(Duration::from_secs(t.duration_since(UNIX_EPOCH).ok()?.as_secs()))
}
#[derive(Debug,PartialEq,Eq)]
enum Range{Ignore,Unsatisfiable,Bytes(u64,u64)}
fn range(value:&str,len:u64)->Range{
    let Some((unit,spec))=value.trim().split_once('=')else{return Range::Ignore};
    if !unit.eq_ignore_ascii_case("bytes")||spec.contains(','){return Range::Ignore}
    let Some((a,b))=spec.split_once('-')else{return Range::Ignore};
    let parse=|s:&str|->Option<u64>{(!s.is_empty()&&s.bytes().all(|b|b.is_ascii_digit())).then(||s.parse().ok()).flatten()};
    if a.is_empty(){
        let Some(n)=parse(b)else{return Range::Ignore};
        if n==0||len==0{return Range::Unsatisfiable}
        return Range::Bytes(len.saturating_sub(n),len-1)
    }
    let Some(start)=parse(a)else{return Range::Ignore};
    let end=if b.is_empty(){u64::MAX}else{let Some(end)=parse(b)else{return Range::Ignore};end};
    if end<start{return Range::Ignore}
    if start>=len{return Range::Unsatisfiable}
    Range::Bytes(start,end.min(len-1))
}
fn bad()->io::Error{io::Error::from(io::ErrorKind::InvalidData)}

#[derive(Clone,Copy,Debug,PartialEq,Eq)]
enum Encoding{Identity,Gzip,Br}
impl Encoding{
    fn name(self)->&'static str{match self{Self::Identity=>"identity",Self::Gzip=>"gzip",Self::Br=>"br"}}
    fn suffix(self)->&'static str{match self{Self::Identity=>"",Self::Gzip=>".gz",Self::Br=>".br"}}
}
#[derive(Clone,Copy,Debug)]
struct Encodings{identity:u16,gzip:u16,br:u16}
fn qvalue(value:&str)->Option<u16>{
    let (int,frac)=value.trim().split_once('.').unwrap_or((value.trim(),""));
    if !matches!(int,"0"|"1")||frac.len()>3||!frac.bytes().all(|b|b.is_ascii_digit()){return None}
    let fraction=frac.bytes().enumerate().map(|(i,b)|u16::from(b-b'0')*[100,10,1][i]).sum::<u16>();
    if int=="1"{(fraction==0).then_some(1000)}else{Some(fraction)}
}
impl Encodings{
    fn parse(headers:&HeaderMap,policy:&Policy)->Self{
        // Absent field: prefer identity. Keep explicit identity exclusion
        // meaningful even when compression is disabled for this site.
        let identity_only=Self{identity:1000,gzip:0,br:0};
        let mut identity=None::<u16>;let mut gzip=None::<u16>;let mut br=None::<u16>;let mut wildcard=None::<u16>;
        let mut total=0usize;
        for field in headers.get_all(header::ACCEPT_ENCODING).iter(){
            total=total.saturating_add(field.as_bytes().len()+1);
            if total>4096{return identity_only}
            let Ok(field)=field.to_str()else{return identity_only};
            for item in field.split(','){
                let mut parts=item.trim().split(';');
                let name=parts.next().unwrap_or("").trim();
                if name.is_empty(){continue}
                let q=match parts.next(){
                    None=>1000,
                    Some(parameter)=>{
                        let Some((key,value))=parameter.trim().split_once('=')else{continue};
                        if !key.trim().eq_ignore_ascii_case("q")||parts.next().is_some(){continue}
                        let Some(q)=qvalue(value)else{continue};q
                    }
                };
                let slot=if name.eq_ignore_ascii_case("identity"){&mut identity}
                    else if name.eq_ignore_ascii_case("gzip"){&mut gzip}
                    else if name.eq_ignore_ascii_case("br"){&mut br}
                    else if name=="*"{&mut wildcard}else{continue};
                // Conflicting duplicate tokens are conservatively minimized.
                *slot=Some(slot.map_or(q,|old|old.min(q)));
            }
        }
        Self{
            identity:identity.unwrap_or(if wildcard==Some(0){0}else{1000}),
            gzip:if policy.gzip{gzip.or(wildcard).unwrap_or(0)}else{0},
            br:if policy.brotli{br.or(wildcard).unwrap_or(0)}else{0},
        }
    }
    fn quality(self,e:Encoding)->u16{match e{Encoding::Identity=>self.identity,Encoding::Gzip=>self.gzip,Encoding::Br=>self.br}}
}
fn compressible(mime:&str)->bool{
    mime.starts_with("text/")||matches!(mime,"application/json"|"application/manifest+json"|"application/wasm"|"image/svg+xml")
}
fn read_exact(file:&File,meta:&Metadata,offset:u64,count:usize)->io::Result<Vec<u8>>{
    if !same(meta,&file.metadata()?){return Err(bad())}
    let mut data=vec![0;count];
    file.read_exact_at(&mut data,offset)?;
    if !same(meta,&file.metadata()?){return Err(bad())}
    Ok(data)
}
fn compress(data:&[u8],encoding:Encoding)->io::Result<Vec<u8>>{
    match encoding{
        Encoding::Gzip=>{
            let mut writer=flate2::GzBuilder::new().mtime(0).write(Vec::new(),flate2::Compression::new(4));
            writer.write_all(data)?;writer.finish()
        },
        Encoding::Br=>{
            let mut out=Vec::new();
            {let mut writer=brotli::CompressorWriter::new(&mut out,4096,4,22);writer.write_all(data)?;}
            Ok(out)
        },
        Encoding::Identity=>Err(bad()),
    }
}
struct Representation{
    encoding:Encoding,
    variant:Option<(File,Metadata)>,
    compression:Option<OwnedSemaphorePermit>,
}
fn choose(root:&File,path:&str,source:&Metadata,req:&Request,policy:&Policy,mime:&str)->io::Result<Option<Representation>>{
    let identity=||Representation{encoding:Encoding::Identity,variant:None,compression:None};
    // Prefer identity for GET ranges when acceptable; encoded ranges are
    // deliberately unsupported. HEAD has the same negotiation as plain GET.
    if (!req.head&&req.range_present&&req.encodings.identity>0)||!compressible(mime){
        return Ok((req.encodings.identity>0).then(identity))
    }
    let mut choices=[Encoding::Br,Encoding::Gzip,Encoding::Identity];
    choices.sort_by_key(|e|std::cmp::Reverse(req.encodings.quality(*e)));
    for encoding in choices{
        if req.encodings.quality(encoding)==0{continue}
        if encoding==Encoding::Identity{return Ok(Some(identity()))}
        if policy.precompressed{
            // Sidecars are internal confined regular-file opens next to an
            // already authorized original; never independently route suffixes.
            let candidate=format!("{path}{}",encoding.suffix());
            if let Ok(file)=routing::open_regular(root,&candidate){
                let m=file.metadata()?;
                if m.len()>0&&m.len()<=policy.max_bytes()&&
                    (m.mtime(),m.mtime_nsec())>=(source.mtime(),source.mtime_nsec())&&
                    m.modified().is_ok_and(|t|t<=SystemTime::now()){
                    return Ok(Some(Representation{encoding,variant:Some((file,m)),compression:None}))
                }
            }
        }
        if (COMPRESS_MIN..=COMPRESS_MAX).contains(&source.len()){
            if let Ok(slot)=COMPRESS_ADMISSION.get_or_init(||Arc::new(Semaphore::new(COMPRESS_SLOTS))).clone().try_acquire_owned(){
                return Ok(Some(Representation{encoding,variant:None,compression:Some(slot)}))
            }
        }
    }
    Ok(None)
}
struct StreamState{
    file:File,meta:Metadata,offset:u64,remaining:u64,permit:Arc<OwnedSemaphorePermit>,deadline:Instant,
}
// No producer or unbounded channel. Hyper demand drives one bounded blocking
// read at a time. Retain admission with each Bytes owner even after stream EOF
// or disconnect; an in-flight blocking syscall retains its own state.
fn stream_file(file:File,meta:Metadata,start:u64,count:u64,permit:Arc<OwnedSemaphorePermit>,timeout:u32)->Body{
    let state=StreamState{file,meta,offset:start,remaining:count,permit,deadline:Instant::now()+Duration::from_secs(u64::from(timeout))};
    let stream=futures_util::stream::unfold(Some(state),|state|async move{
        let mut state=state?;
        if state.remaining==0{return None}
        let left=state.deadline.saturating_duration_since(Instant::now());
        if left.is_zero(){return Some((Err(io::Error::new(io::ErrorKind::TimedOut,"static transfer deadline")),None))}
        let read=tokio::task::spawn_blocking(move||->io::Result<(Bytes,StreamState)>{
            let count=state.remaining.min(CHUNK as u64) as usize;
            let data=read_exact(&state.file,&state.meta,state.offset,count)?;
            state.offset+=count as u64;state.remaining-=count as u64;
            let chunk=Bytes::from_owner(crate::AdmittedBytes{data,_permit:state.permit.clone()});
            Ok((chunk,state))
        });
        match tokio::time::timeout(left,read).await{
            Ok(Ok(Ok((bytes,state))))=>Some((Ok(bytes),(state.remaining>0).then_some(state))),
            Ok(Ok(Err(e)))=>Some((Err(e),None)),
            Ok(Err(_))=>Some((Err(io::Error::other("static reader failed")),None)),
            Err(_)=>Some((Err(io::Error::new(io::ErrorKind::TimedOut,"static transfer deadline")),None)),
        }
    });
    Body::from_stream(stream)
}

pub fn accepts_html(headers:&HeaderMap)->bool{
    let mut quality:Option<u16>=None;
    let mut size=0usize;
    for value in headers.get_all(header::ACCEPT).iter(){
        size=size.saturating_add(value.as_bytes().len());
        if size>4096{return false}
        let Ok(value)=value.to_str()else{return false};
        for entry in value.split(','){
            let mut parts=entry.split(';');
            if !parts.next().unwrap_or("").trim().eq_ignore_ascii_case("text/html"){continue}
            let mut q=1000;let mut seen=false;
            for param in parts{
                if let Some((key,val))=param.trim().split_once('='){
                    if key.trim().eq_ignore_ascii_case("q"){
                        if seen{return false}seen=true;
                        let Some(v)=qvalue(val.trim())else{return false};q=v;
                    }
                }
            }
            quality=Some(quality.map_or(q,|old|old.min(q)));
        }
    }
    quality.is_some_and(|q|q>0)
}
fn internal_allowed(rules:Option<&crate::madosho_rules::Policy>,root:&File,path:&str,query:Option<&str>,method:&str)->bool{
    rules.is_none_or(|p|matches!(p.evaluate_with(path,query,method,Some(root)),crate::madosho_rules::Decision::Pass))
}
// A bounded listing of public, independently routable entries. The open
// directory descriptor pins the directory; /proc/self/fd is process-local
// and no tenant path is passed to read_dir. Do not follow entry symlinks.
fn list_directory(root:&File,path:&str,req:Request,policy:&Policy,permit:OwnedSemaphorePermit,
    rules:Option<&crate::madosho_rules::Policy>,query:Option<&str>,method:&str)->io::Result<Reply>{
    use std::os::fd::AsRawFd;
    use routing::PathKind;
    const MAX_ENTRIES:usize=1024;
    const MAX_HTML:usize=256*1024;
    if !req.allowed{return Ok(Response::builder().status(StatusCode::METHOD_NOT_ALLOWED).header(header::ALLOW,"GET, HEAD")
        .header(header::CACHE_CONTROL,"no-store").body(Body::empty()).unwrap())}
    if req.encodings.identity==0{return Ok(Response::builder().status(StatusCode::NOT_ACCEPTABLE)
        .header(header::CACHE_CONTROL,"no-store").header(header::VARY,"Accept-Encoding").body(Body::empty()).unwrap())}
    fn escape(s:&str)->String{
        let mut out=String::new();
        for c in s.chars(){match c{'&'=>out.push_str("&amp;"),'<'=>out.push_str("&lt;"),'>'=>out.push_str("&gt;"),'"'=>out.push_str("&quot;"),'\''=>out.push_str("&#39;"),_=>out.push(c)}}
        out
    }
    fn segment(s:&str)->String{
        let mut out=String::new();
        for b in s.bytes(){
            if b.is_ascii_alphanumeric()||matches!(b,b'-'|b'_'|b'.'|b'~'){out.push(b as char)}
            else{use std::fmt::Write as _;let _=write!(&mut out,"%{b:02X}");}
        }
        out
    }
    let dir=routing::open_directory(root,path)?;
    let mut entries=Vec::new();
    for (i,entry) in std::fs::read_dir(format!("/proc/self/fd/{}",dir.as_raw_fd()))?.enumerate(){
        if i>=MAX_ENTRIES{return Err(bad())}
        let name=entry?.file_name();
        let Some(name)=name.to_str()else{continue};
        let candidate=format!("{path}{name}");
        if routing::normalize(&candidate).as_deref()!=Some(candidate.as_str()){continue}
        let is_dir=match routing::path_kind(&dir,&format!("/{name}")){
            Ok(PathKind::Directory)=>true,
            Ok(PathKind::File) if policy.mime(&candidate).is_some()=>false,
            _=>continue,
        };
        let suffix=if is_dir{"/"}else{""};
        let target=format!("{candidate}{suffix}");
        if routing::normalize(&target).as_deref()!=Some(target.as_str())||!internal_allowed(rules,root,&target,query,method){continue}
        entries.push((name.to_owned(),is_dir));
    }
    entries.sort_unstable_by(|a,b|b.1.cmp(&a.1).then_with(||a.0.cmp(&b.0)));
    let mut html=String::from("<!doctype html><html lang=\"en\"><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\"><title>Directory listing</title><h1>Directory listing</h1><ul>");
    for (name,is_dir) in entries{
        let suffix=if is_dir{"/"}else{""};
        use std::fmt::Write as _;
        let _=write!(&mut html,"<li><a href=\"{}{suffix}\">{}{suffix}</a></li>",segment(&name),escape(&name));
        if html.len()>MAX_HTML-32{return Err(bad())}
    }
    html.push_str("</ul></html>");
    let len=html.len();
    let body=if req.head{Body::empty()}else{admitted_body(html.into_bytes(),Arc::new(permit))};
    Ok(Response::builder().status(StatusCode::OK)
        .header(header::CONTENT_TYPE,"text/html; charset=utf-8").header(header::CONTENT_LENGTH,len.to_string())
        .header(header::CACHE_CONTROL,"no-store").header(header::VARY,"Accept-Encoding")
        .header(header::X_CONTENT_TYPE_OPTIONS,"nosniff").header("content-security-policy","default-src 'none'; base-uri 'none'; frame-ancestors 'none'")
        .header("referrer-policy","no-referrer").body(body).unwrap())
}
pub fn dispatch(root:&File,path:&str,req:Request,policy:&Policy,permit:OwnedSemaphorePermit,
    rules:Option<&crate::madosho_rules::Policy>,query:Option<&str>,method:&str,redirect:Option<&str>,spa:bool,listing:bool)->io::Result<Option<Reply>>{
    use routing::PathKind;
    if let Some(location)=redirect{
        if routing::path_kind(root,path)?==PathKind::Directory{
            let target=format!("{path}/");
            if !internal_allowed(rules,root,&target,query,method){return Err(bad())}
            return Ok(Some(Response::builder().status(StatusCode::PERMANENT_REDIRECT)
                .header(header::LOCATION,location).header(header::CACHE_CONTROL,"no-store").body(Body::empty()).map_err(|_|bad())?))
        }
    }
    if path.ends_with('/'){
        for name in &policy.index_files{
            let candidate=format!("{path}{name}");
            if routing::normalize(&candidate).as_deref()!=Some(candidate.as_str()){return Err(bad())}
            match routing::path_kind(root,&candidate)?{
                PathKind::Missing=>continue,
                PathKind::Directory=>return Err(bad()),
                PathKind::File=>{
                    if !internal_allowed(rules,root,&candidate,query,method){return Err(bad())}
                    return serve(root,&candidate,policy.mime(&candidate).ok_or_else(bad)?,req,policy,permit).map(Some)
                }
            }
        }
        if listing&&routing::path_kind(root,path)?==PathKind::Directory{
            return list_directory(root,path,req,policy,permit,rules,query,method).map(Some)
        }
    }else if let Some(mime)=policy.mime(path){
        let allowed=req.allowed;
        return match serve(root,path,mime,req,policy,permit){
            Ok(reply)=>Ok(Some(reply)),
            Err(e) if e.kind()==io::ErrorKind::NotFound&&!allowed=>Ok(None),
            Err(e)=>Err(e),
        }
    }
    if spa&&routing::path_kind(root,path)?==PathKind::Missing{
        let target=&policy.spa_index;
        if !internal_allowed(rules,root,target,query,method){return Err(bad())}
        let mut reply=serve(root,target,policy.mime(target).ok_or_else(bad)?,req,policy,permit)?;
        reply.headers_mut().append(header::VARY,axum::http::HeaderValue::from_static("Accept"));
        return Ok(Some(reply))
    }
    Ok(None)
}
pub fn serve(root:&File,path:&str,mime:&str,req:Request,policy:&Policy,permit:OwnedSemaphorePermit)->io::Result<Reply>{
    let file=routing::open_regular(root,path)?;
    serve_open(root,path,mime,req,policy,permit,file)
}
pub(crate) fn serve_open(root:&File,path:&str,mime:&str,req:Request,policy:&Policy,permit:OwnedSemaphorePermit,file:File)->io::Result<Reply>{
    let source=file.metadata()?;
    if source.len()>policy.max_bytes(){return Err(bad())}
    if !req.allowed{
        return Ok(Response::builder().status(StatusCode::METHOD_NOT_ALLOWED).header(header::ALLOW,"GET, HEAD").body(Body::empty()).unwrap())
    }
    let vary=policy.gzip||policy.brotli;
    let Some(Representation{encoding,variant,compression})=choose(root,path,&source,&req,policy,mime)?else{
        return Ok(Response::builder().status(StatusCode::NOT_ACCEPTABLE)
            .header(header::VARY,"Accept-Encoding").header(header::CACHE_CONTROL,"no-store").body(Body::empty()).unwrap())
    };
    let tag=etag(&source,encoding,variant.as_ref().map(|(_,m)|m));
    let now=seconds(SystemTime::now()).ok_or_else(bad)?;
    let modified=source.modified().ok().and_then(seconds).filter(|m|*m<=now);
    let modified=match variant.as_ref(){
        Some((_,m))=>modified.zip(m.modified().ok().and_then(seconds).filter(|m|*m<=now)).map(|(a,b)|a.max(b)),
        None=>modified,
    };
    let age=if mime.starts_with("text/html"){0}else{policy.cache_max_age};
    let cache=if age==0{"no-cache".to_owned()}else{format!("max-age={age}")};
    let mut res=Response::builder().header(header::CONTENT_TYPE,mime)
        .header(header::X_CONTENT_TYPE_OPTIONS,"nosniff")
        .header(header::ACCEPT_RANGES,if encoding==Encoding::Identity{"bytes"}else{"none"})
        .header(header::ETAG,tag.as_str()).header(header::CACHE_CONTROL,cache)
        .header(header::EXPIRES,httpdate::fmt_http_date(now+Duration::from_secs(age.into())));
    // Always vary if negotiation is possible, including identity and 304.
    // Even a disabled site can return 406 for explicit identity exclusion.
    if vary||req.encodings.identity==0{res=res.header(header::VARY,"Accept-Encoding")}
    if encoding!=Encoding::Identity{res=res.header(header::CONTENT_ENCODING,encoding.name())}
    if let Some(m)=modified{res=res.header(header::LAST_MODIFIED,httpdate::fmt_http_date(m))}
    if !same(&source,&file.metadata()?){return Err(bad())}
    if let Some((v,m))=&variant{if !same(m,&v.metadata()?){return Err(bad())}}
    let not_modified=if req.if_none_match_present{req.if_none_match.as_deref().is_some_and(|s|weak_match(s,&tag))}
        else{req.if_modified_since.as_deref().and_then(|s|httpdate::parse_http_date(s).ok()).zip(modified).is_some_and(|(since,m)|m<=since)};
    if not_modified{
        return Ok(res.status(StatusCode::NOT_MODIFIED).body(Body::empty()).unwrap())
    }
    let permit=Arc::new(permit);
    if let Some(_slot)=compression{
        // Static compression only; bounded input and concurrent encoders.
        // HEAD performs the same encoding to produce an accurate length.
        let input=read_exact(&file,&source,0,source.len() as usize)?;
        let data=compress(&input,encoding)?;
        let len=data.len();
        return Ok(res.header(header::CONTENT_LENGTH,len.to_string())
            .body(if req.head{Body::empty()}else{admitted_body(data,permit)}).unwrap())
    }
    let (file,meta)=variant.unwrap_or((file,source));
    let len=meta.len();
    // HEAD ignores Range. Weak ETags cannot satisfy If-Range. Conservatively
    // accept a date only if exact and at least 60s older than response time.
    let range_allowed=encoding==Encoding::Identity&&!req.head&&(!req.if_range_present||req.if_range.as_deref().and_then(|s|httpdate::parse_http_date(s).ok())
        .zip(modified).is_some_and(|(date,m)|date==m&&now.duration_since(m).is_ok_and(|d|d>=Duration::from_secs(60))));
    let selected=if range_allowed{req.range.as_deref().map(|v|range(v,len)).unwrap_or(Range::Ignore)}else{Range::Ignore};
    let (start,count)=match selected{
        Range::Unsatisfiable=>return Ok(res.status(StatusCode::RANGE_NOT_SATISFIABLE)
            .header(header::CONTENT_RANGE,format!("bytes */{len}")).header(header::CONTENT_LENGTH,"0").body(Body::empty()).unwrap()),
        Range::Bytes(a,b)=>{
            res=res.status(StatusCode::PARTIAL_CONTENT).header(header::CONTENT_RANGE,format!("bytes {a}-{b}/{len}"));
            (a,b-a+1)
        },
        Range::Ignore=>(0,len)
    };
    let body=if req.head||count==0{Body::empty()}
        else if count<=CHUNK as u64{admitted_body(read_exact(&file,&meta,start,count as usize)?,permit)}
        else{stream_file(file,meta,start,count,permit,policy.stream_timeout_seconds)};
    Ok(res.header(header::CONTENT_LENGTH,count.to_string()).body(body).unwrap())
}
#[cfg(test)]
mod tests{
    use super::*;
    #[test]fn ranges(){
        assert_eq!(range("bytes=2-5",10),Range::Bytes(2,5));
        assert_eq!(range("bytes=8-",10),Range::Bytes(8,9));
        assert_eq!(range("bytes=-3",10),Range::Bytes(7,9));
        assert_eq!(range("bytes=-99",10),Range::Bytes(0,9));
        assert_eq!(range("bytes=10-",10),Range::Unsatisfiable);
        assert_eq!(range("bytes=0-1",0),Range::Unsatisfiable);
        assert_eq!(range("bytes=1-0",10),Range::Ignore);
        assert_eq!(range("bytes=1-2,4-5",10),Range::Ignore);
        assert_eq!(range("other=1-2",10),Range::Ignore);
    }
    #[test]fn encoding_quality(){
        assert_eq!(qvalue("0.3"),Some(300));assert_eq!(qvalue("0.025"),Some(25));
        assert_eq!(qvalue("1.000"),Some(1000));assert_eq!(qvalue("1.001"),None);
        assert_eq!(qvalue("0.1234"),None);
        let mut h=HeaderMap::new();let policy=Policy{gzip:true,brotli:true,..Policy::default()};
        h.insert(header::ACCEPT_ENCODING,"gzip;q=0.5, br;q=0.8, identity;q=0".parse().unwrap());
        let e=Encodings::parse(&h,&policy);
        assert_eq!((e.gzip,e.br,e.identity),(500,800,0));
        h.insert(header::ACCEPT_ENCODING,"*;q=0, gzip".parse().unwrap());
        let e=Encodings::parse(&h,&policy);
        assert_eq!((e.gzip,e.br,e.identity),(1000,0,0));
        h.insert(header::ACCEPT_ENCODING,"br;q=1, br;q=0".parse().unwrap());
        let e=Encodings::parse(&h,&policy);
        assert_eq!((e.gzip,e.br,e.identity),(0,0,1000));
    }
    #[test]fn tags(){
        let tag="W/\"abc\"";
        assert!(weak_match("\"no,other\", W/\"abc\"",tag));
        assert!(weak_match("\"abc\"",tag));
        assert!(weak_match("*",tag));
        assert!(!weak_match("W/\"abc\", invalid",tag));
        assert!(!weak_match("W/\"abcd\"",tag));
        assert!(!weak_match("\"abc\",",tag));
    }
}
