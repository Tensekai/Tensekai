//! Original Tensei owner inside the complete HTTP server. Qualification includes
//! buffered registration, confirmed native DB resets, constrained TLS/handoff,
//! protected generation replacement and a native SQL scheduler candidate.
//! Keep the activation boundaries until the combined release gates pass.
use super::*;
#[path="probe_scheduler.rs"]
mod scheduler;
#[repr(C)]
struct Span { ptr:*const u8, len:usize }
impl Span { fn of(v:&[u8])->Self{Self{ptr:v.as_ptr(),len:v.len()}} }
#[repr(C)]
struct Header { name:Span, value:Span }
#[derive(Default)]
struct RequestHeaderScratch { names:Vec<u8>, headers:Vec<Header> }
impl RequestHeaderScratch {
    fn prepare(&mut self,job:&Job)->&[Header]{
        let name_bytes=job.vars.iter().filter_map(|(k,v)|{
            if v.is_empty(){return None}
            k.strip_prefix("HTTP_").map(str::len)
        }).sum();
        // Reserve before taking spans, so growing the arena cannot relocate
        // a previously published name. Values only borrow the bound Job.
        self.names.reserve(name_bytes);
        for (k,v) in &job.vars{
            if v.is_empty(){continue}
            let name=match k.as_ref(){
                "CONTENT_TYPE"=>Span::of(b"content-type"),
                "CONTENT_LENGTH"=>Span::of(b"content-length"),
                k if k.starts_with("HTTP_")=>{
                    let offset=self.names.len();
                    self.names.extend(k.as_bytes()[5..].iter().map(|&b|if b==b'_'{b'-'}else{b.to_ascii_lowercase()}));
                    Span::of(&self.names[offset..])
                },
                _=>continue,
            };
            self.headers.push(Header{name,value:Span::of(v.as_bytes())});
        }
        &self.headers
    }
    fn clear(&mut self){
        self.headers.clear();
        self.names.fill(0);
        self.names.clear();
    }
}
fn request_header_fields(job:&Job)->impl Iterator<Item=(String,&String)>+ '_{
    job.vars.iter().filter_map(|(k,v)|{
        let name=match k.as_ref(){
            "CONTENT_TYPE"=>"content-type".to_owned(),
            "CONTENT_LENGTH"=>"content-length".to_owned(),
            k if k.starts_with("HTTP_")=>k[5..].to_ascii_lowercase().replace('_',"-"),
            _=>return None,
        };
        (!v.is_empty()).then_some((name,v))
    })
}
fn legacy_dispatch_control()->bool{
    std::env::var("GITHUB_ACTIONS").as_deref()==Ok("true")
        &&std::env::var("TENSEKAI_CI_LEGACY_DISPATCH").as_deref()==Ok("1")
}
fn reuse_header_arena()->bool{
    !legacy_dispatch_control()||std::env::var("TENSEKAI_CI_REUSE_HEADER_ARENA").as_deref()==Ok("1")
}
#[repr(C)]
struct Output { body:*mut u8, headers:*mut u8, body_cap:usize,header_cap:usize,body_len:usize,header_len:usize,status:i32 }
extern "C" {
    fn tensei_global_init(ini:*const c_char)->i32;
    fn tensei_global_init_managed(ini:*const c_char)->i32;
    fn tensei_global_end();
    fn tensei_owner_init(owner:u32)->i32;
    fn tensei_owner_end();
    fn tensei_owner_buffered_ready()->i32;
    fn tensei_http_request_buffered(method:Span,uri:Span,body:Span,headers:*const Header,n:usize,server:*const Header,vars_n:usize,out:*mut Output,window:u32)->i32;
    fn tensei_http_request(method:Span,uri:Span,body:Span,headers:*const Header,n:usize,out:*mut Output,window:u32)->i32;
}
pub fn init(ini:&CString)->Result<(),Box<dyn std::error::Error>>{
    if unsafe{tensei_global_init(ini.as_ptr())}!=1{return Err("probe startup failed".into())}
    Ok(())
}
// Only main's authenticated protected release admission uses this entrypoint.
pub fn init_managed(ini:&CString)->Result<(),Box<dyn std::error::Error>>{
    if unsafe{tensei_global_init_managed(ini.as_ptr())}!=1{return Err("managed probe startup failed".into())}
    Ok(())
}
pub fn shutdown(owners:usize){
    unsafe{tensei_global_end()};
    println!("TENSEKAI_PRODUCT_PROBE_DRAINED owners={owners}");
}
pub fn run(rx:crossbeam_channel::Receiver<Job>,ready:std::sync::mpsc::SyncSender<()>,p:Arc<Persistent>,id:usize,wake:Option<Arc<crate::probe_wake::WakeHub>>){
    if let Ok(width)=std::env::var("TENSEKAI_PROBE_FIBER_SLOTS"){
        return scheduler::run(rx,ready,p,id,width.parse().expect("validated probe scheduler width"),wake);
    }
    struct FailClosed;
    impl Drop for FailClosed{fn drop(&mut self){if std::thread::panicking(){std::process::abort()}}}
    let _guard=FailClosed;
    let generation=p.generation().expect("probe generation before initialization");
    assert_eq!(unsafe{tensei_owner_init(id as u32)},1);
    let buffered=unsafe{tensei_owner_buffered_ready()}==1;
    assert_eq!(p.generation().ok(),Some(generation));
    let mut body=vec![0u8;65536];let mut headers=vec![0u8;16384];
    let reuse=reuse_header_arena();
    let mut scratch=RequestHeaderScratch::default();
    let mut server_scratch=Vec::new();
    let(mut admitted,mut completed,mut abandoned)=(0u64,0u64,0u64);
    println!("TENSEKAI_PRODUCT_PROBE_OWNER_READY owner={id}");
    ready.send(()).expect("probe readiness receiver");
    while let Ok(mut job)=rx.recv(){
        let Some(tx)=job.reply.take() else{continue};
        if tx.is_closed(){continue}
        assert!(job.cache.is_none(),"probe fixture forbids response cache");
        // An invalidated snapshot is never reused for a new request.
        if p.generation().ok()!=Some(generation){let _=tx.send(plain(StatusCode::SERVICE_UNAVAILABLE,"Probe generation invalidated"));continue}
        // Preserve existing probe request/response bounds. No fixture shortcut.
        if job.body.len()>65536{let _=tx.send(plain(StatusCode::PAYLOAD_TOO_LARGE,"Request too large"));continue}
        if !matches!(job.method.as_str(),"GET"|"HEAD"|"POST"|"DELETE")&&
            !(buffered&&matches!(job.method.as_str(),"PUT"|"PATCH"|"OPTIONS")){
            let _=tx.send(plain(StatusCode::METHOD_NOT_ALLOWED,"Unsupported buffered method"));continue
        }
        if buffered&&job.content_type.split(';').next().unwrap_or("").trim().eq_ignore_ascii_case("multipart/form-data"){
            let _=tx.send(plain(StatusCode::UNSUPPORTED_MEDIA_TYPE,"Multipart requires the full SAPI handler"));continue
        }
        // Only canonical headers surviving the product's ingress policy.
        let (fields,hs_owned);
        let hs=if reuse{scratch.prepare(&job)}else{
            fields=request_header_fields(&job).collect::<Vec<_>>();
            hs_owned=fields.iter().map(|(k,v)|Header{name:Span::of(k.as_bytes()),value:Span::of(v.as_bytes())}).collect::<Vec<_>>();
            &hs_owned
        };
        let mut out=Output{body:body.as_mut_ptr(),headers:headers.as_mut_ptr(),body_cap:body.len(),header_cap:headers.len(),body_len:0,header_len:0,status:0};
        admitted+=1;
        let m=Span::of(job.method.as_bytes());let u=Span::of(job.uri.as_bytes());let b=Span::of(&job.body);
        // Do not synthesize CGI metadata from untrusted HTTP headers. The
        // actual ingress constructs and canonicalizes this separate map.
        let result=if buffered{
            let mut fresh_server=Vec::new();
            let server=if reuse{&mut server_scratch}else{&mut fresh_server};
            server.extend(job.vars.iter().map(|(k,v)|Header{name:Span::of(k.as_bytes()),value:Span::of(v.as_bytes())}));
            let result=unsafe{tensei_http_request_buffered(m,u,b,hs.as_ptr(),hs.len(),server.as_ptr(),server.len(),&mut out,0)};
            server.clear();
            result
        }else{unsafe{tensei_http_request(m,u,b,hs.as_ptr(),hs.len(),&mut out,0)}};
        scratch.clear();
        assert_eq!(result,1);
        // The original engine has finished restore before returning here.
        assert!(out.body_len<=body.len()&&out.header_len<=headers.len());
        let status=StatusCode::from_u16(out.status.try_into().unwrap()).unwrap();
        let mut lines=Vec::with_capacity(out.header_len);
        let mut pos=0;
        while pos<out.header_len{
            assert!(out.header_len-pos>=4);
            let k=u16::from_be_bytes([headers[pos],headers[pos+1]])as usize;
            let v=u16::from_be_bytes([headers[pos+2],headers[pos+3]])as usize;
            pos+=4;assert!(k+v<=out.header_len-pos);
            let name=HeaderName::from_bytes(&headers[pos..pos+k]).unwrap();pos+=k;
            let value=HeaderValue::from_bytes(&headers[pos..pos+v]).unwrap();pos+=v;
            lines.extend_from_slice(name.as_str().as_bytes());lines.extend_from_slice(b": ");
            lines.extend_from_slice(value.as_bytes());lines.push(b'\n');
        }
        let mut r=response_headers(status,&lines,admitted_body(body[..out.body_len].to_vec(),job._admission.clone()));
        r.headers_mut().insert("x-tensei-owner",HeaderValue::from_str(&id.to_string()).unwrap());
        if tx.send(r).is_ok(){completed+=1}else{abandoned+=1}
    }
    assert_eq!(admitted,completed+abandoned);
    if reuse{println!("TENSEKAI_PROBE_HEADER_ARENA owner={id} requests={admitted}");}
    unsafe{tensei_owner_end()};
    println!("TENSEKAI_PRODUCT_PROBE_OWNER_DRAINED owner={id} admitted={admitted} completed={completed} abandoned={abandoned}");
}
