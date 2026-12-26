//! Original Tensei snapshot owner, cooperative native SQL read qualification.
//! Only scalar readiness tickets leave this thread. A suspended Frame keeps
//! the HTTP admission, output backing memory and detached Zend world alive.
use super::*;
use isekai_fixed32_readiness as broker;
use std::time::{Duration,Instant};
use crate::owner_wait as local_wait;
enum Waits { Tokio, Local(local_wait::LocalWait) }
impl Waits {
    fn submit(&mut self,id:usize,g:u64,fd:i32,ms:u64,interest:i32)->u64{match self{
        Self::Tokio=>broker::isekai_ready_submit_interest(id as u32,g,fd,ms,interest),
        Self::Local(w)=>w.submit(id,g,fd,ms,interest)
    }}
    fn cancel(&mut self,id:usize,g:u64,t:u64)->bool{match self{
        Self::Tokio=>broker::isekai_ready_cancel(id as u32,g,t)==1,Self::Local(w)=>w.cancel(id,g,t)
    }}
    fn take(&mut self,vacant:bool)->Option<(usize,u64,u64,i32)>{match self{
        Self::Tokio=>{
            let(mut id,mut g,mut t,mut status)=(0,0,0,-1);
            match unsafe{broker::isekai_ready_take(2,&mut id,&mut g,&mut t,&mut status)}{
                0=>None,1=>Some((id as usize,g,t,status)),_=>panic!("bad broker completion")
            }
        },
        // Bound wait for newly arriving HTTP work when there is spare capacity.
        // When all slots are waiting, retain the original cancellation cadence.
        Self::Local(w)=>w.take(if vacant{Duration::from_micros(100)}else{Duration::from_millis(2)})
    }}
    fn ready_now(&mut self)->Option<(usize,u64,u64,i32)>{match self{
        Self::Local(w)=>w.take(Duration::ZERO),Self::Tokio=>None
    }}
    fn ready_age_ns(&mut self)->Option<u128>{match self{Self::Local(w)=>w.observed_age_ns().map(u128::from),Self::Tokio=>isekai_fixed32_readiness::isekai_ready_age_ns()}}
    fn shutdown(self){match self{Self::Tokio=>{
        assert_eq!(broker::isekai_ready_pending(),0);assert_eq!(broker::isekai_ready_shutdown(),1)
    },Self::Local(w)=>assert_eq!(w.pending(),0)}}
}
#[derive(Default)]
struct Phases { arm:Vec<u64>, start:Vec<u64>, resume:Vec<u64>, take:Vec<u64>, ready_age:Vec<u64>, residence:Vec<u64> }
fn sample(v:&mut Vec<u64>,value:u128){if v.len()<65_536{v.push(value.min(u64::MAX as u128) as u64)}}
fn summarize(v:&mut Vec<u64>)->String{
    if v.is_empty(){return "NA".to_owned()}
    v.sort_unstable();let n=v.len()-1;
    format!("{}/{}/{}",v[n*50/100],v[n*95/100],v[n*99/100])
}

