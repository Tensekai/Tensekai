//! First integration boundary: the original Tensei owner executes inside the
//! full server process, behind its actual routing, admission and response path.
//! Not a production activation: a generation change invalidates the fixture;
//! generic SAPI lifecycle, DB reset and concurrent suspended worlds are pending.
use super::*;
#[path="probe_scheduler.rs"]
mod scheduler;
#[repr(C)]
struct Span { ptr:*const u8, len:usize }
impl Span { fn of(v:&[u8])->Self{Self{ptr:v.as_ptr(),len:v.len()}} }
#[repr(C)]
struct Header { name:Span, value:Span }
#[repr(C)]
struct Output { body:*mut u8, headers:*mut u8, body_cap:usize,header_cap:usize,body_len:usize,header_len:usize,status:i32 }
extern "C" {
    fn tensei_global_init(ini:*const c_char)->i32;
    fn tensei_global_init_product(ini:*const c_char,bootstrap:*const c_char,kage:i32,streaming:i32)->i32;
    fn tensei_configure_restore_verification(interval:u64,step:u64)->i32;
    fn tensei_global_end();
    fn tensei_owner_init(owner:u32)->i32;
    fn tensei_owner_end();
    fn tensei_http_request(method:Span,uri:Span,body:Span,headers:*const Header,n:usize,out:*mut Output,window:u32)->i32;
}
pub fn init(ini:&CString,interval:u64,step:u64)->Result<(),Box<dyn std::error::Error>>{
    if unsafe{tensei_configure_restore_verification(interval,step)}!=1{return Err("invalid restore verification configuration".into())}
    if unsafe{tensei_global_init(ini.as_ptr())}!=1{return Err("probe startup failed".into())}
    Ok(())
}
pub fn init_product(ini:&CString,bootstrap:&CString,interval:u64,step:u64,kage:bool,streaming:bool)->Result<(),Box<dyn std::error::Error>>{
    if unsafe{tensei_configure_restore_verification(interval,step)}!=1{return Err("invalid restore verification configuration".into())}
    if unsafe{tensei_global_init_product(ini.as_ptr(),bootstrap.as_ptr(),if kage{1}else{0},i32::from(streaming))}!=1{return Err("snapshot startup failed".into())}
    Ok(())
}
pub fn run_product(rx:crossbeam_channel::Receiver<Job>,ready:std::sync::mpsc::SyncSender<()>,p:Arc<Persistent>,id:usize,width:usize,wake:Option<Arc<crate::probe_wake::WakeHub>>,routes:Arc<Vec<String>>){
    scheduler::run(rx,ready,p,id,width,wake,true,routes);
}
pub fn shutdown(owners:usize){
    unsafe{tensei_global_end()};
    println!("TENSEKAI_PRODUCT_PROBE_DRAINED owners={owners}");
}
pub fn run(rx:crossbeam_channel::Receiver<Job>,ready:std::sync::mpsc::SyncSender<()>,p:Arc<Persistent>,id:usize,wake:Option<Arc<crate::probe_wake::WakeHub>>){
    if let Ok(width)=std::env::var("TENSEKAI_PROBE_FIBER_SLOTS"){
        return scheduler::run(rx,ready,p,id,width.parse().expect("validated probe scheduler width"),wake,false,Arc::new(Vec::new()));
    }
    struct FailClosed;
    impl Drop for FailClosed{fn drop(&mut self){if std::thread::panicking(){std::process::abort()}}}
    let _guard=FailClosed;
    let generation=p.generation().expect("probe generation before initialization");
    assert_eq!(unsafe{tensei_owner_init(id as u32)},1);
    assert_eq!(p.generation().ok(),Some(generation));
    let mut body=vec![0u8;65536];let mut headers=vec![0u8;16384];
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
        if job.method!="GET"&&job.method!="HEAD"&&job.method!="POST"&&job.method!="DELETE"{
            let _=tx.send(plain(StatusCode::METHOD_NOT_ALLOWED,"Unsupported fixture method"));continue
        }
        // Only canonical headers surviving the product's ingress policy.
        let fields:Vec<_>=job.vars.iter().filter_map(|(k,v)|{
            let name=match k.as_ref(){
                "CONTENT_TYPE"=>"content-type".to_owned(),
                "CONTENT_LENGTH"=>"content-length".to_owned(),
                k if k.starts_with("HTTP_")=>k[5..].to_ascii_lowercase().replace('_',"-"),
                _=>return None,
            };
            (!v.is_empty()).then_some((name,v))
        }).collect();
        let hs:Vec<_>=fields.iter().map(|(k,v)|Header{name:Span::of(k.as_bytes()),value:Span::of(v.as_bytes())}).collect();
        let mut out=Output{body:body.as_mut_ptr(),headers:headers.as_mut_ptr(),body_cap:body.len(),header_cap:headers.len(),body_len:0,header_len:0,status:0};
        admitted+=1;
        assert_eq!(unsafe{tensei_http_request(Span::of(job.method.as_bytes()),Span::of(job.uri.as_bytes()),Span::of(&job.body),hs.as_ptr(),hs.len(),&mut out,0)},1);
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
    unsafe{tensei_owner_end()};
    println!("TENSEKAI_PRODUCT_PROBE_OWNER_DRAINED owner={id} admitted={admitted} completed={completed} abandoned={abandoned}");
}