extern "C" {
    fn tensei_scheduler_owner_init(owner:u32,width:u32)->i32;
    fn tensei_scheduler_owner_end();
    fn tensei_scheduler_begin(id:u32,method:Span,uri:Span,body:Span,headers:*const Header,n:usize,server:*const Header,server_n:usize,out:*mut Output,stream:*mut std::ffi::c_void,body_buffer:*mut std::ffi::c_void,header_buffer:*mut std::ffi::c_void,stream_allowed:i32,direct:i32,cancel:extern "C" fn(*const std::ffi::c_void)->i32,context:*const std::ffi::c_void,wait_ns:*mut u64)->i32;
    fn tensei_scheduler_resume(id:u32,outcome:i32)->i32;
    fn tensei_scheduler_direct(method:Span,uri:Span,body:Span,headers:*const Header,n:usize,out:*mut Output,
        cancel:extern "C" fn(*const std::ffi::c_void)->i32,context:*const std::ffi::c_void)->u64;
    fn pr_isekai_grace_owner_idle(idle:i32);
    fn pr_isekai_grace_stats(attempts:*mut u64,ready:*mut u64,elapsed:*mut u64);
    fn pr_isekai_wait_take(fd:*mut i32,ms:*mut u64,interest:*mut i32)->i32;
}
// An owner-local, fixed-size performance hint. It contains no response,
// credentials, PHP state or SQL text. Unknown/colliding/conditional routes
// are safe: the direct path can still perform and cancel native I/O once.
const HINTS:usize=1024;
#[derive(Clone,Copy,Default)]
struct Hint { key:u64, score:u8 }
struct Demand { entries:[Hint;HINTS], hash:std::collections::hash_map::RandomState, threshold:u64 }
impl Demand {
    fn new(threshold:u64)->Self{Self{entries:[Hint::default();HINTS],hash:Default::default(),threshold}}
    fn key(&self,job:&Job)->u64{
        use std::hash::{BuildHasher,Hasher};
        let mut h=self.hash.build_hasher();
        h.write(job.method.as_bytes());h.write_u8(0);
        // Query/body may select different behavior; learning never changes
        // semantics, and ignores unbounded user-provided parameter values.
        h.write(job.uri.split('?').next().unwrap_or("").as_bytes());h.finish()
    }
    fn slow(&mut self,key:u64)->bool{
        let e=&mut self.entries[key as usize%HINTS];
        if e.key!=key||e.score==0{return false}
        e.score-=1;true
    }
    fn observe(&mut self,key:u64,slow:bool){
        let e=&mut self.entries[key as usize%HINTS];
        if e.key!=key{*e=Hint{key,score:0};}
        if slow{e.score=32;}else{e.score=e.score.saturating_sub(1);}
    }
}
extern "C" fn direct_cancel(context:*const std::ffi::c_void)->i32{
    // The native call is synchronous and owns no Rust references beyond
    // its return. The Job remains bound and only its reply is inspected.
    let stream=unsafe{&*context.cast::<streaming::cooperative::Stream>()};
    i32::from(stream.closed())
}
#[no_mangle]
pub extern "C" fn pr_snapshot_response_grow(buffer:*mut std::ffi::c_void,needed:usize,limit:usize)->*mut u8{
    if buffer.is_null()||needed>limit||limit>16*1024*1024{return std::ptr::null_mut()}
    let buffer=unsafe{&mut *buffer.cast::<Vec<u8>>()};
    if needed>buffer.len(){
        if buffer.try_reserve_exact(needed-buffer.len()).is_err(){return std::ptr::null_mut()}
        buffer.resize(needed,0);
    }
    buffer.as_mut_ptr()
}
struct Frame {
    job:Option<Job>,stream:Option<streaming::cooperative::Stream>,body:Vec<u8>,headers:Vec<u8>,names:Vec<u8>,spans:Vec<Header>,output:Output,generation:u64,ticket:u64,armed:Option<Instant>,
}
impl Frame {
    fn allocate()->Box<Self>{
        let mut body=vec![0;65536];let mut headers=vec![0;16384];
        let output=Output{body:body.as_mut_ptr(),headers:headers.as_mut_ptr(),body_cap:body.len(),
            header_cap:headers.len(),body_len:0,header_len:0,status:0};
        Box::new(Self{job:None,stream:None,body,headers,names:Vec::new(),spans:Vec::new(),output,generation:0,ticket:0,armed:None})
    }
    fn bind(&mut self,mut job:Job){
        assert!(self.job.is_none());
        self.stream=Some(streaming::cooperative::Stream::new(job.reply.take().unwrap(),job._admission.clone(),job.method!="HEAD"));
        self.job=Some(job);
        self.output.body_len=0;self.output.header_len=0;self.output.status=0;
        self.generation=0;self.ticket=0;self.armed=None;
    }
    fn recycle(&mut self){
        // The completed C call has already detached the Zend world. Do not
        // retain admissions, headers or response bytes across requests.
        assert!(self.output.body_len<=self.body.len()&&self.output.header_len<=self.headers.len());
        self.body[..self.output.body_len].fill(0);
        self.headers[..self.output.header_len].fill(0);
        if self.body.len()>65536{self.body.truncate(65536);self.body.shrink_to_fit();}
        if self.headers.len()>16384{self.headers.truncate(16384);self.headers.shrink_to_fit();}
        self.output.body=self.body.as_mut_ptr();self.output.body_cap=self.body.len();
        self.output.headers=self.headers.as_mut_ptr();self.output.header_cap=self.headers.len();
        drop(self.job.take());
        drop(self.stream.take());
        self.output.body_len=0;self.output.header_len=0;self.output.status=0;
        self.generation=0;self.ticket=0;self.armed=None;
    }
    fn start(&mut self,id:usize,direct:bool,optimized:bool,production:bool)->(i32,u64){
        let job=self.job.as_ref().expect("bound scheduler frame");
        if production||!direct{
            let server:Vec<_>=job.vars.iter().map(|(k,v)|Header{name:Span::of(k.as_bytes()),value:Span::of(v.as_bytes())}).collect();
            let headers:Vec<_>=job.snapshot_headers.as_ref().expect("buffered ingress headers").0.iter().map(|(k,v)|Header{name:Span::of(k.as_bytes()),value:Span::of(v.as_bytes())}).collect();
            let mut waited=0;
            let transport=(self.stream.as_mut().unwrap() as *mut streaming::cooperative::Stream).cast();
            let result=unsafe{tensei_scheduler_begin(id as u32,Span::of(job.method.as_bytes()),Span::of(job.uri.as_bytes()),Span::of(&job.body),headers.as_ptr(),headers.len(),server.as_ptr(),server.len(),&mut self.output,transport,(&mut self.body as *mut Vec<u8>).cast(),(&mut self.headers as *mut Vec<u8>).cast(),i32::from(job.allow_streaming||!production),i32::from(direct),direct_cancel,transport,&mut waited)};
            return (result,waited)

        }
        let mut fields=Vec::new();let mut hs=Vec::new();
        if optimized{
            self.names.reserve(job.vars.iter().map(|(k,_)|k.len().max(14)).sum());
            for (k,v) in &job.vars{
                if v.is_empty(){continue}
                let offset=self.names.len();
                match k.as_ref(){
                    "CONTENT_TYPE"=>self.names.extend_from_slice(b"content-type"),
                    "CONTENT_LENGTH"=>self.names.extend_from_slice(b"content-length"),
                    k if k.starts_with("HTTP_")=>self.names.extend(k.as_bytes()[5..].iter().map(|&b|if b==b'_'{b'-'}else{b.to_ascii_lowercase()})),
                    _=>continue
                }
                self.spans.push(Header{name:Span::of(&self.names[offset..]),value:Span::of(v.as_bytes())});
            }
        }else{fields.extend(job.vars.iter().filter_map(|(k,v)|{
            let name=match k.as_ref(){
                "CONTENT_TYPE"=>"content-type".to_owned(),
                "CONTENT_LENGTH"=>"content-length".to_owned(),
                k if k.starts_with("HTTP_")=>k[5..].to_ascii_lowercase().replace('_',"-"),
                _=>return None,
            };
            (!v.is_empty()).then_some((name,v))
        }));
        hs.extend(fields.iter().map(|(k,v)|Header{name:Span::of(k.as_bytes()),value:Span::of(v.as_bytes())}));}
        let hs=if optimized{&self.spans}else{&hs};
        let m=Span::of(job.method.as_bytes());let u=Span::of(job.uri.as_bytes());let b=Span::of(&job.body);
        assert_eq!(id,0);
        let wait=unsafe{tensei_scheduler_direct(m,u,b,hs.as_ptr(),hs.len(),&mut self.output,
            direct_cancel,(self.stream.as_ref().unwrap() as *const streaming::cooperative::Stream).cast())};
        let result=(0,wait);
        self.spans.clear();self.names.fill(0);self.names.clear();result
    }
    fn closed(&self)->bool{self.stream.as_ref().unwrap().closed()}
    fn arm(&mut self,id:usize,seq:&mut u64,trace:bool,broker:&mut Waits){
        *seq=seq.checked_add(1).expect("scheduler ticket exhausted");self.generation=*seq;
        let(mut fd,mut ms,mut interest)=(-1,0,0);
        assert_eq!(unsafe{pr_isekai_wait_take(&mut fd,&mut ms,&mut interest)},1,"untrusted Fiber suspension");
        self.ticket=broker.submit(id,self.generation,fd,ms,interest);
        assert_ne!(self.ticket,0,"readiness registration");
        if trace{println!("TENSEKAI_PROBE_SCHEDULER_WAIT slot={id} ticket={}",self.ticket);}
    }
    fn publish(&mut self,id:usize,owner:usize,optimized:bool,production:bool)->bool{
        if self.stream.as_ref().unwrap().committed(){
            let stream=self.stream.as_mut().unwrap();let live=!stream.closed();stream.finish(!live);return live
        }
        if self.closed(){return false}
        assert!(self.output.body_len<=self.body.len()&&self.output.header_len<=self.headers.len());
        let status=StatusCode::from_u16(self.output.status.try_into().unwrap()).unwrap();
        let mut lines=Vec::new();let mut pos=0;
        let mut head_length=None;
        if !optimized{lines.reserve(self.output.header_len);}
        let job=self.job.as_mut().expect("bound scheduler frame");
        let body=admitted_body(self.body[..self.output.body_len].to_vec(),job._admission.clone());
        let mut r=Response::new(body);*r.status_mut()=status;
        while pos<self.output.header_len{
            assert!(self.output.header_len-pos>=4);
            let k=u16::from_be_bytes([self.headers[pos],self.headers[pos+1]])as usize;
            let v=u16::from_be_bytes([self.headers[pos+2],self.headers[pos+3]])as usize;
            pos+=4;assert!(k+v<=self.output.header_len-pos);
            let name=HeaderName::from_bytes(&self.headers[pos..pos+k]).unwrap();pos+=k;
            let value=HeaderValue::from_bytes(&self.headers[pos..pos+v]).unwrap();pos+=v;
            if job.method=="HEAD"&&name==header::CONTENT_LENGTH{
                if let Ok(length)=value.to_str().unwrap_or("").parse::<u64>(){head_length=Some(length);}
            }
            if optimized{
                if name!=header::CONNECTION&&hop_by_hop(name.as_str()){continue}
                let mut bytes=value.as_bytes();
                while bytes.first().is_some_and(|b|*b==b' '||*b==b'\t'){bytes=&bytes[1..]}
                if let Ok(v)=HeaderValue::from_bytes(bytes){r.headers_mut().append(name,v);}
            }else{
                lines.extend_from_slice(name.as_str().as_bytes());lines.extend_from_slice(b": ");
                lines.extend_from_slice(value.as_bytes());lines.push(b'\n');
            }
        }
        let mut r=if optimized{finish_response_headers(r)}else{response_headers(status,&lines,r.into_body())};
        if let Some(length)=head_length{r.headers_mut().insert(header::CONTENT_LENGTH,HeaderValue::from_str(&length.to_string()).unwrap());}
        if !production{
            r.headers_mut().insert("x-tensei-owner",HeaderValue::from_str(&owner.to_string()).unwrap());
            r.headers_mut().insert("x-tensei-world",HeaderValue::from_str(&id.to_string()).unwrap());
        }
        self.stream.as_mut().unwrap().reply.take().unwrap().send(r).is_ok()
    }
}
fn pressure_budget(width:usize,budget:usize,pending:u64)->usize{
    if pending>width as u64/2{budget.saturating_sub(2).max(width.min(4))}
    else if pending==0{(budget+1).min(width)}
    else{budget}
}
#[cfg(test)]
mod pressure_tests{
    use super::pressure_budget;
    #[test]fn bounded_recovery(){
        let mut b=32;
        for _ in 0..32{b=pressure_budget(32,b,100);}
        assert_eq!(b,4);
        assert_eq!(pressure_budget(32,b,1),4);
        for _ in 0..32{b=pressure_budget(32,b,0);}
        assert_eq!(b,32);
    }
}
pub(super) fn run(rx:crossbeam_channel::Receiver<Job>,ready:std::sync::mpsc::SyncSender<()>,p:Arc<Persistent>,owner:usize,width:usize,wake:Option<Arc<crate::probe_wake::WakeHub>>,production:bool){
    struct FailClosed;
    impl Drop for FailClosed{fn drop(&mut self){if std::thread::panicking(){std::process::abort()}}}
    let _guard=FailClosed;
    let generation=p.generation().expect("probe scheduler generation");
    assert_eq!(unsafe{tensei_scheduler_owner_init(owner as u32,width as u32)},1);
    assert_eq!(p.generation().ok(),Some(generation));
    let mode=if production{"reactor".to_owned()}else{std::env::var("TENSEKAI_PROBE_WAIT_BACKEND").unwrap_or_else(|_|"tokio".to_owned())};
    let mut broker=match mode.as_str(){
        "tokio"=>{assert_eq!(broker::isekai_ready_init(),1);Waits::Tokio},
        "local"=>Waits::Local(local_wait::LocalWait::new(width)),
        "reactor"=>Waits::Local(local_wait::LocalWait::reactor(width,wake.as_ref().unwrap().fd(owner))),
        _=>panic!("invalid readiness backend")
    };
    let profile=std::env::var("SAKER_ISEKAI_PHASE_PROFILE").as_deref()==Ok("1");
    let optimized=mode=="reactor";
    let streaming_enabled=production||std::env::var_os("TENSEKAI_CI_BUFFERED_STREAM").is_some();
    // An arbitrary route can issue SQL on its first request, even if earlier
    // calls did not. Native pool deployments enter a preborn Fiber before
    // PHP; a deployment without native DB profiles retains the direct path.
    let native_db=production&&(std::env::var_os("PHRUNNER_MYSQL_POOL_COUNT").is_some()
        ||std::env::var_os("PHRUNNER_PG_POOL_COUNT").is_some());
    let adaptive_grace=optimized&&std::env::var("TENSEKAI_CI_READY_GRACE_ADAPTIVE").as_deref()==Ok("1");
    let pressure=optimized&&std::env::var("GITHUB_ACTIONS").as_deref()==Ok("true")&&std::env::var("TENSEKAI_CI_REACTOR_PRESSURE").as_deref()==Ok("1");
    let(mut budget,mut min_budget,mut tick,mut throttled)=(width,width,0usize,0u64);
    let adaptive=production||matches!(mode.as_str(),"local"|"reactor")&&std::env::var("TENSEKAI_CI_ADAPTIVE_READY").as_deref()==Ok("1");
    let mut demand=if production{Some(Demand::new(250_000))}else{std::env::var("TENSEKAI_CI_DEMAND_IO_US").ok().map(|v|{
        assert!(matches!(mode.as_str(),"local"|"reactor"));let us:u64=v.parse().expect("valid demand threshold");
        assert!((1..=10000).contains(&us));Demand::new(us*1000)
    })};
    let(mut direct_jobs,mut direct_wait_jobs,mut direct_wait_ns,mut fiber_jobs,mut fiber_suspended,mut direct_cancelled)=(0u64,0u64,0u64,0u64,0u64,0u64);
    let mut phases=Phases::default();
    let trace=std::env::var("TENSEKAI_PROBE_SCHEDULER_TRACE").as_deref()==Ok("1");
    let mut slots:Vec<Option<Box<Frame>>>=(0..width).map(|_|None).collect();
    let reuse=production||std::env::var("GITHUB_ACTIONS").as_deref()==Ok("true")
        &&std::env::var("TENSEKAI_CI_REUSE_FRAMES").as_deref()==Ok("1");
    let mut idle:Vec<Option<Box<Frame>>>=(0..width).map(|_|reuse.then(Frame::allocate)).collect();
    let mut reused=0u64;
    let mut seq=vec![0u64;width];let mut closed=false;
    // Readiness and vacant-world bookkeeping is constant time at 32 worlds.
    let capacity_mask=(1u64<<width)-1;
    let mut live_mask=0u64;
    let(mut admitted,mut completed,mut abandoned,mut waits,mut cancelled,mut peak)=(0u64,0u64,0u64,0u64,0u64,0usize);
    if production{println!("TENSEKAI_PRODUCTION_BUFFERED_READY owner={owner} worlds={width}");
        println!("ISEKAI_PRODUCTION_REACTOR owner={owner} capacity={width}");}
    ready.send(()).unwrap();
    loop{
        tick=tick.wrapping_add(1);
        if pressure&&tick%32==0{
            let pending=crate::libpq_pool::waiting_pressure()+phrunner::mysql_wire::pending_acquisitions();
            budget=pressure_budget(width,budget,pending);
            min_budget=min_budget.min(budget);
        }
        let mut inspect=live_mask;
        while inspect!=0{
            let id=inspect.trailing_zeros() as usize;
            inspect&=inspect-1;
            if slots[id].as_ref().is_some_and(|f|f.closed()){
                live_mask&=!(1u64<<id);
                let mut f=slots[id].take().unwrap();
                assert!(broker.cancel(id,f.generation,f.ticket));
                if adaptive_grace{unsafe{pr_isekai_grace_owner_idle(0)};}
                assert_eq!(unsafe{tensei_scheduler_resume(id as u32,-1)},0);
                // A disconnect never publishes, even if PHP caught the driver error.
                f.stream.as_mut().unwrap().finish(true);
                if reuse{f.recycle();assert!(idle[id].replace(f).is_none());}else{drop(f);}
                abandoned+=1;cancelled+=1;
                println!("TENSEKAI_PROBE_SCHEDULER_CANCELLED slot={id} owner={owner}");
            }
        }
        // Bound synchronous dispatch while another world waits; prefer slot
        // zero when idle to preserve a hot baseline.
        let mut completion=if adaptive{broker.ready_now()}else{None};
        // At most one new request before another readiness check when
        // a world is suspended. Do not starve ready SQL behind PHP work.
        for _ in 0..width{
            if completion.is_some(){break}
            if closed{break}
            let vacant=capacity_mask&!live_mask;
            if vacant==0{break}
            if live_mask.count_ones() as usize>=budget{throttled+=1;break}
            let id=vacant.trailing_zeros() as usize;
            let job=if live_mask!=0{
                match rx.try_recv(){Ok(j)=>Some(j),Err(crossbeam_channel::TryRecvError::Empty)=>None,
                    Err(crossbeam_channel::TryRecvError::Disconnected)=>{closed=true;None}}
            }else{match rx.recv(){Ok(j)=>Some(j),Err(_)=>{closed=true;None}}};
            let Some(mut job)=job else{break};
            if job.reply.as_ref().is_none_or(|tx|tx.is_closed()){continue}
            assert!(job.cache.is_none());
            if p.generation().ok()!=Some(generation){
                let _=job.reply.take().unwrap().send(plain(StatusCode::SERVICE_UNAVAILABLE,"Probe generation invalidated"));continue
            }
            if !streaming_enabled&&job.content_type.split(';').next().unwrap_or("").trim().to_ascii_lowercase().starts_with("multipart/"){
                let _=job.reply.take().unwrap().send(plain(StatusCode::UNSUPPORTED_MEDIA_TYPE,"Multipart requires native upload lifecycle"));continue
            }
            if (!streaming_enabled&&job.body.len()>65536)||!matches!(job.method.as_str(),"GET"|"HEAD"|"POST"|"DELETE"|"PUT"|"PATCH"|"OPTIONS"){
                let _=job.reply.take().unwrap().send(plain(StatusCode::BAD_REQUEST,"Unsupported fixture request"));continue
            }
            let mut f=match idle[id].take(){
                Some(f)=>{reused+=1;f},None=>{assert!(!reuse);Frame::allocate()}
            };
            let key=demand.as_ref().map(|d|d.key(&job));
            // Only an entirely idle owner may execute on its root stack.
            // Never block sibling suspended worlds or retry a request.
            let idle_owner=id==0&&live_mask==0;
            let direct=(!streaming_enabled||(production&&!native_db&&!job.allow_streaming))&&demand.as_mut().zip(key).is_some_and(|(d,k)|idle_owner&&!d.slow(k));
            f.bind(job);admitted+=1;
            let t=profile.then(Instant::now);
            if adaptive_grace{unsafe{pr_isekai_grace_owner_idle(i32::from(live_mask==0))};}
            let(start,wait_ns)=f.start(id,direct,optimized,production);
            if let Some((d,k))=demand.as_mut().zip(key){
                if direct{
                    direct_jobs+=1;
                    if wait_ns>0{direct_wait_jobs+=1;direct_wait_ns=direct_wait_ns.saturating_add(wait_ns);}
                    if f.closed(){direct_cancelled+=1;}
                    d.observe(k,wait_ns>=d.threshold);
                    if trace{println!("TENSEKAI_PROBE_DIRECT owner={owner} wait_ns={wait_ns}");}
                }else{
                    fiber_jobs+=1;
                    if start==1{fiber_suspended+=1;}
                    // Do not refresh a slow hint indefinitely: the next
                    // idle owner periodically re-evaluates direct latency.
                    if start==0{d.observe(k,false);}
                    else if !idle_owner&&d.entries[k as usize%HINTS].key!=k{d.observe(k,true);}
                }
            }
            if let Some(t)=t{sample(&mut phases.start,t.elapsed().as_nanos());}
            match start{
                0=>{
                    if f.publish(id,owner,optimized,production){completed+=1}else{abandoned+=1}
                    if reuse{f.recycle();assert!(idle[id].replace(f).is_none());}
                },
                1=>{let t=profile.then(Instant::now);f.arm(id,&mut seq[id],trace,&mut broker);
                    if let Some(t)=t{sample(&mut phases.arm,t.elapsed().as_nanos());f.armed=Some(t);}waits+=1;slots[id]=Some(f);live_mask|=1u64<<id;
                    peak=peak.max(live_mask.count_ones() as usize);},
                _=>panic!("bad scheduler start")
            }
            if adaptive{completion=broker.ready_now();}
        }
        if live_mask==0{if closed{break}continue}
        let t=profile.then(Instant::now);
        let completion=completion.or_else(||{
            let vacant=(live_mask.count_ones() as usize)<budget;
            if let Some(w)=wake.as_ref(){
                if vacant&&!closed{
                    w.arm(owner);
                    let c=if !rx.is_empty(){broker.ready_now()}else{broker.take(false)};
                    w.disarm(owner);c
                }else{broker.take(false)}
            }else{broker.take(vacant)}
        });
        if let Some(t)=t{sample(&mut phases.take,t.elapsed().as_nanos());}
        if let Some((id,generation,ticket,status))=completion{
            assert!(live_mask&(1u64<<id)!=0);
            live_mask&=!(1u64<<id);
            let mut f=slots[id].take().expect("completion without suspended world");
            assert_eq!((generation,ticket),(f.generation,f.ticket));
            if let Some(t)=f.armed.take(){sample(&mut phases.residence,t.elapsed().as_nanos());}
            let gone=f.closed();let ok=status==1&&!gone;
            if profile{if let Some(age)=broker.ready_age_ns(){sample(&mut phases.ready_age,age.into());}}
            let t=profile.then(Instant::now);
            if adaptive_grace{unsafe{pr_isekai_grace_owner_idle(i32::from(live_mask==0&&ok))};}
            let resumed=unsafe{tensei_scheduler_resume(id as u32,if gone {-1} else {i32::from(ok)})};
            if let Some(t)=t{sample(&mut phases.resume,t.elapsed().as_nanos());}
            match resumed{
                0=>{
                    if gone{f.stream.as_mut().unwrap().finish(true);abandoned+=1;cancelled+=1;}else if f.publish(id,owner,optimized,production){completed+=1}else{abandoned+=1}
                    if reuse{f.recycle();assert!(idle[id].replace(f).is_none());}
                },
                1=>{assert!(ok);let t=profile.then(Instant::now);f.arm(id,&mut seq[id],trace,&mut broker);
                    if let Some(t)=t{sample(&mut phases.arm,t.elapsed().as_nanos());f.armed=Some(t);}waits+=1;slots[id]=Some(f);live_mask|=1u64<<id;},
                _=>panic!("bad scheduler resume")
            }
        }
    }
    assert_eq!(live_mask,0);assert!(slots.iter().all(Option::is_none));
    broker.shutdown();
    let(mut attempts,mut hits,mut elapsed)=(0u64,0u64,0u64);
    unsafe{pr_isekai_grace_stats(&mut attempts,&mut hits,&mut elapsed)};
    if attempts>0||adaptive_grace{println!("TENSEKAI_PROBE_GRACE owner={owner} attempts={attempts} ready={hits} wait_ns={elapsed}");}
    if pressure{println!("TENSEKAI_PROBE_REACTOR_PRESSURE owner={owner} min_budget={min_budget} throttled={throttled}");}
    if reuse{
        assert_eq!(admitted,reused);
        assert!(idle.iter().all(|x|x.as_ref().is_some_and(|f|f.job.is_none())));
        println!("TENSEKAI_PROBE_FRAME_REUSE owner={owner} slots={width} requests={reused}");
    }
    if profile{println!("TENSEKAI_PROBE_WAIT_PHASE owner={owner} backend={mode} samples={} ns_p50_p95_p99 arm={} take={} start={} resume={} wait_residence={} ready_age={}",
        phases.arm.len(),summarize(&mut phases.arm),summarize(&mut phases.take),summarize(&mut phases.start),summarize(&mut phases.resume),summarize(&mut phases.residence),summarize(&mut phases.ready_age));}
    if demand.is_some(){
        assert_eq!(admitted,direct_jobs+fiber_jobs);
        println!("TENSEKAI_PROBE_DEMAND owner={owner} direct={direct_jobs} direct_wait={direct_wait_jobs} wait_ns={direct_wait_ns} fiber={fiber_jobs} fiber_suspended={fiber_suspended} direct_cancelled={direct_cancelled}");
    }
    assert_eq!(admitted,completed+abandoned);
    unsafe{tensei_scheduler_owner_end()};
    println!("TENSEKAI_PROBE_SCHEDULER_DRAINED owner={owner} width={width} admitted={admitted} completed={completed} abandoned={abandoned} waits={waits} cancelled={cancelled} peak={peak} backend={mode}");
}
