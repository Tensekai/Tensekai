//! Actual main-router Job -> independent Zend slot gate, not a default runtime.
//! One owner OS thread; copied SAPI response; timer and trusted native FD suspension.
use super::*;
use isekai_fixed32_readiness as broker;
use std::os::fd::{AsRawFd,FromRawFd,OwnedFd};
const CAP:usize=32;
extern "C"{
    fn pr_isekai_wait_take(fd:*mut i32,ms:*mut u64,interest:*mut i32)->i32;
    fn pr_fixed32_compatible(warm:i32,accelerator:i32)->i32;
    fn pr_fixed32_warm_prewarm(id:i32,path:*const c_char,generation:u64)->i32;
    fn pr_fixed32_warm_begin(id:i32,req:*const NativeRequest,res:*mut NativeResponse,path:*const c_char,generation:u64)->i32;
    fn pr_fixed32_warm_resume(id:i32,cancel:i32)->i32;
    fn pr_fixed32_warm_end(id:i32)->i32;
    fn pr_fixed32_warm_dirty(id:i32)->i32;
    fn pr_fixed32_warm_clean(id:i32)->i32;
    fn pr_fixed32_warm_shutdown();
    fn pr_fixed32_root_init()->i32;
    fn pr_fixed32_begin(id:i32,req:*const NativeRequest,res:*mut NativeResponse)->i32;
    fn pr_fixed32_resume(id:i32,cancel:i32)->i32;
    fn pr_fixed32_end(id:i32)->i32;
    fn pr_fixed32_root_shutdown();
}
pub fn compatible(warm:bool,accelerator:bool)->bool{unsafe{pr_fixed32_compatible(i32::from(warm),i32::from(accelerator))!=0}}
struct Frame {
    // HTTP admission belongs to the live request/response, not to a dirty
    // Zend context. The dirty FIFO is independently bounded by slot count.
    job:Option<Job>,
    request_body:Bytes,
    script:Arc<Script>,
    telemetry:Option<(Arc<telemetry::Log>,Arc<str>)>,
    // Buffers and all pointed-to fields remain allocated until native end.
    scratch:MarshalScratch,
    request:NativeRequest,
    response:NativeResponse,
    timer:Option<OwnedFd>,
    native_wait:bool,
    ticket:u64,
    generation:u64,
    armed_at:Option<Instant>,
}
impl Frame{
    fn new(job:Job)->Box<Self>{
        let mut f=Box::new(Self{request_body:job.body.clone(),script:job.script.clone(),
            telemetry:job.telemetry.clone(),job:Some(job),scratch:MarshalScratch::default(),
            request:NativeRequest{method:std::ptr::null(),uri:std::ptr::null(),query:std::ptr::null(),script:std::ptr::null(),
            content_type:std::ptr::null(),cookie:std::ptr::null(),authorization:std::ptr::null(),body:std::ptr::null(),body_len:0,
            vars:std::ptr::null(),vars_len:0,profile:0,proto_num:0,stream:std::ptr::null_mut(),diagnostic_mode:0},
            response:NativeResponse::default(),timer:None,native_wait:false,ticket:0,generation:0,armed_at:None});
        let j=f.job.as_ref().unwrap();let scratch=&mut f.scratch;
        let fields=[&j.method,&j.uri,&j.query,&j.content_type,&j.cookie,&j.authorization];
        let size=fields.iter().map(|s|s.len()+1).sum::<usize>()+j.vars.iter().map(|(k,v)|k.len()+v.len()+2).sum::<usize>();
        scratch.bytes.reserve(size);scratch.vars.reserve(j.vars.len());
        let [method,uri,query,content_type,cookie,authorization]=fields.map(|s|push_c(&mut scratch.bytes,s));
        for(k,v) in &j.vars{scratch.vars.push(Var{name:push_c(&mut scratch.bytes,k),value:push_c(&mut scratch.bytes,v)});}
        f.request=NativeRequest{method,uri,query,script:f.script.native.as_ptr(),content_type,cookie,authorization,
            body:f.request_body.as_ptr(),body_len:f.request_body.len(),vars:scratch.vars.as_ptr(),vars_len:scratch.vars.len(),
            profile:0,proto_num:j.proto_num,stream:std::ptr::null_mut(),diagnostic_mode:j.telemetry.as_ref().map_or(0,|(log,_)|log.diagnostic_mode())};
        f
    }
    fn closed(&self)->bool{self.job.as_ref().and_then(|j|j.reply.as_ref()).is_none_or(|r|r.is_closed())}
    fn arm(&mut self,id:usize,generations:&mut [u64;CAP],wait:i32){
        assert!((1..=2000).contains(&wait)&&self.timer.is_none()&&!self.native_wait);
        generations[id]=generations[id].checked_add(1).expect("operation generation exhausted");
        self.generation=generations[id];
        let (mut fd,mut ms,mut interest)=(-1,0,0);
        if unsafe{pr_isekai_wait_take(&mut fd,&mut ms,&mut interest)}==1{
            self.ticket=broker::isekai_ready_submit_interest(id as u32,self.generation,fd,ms,interest);
            assert_ne!(self.ticket,0,"native readiness registration failed");
            self.native_wait=true;
            return
        }
        let fd=unsafe{libc::timerfd_create(libc::CLOCK_MONOTONIC,libc::TFD_CLOEXEC|libc::TFD_NONBLOCK)};
        assert!(fd>=0);
        let fd=unsafe{OwnedFd::from_raw_fd(fd)};
        let ts=libc::itimerspec{it_interval:libc::timespec{tv_sec:0,tv_nsec:0},
            it_value:libc::timespec{tv_sec:(wait/1000) as _,tv_nsec:((wait%1000)*1_000_000) as _}};
        assert_eq!(unsafe{libc::timerfd_settime(fd.as_raw_fd(),0,&ts,std::ptr::null_mut())},0);
        self.ticket=broker::isekai_ready_submit(id as u32,self.generation,fd.as_raw_fd(),5000);
        assert_ne!(self.ticket,0);self.timer=Some(fd);
    }
    fn complete(mut self:Box<Self>,id:usize,abandoned:bool,warm:bool){
        assert!(self.timer.is_none()&&!self.native_wait);
        let rc=unsafe{if warm{pr_fixed32_warm_end(id as i32)}else{pr_fixed32_end(id as i32)}};
        self.publish(rc,abandoned);
        self.dispose();
    }
    fn dispose(&mut self){
        unsafe{pr_free(&mut self.response)};
        self.scratch.bytes.fill(0);self.scratch.vars.clear();
    }
    fn publish(&mut self,rc:i32,abandoned:bool){
        let mut job=self.job.take().expect("response published twice");
        let out=&mut self.response;
        let status=StatusCode::from_u16(out.status as u16).unwrap_or(StatusCode::INTERNAL_SERVER_ERROR);
        let body=copy_bytes(out.body,out.body_len);let headers=copy_bytes(out.headers,out.headers_len);
        if let Some((log,request_id))=&job.telemetry{
            if out.diagnostic_count!=0{log.php_diagnostics(request_id,out.diagnostic_count);}
            if out.execution_failed!=0||rc!=0{log.runtime("php_execution_failed",Some(request_id));}
        }
        if abandoned{return}
        let body_len=body.len();
        let mut r=if rc!=0{plain(StatusCode::INTERNAL_SERVER_ERROR,"PHP response exceeded limit")}
            else{response_headers(status,&headers,admitted_body(body,job._admission.clone()))};
        if rc==0&&job.method=="HEAD"&&!status.is_informational()&&status!=StatusCode::NO_CONTENT&&status!=StatusCode::NOT_MODIFIED{
            r.headers_mut().insert(header::CONTENT_LENGTH,HeaderValue::from_str(&body_len.to_string()).unwrap());
        }
        if let Some(tx)=job.reply.take(){let _=tx.send(r);}
        // Drop Job here. The HTTP body retains the permit until the final
        // Bytes owner drops; only the native buffers remain in the dirty FIFO.
    }
}
// Owner-local FIFO cleaner. No migration of Zend heap or TSRM.
fn run_deferred_sync(rx:crossbeam_channel::Receiver<Job>,p:&Persistent,owner:usize,accelerator:bool,capacity:usize){
    use std::collections::VecDeque;
    let mut dirty:VecDeque<(usize,Box<Frame>)>=VecDeque::with_capacity(capacity);
    let mut occupied=[false;CAP];
    let(mut next,mut peak)=(0usize,0usize);
    let(mut admitted,mut completed,mut abandoned,mut deferred,mut cleaned,mut pressure)=(0u64,0u64,0u64,0u64,0u64,0u64);
    let clean=|id:usize,mut f:Box<Frame>|{
        let rc=unsafe{pr_fixed32_warm_clean(id as i32)};
        assert_eq!(unsafe{pr_fixed32_warm_end(id as i32)},rc);
        if rc!=0 {
            if let Some((log,request_id))=&f.telemetry{log.runtime("php_execution_failed",Some(request_id));}
        }
        assert!(f.job.is_none(),"dirty slot retained HTTP admission");
        f.dispose();
    };
    loop{
        let job=match rx.try_recv(){
            Ok(j)=>Some(j),
            Err(crossbeam_channel::TryRecvError::Empty)=>{
                if let Some((id,f))=dirty.pop_front(){
                    clean(id,f);occupied[id]=false;cleaned+=1;continue
                }
                rx.recv().ok()
            },
            Err(crossbeam_channel::TryRecvError::Disconnected)=>None,
        };
        let Some(job)=job else{break};
        if job.reply.as_ref().is_none_or(|r|r.is_closed()){continue}
        let generation=match p.generation(){
            Ok(g) if !accelerator||g==1=>g,
            Ok(_)=>{
                if let Some(tx)=job.reply{let _=tx.send(plain(StatusCode::SERVICE_UNAVAILABLE,"Immutable accelerator generation changed; restart required"));}
                continue
            },
            Err(_)=>{
                if let Some(tx)=job.reply{let _=tx.send(plain(StatusCode::SERVICE_UNAVAILABLE,"Persistent generation unavailable"));}
                continue
            }
        };
        let id=match (0..capacity).map(|i|(next+i)%capacity).find(|&i|!occupied[i]){
            Some(id)=>id,
            None=>{
                let(id,f)=dirty.pop_front().expect("all slots occupied without dirty owner");
                clean(id,f);occupied[id]=false;cleaned+=1;pressure+=1;id
            }
        };
        next=(id+1)%capacity;
        let mut f=Frame::new(job);admitted+=1;
        let wait=unsafe{pr_fixed32_warm_begin(id as i32,&f.request,&mut f.response,p.bootstrap.as_ptr(),generation)};
        assert_eq!(wait,0,"deferred cleaner requires synchronous dispatch");
        let cancelled=f.closed();
        if unsafe{pr_fixed32_warm_dirty(id as i32)}!=0 {
            occupied[id]=true;deferred+=1;
            f.publish(0,cancelled);
            dirty.push_back((id,f));
            peak=peak.max(dirty.len());
        }else{f.complete(id,cancelled,true);}
        if cancelled{abandoned+=1}else{completed+=1}
    }
    while let Some((id,f))=dirty.pop_front(){clean(id,f);occupied[id]=false;cleaned+=1;}
    assert!(occupied.iter().all(|x|!*x));
    assert_eq!(admitted,completed+abandoned);assert_eq!(deferred,cleaned);
    println!("ISEKAI_DEFERRED_CLEANUP_DRAINED owner={owner} deferred={deferred} cleaned={cleaned} pressure={pressure} peak_dirty={peak}");
    println!("ISEKAI_WARM_FIXED32_DRAINED admitted={admitted} completed={completed} abandoned={abandoned} peak={peak} owner={owner}");
}
pub fn run(rx:crossbeam_channel::Receiver<Job>,ready:std::sync::mpsc::SyncSender<()>,persistent:Option<Arc<Persistent>>,owner:usize,accelerator:bool,settings:Option<config::IsekaiConfig>){
    let warm=persistent.is_some();
    let capacity=settings.map_or(CAP,|v|v.count);
    let prewarm=settings.map_or(0,|v|v.prewarm_count());
    let adaptive=warm&&settings.map_or_else(||std::env::var("SAKER_ISEKAI_ADAPTIVE").as_deref()==Ok("1"),|v|v.adaptive);
    assert!((1..=CAP).contains(&capacity)&&prewarm<=capacity&&(!settings.is_some()||warm));
    assert!(persistent.as_ref().is_none_or(|p|!p.auto));
    // Any unexpected native or Rust failure must not leave live detached
    // request state in a running process. The caller also checks worker join.
    struct FailClosed;
    impl Drop for FailClosed{fn drop(&mut self){if std::thread::panicking(){std::process::abort()}}}
    let _guard=FailClosed;
    assert_eq!(unsafe{pr_fixed32_root_init()},1);
    assert_eq!(broker::isekai_ready_init(),1);
    if prewarm>0{
        let p=persistent.as_ref().expect("Isekai prewarm requires native Warm");
        let generation=p.generation().expect("Isekai generation unavailable before startup");
        assert!(!accelerator||generation==1,"immutable Isekai generation changed during startup");
        for id in 0..prewarm{
            assert_eq!(unsafe{pr_fixed32_warm_prewarm(id as i32,p.bootstrap.as_ptr(),generation)},1,"Isekai prewarm failed");
        }
        assert_eq!(p.generation().ok(),Some(generation),"deployment changed during Isekai prewarm");
        println!("ISEKAI_PREWARM_READY owner={owner} isekai={prewarm} capacity={capacity}");
    }
    if warm{println!("ISEKAI_WARM_FIXED32_READY capacity={capacity} dispatch=concurrent owner={owner}");}
    else{println!("SAKER_FIXED32_MAIN_READY capacity=32 owner={owner}");}
    let deferred=std::env::var("ISEKAI_DEFERRED_CLEANUP").as_deref()==Ok("1");
    if deferred{
        assert!(warm&&std::env::var("SAKER_ISEKAI_SYNC_ONLY").as_deref()==Ok("1")&&prewarm==capacity,"deferred cleanup requires fully prewarmed synchronous Warm");
    }
    ready.send(()).unwrap();
    if deferred{
        run_deferred_sync(rx,persistent.as_ref().unwrap(),owner,accelerator,capacity);
        assert_eq!(broker::isekai_ready_pending(),0);assert_eq!(broker::isekai_ready_shutdown(),1);
        unsafe{pr_fixed32_warm_shutdown()};
        return
    }
    let mut slots:[Option<Box<Frame>>;CAP]=std::array::from_fn(|_|None);
    let mut generations=[0u64;CAP];let mut closed=false;let mut next=0usize;
    if adaptive{println!("ISEKAI_ADAPTIVE_READY owner={owner} max_isekai={capacity}");}
    let(mut admitted,mut completed,mut abandoned,mut peak)=(0u64,0u64,0u64,0usize);
    let mut native_waits=0u64;
    let diagnostic=std::env::var("SAKER_ISEKAI_PHASE_PROFILE").as_deref()==Ok("1");
    // Experiment only. Preserve admission/ticket/cancellation/cleanup contracts.
    let ready_batch=std::env::var("SAKER_ISEKAI_READY_BATCH").as_deref()==Ok("1");
    if ready_batch { println!("ISEKAI_READY_BATCH owner={owner} admissions=4 completions=8"); }
    let(mut queue_ns,mut queue_count,mut fd_wait_ns,mut ready_resume_ns,mut fd_count)=(0u128,0u64,0u128,0u128,0u64);
    loop{
        for id in 0..capacity{
            if slots[id].as_ref().is_some_and(|f|f.closed()){
                let mut f=slots[id].take().unwrap();
                assert_eq!(broker::isekai_ready_cancel(id as u32,f.generation,f.ticket),1);
                f.timer.take();f.native_wait=false;
                assert_eq!(unsafe{if warm{pr_fixed32_warm_resume(id as i32,1)}else{pr_fixed32_resume(id as i32,1)}},0);
                f.complete(id,true,warm);abandoned+=1;
            }
        }
        let mut quantum=0usize;
        while !closed{
            // Prefer lowest already-hot world. New worlds are opened only
            // while previous worlds have suspended; still bound admission
            // so a continuous stream of synchronous jobs cannot starve I/O.
            if quantum>=(if ready_batch{4.min(capacity)}else{capacity}) && slots.iter().any(Option::is_some){break}
            let start=if adaptive{0}else{next};
            let Some(id)=(0..capacity).map(|i|(i+start)%capacity).find(|&i|slots[i].is_none()) else{break};
            let active=slots.iter().any(Option::is_some);
            let job=if active{match rx.try_recv(){Ok(j)=>Some(j),Err(crossbeam_channel::TryRecvError::Empty)=>None,Err(crossbeam_channel::TryRecvError::Disconnected)=>{closed=true;None}}}
            else{match rx.recv(){Ok(j)=>Some(j),Err(_)=>{closed=true;None}}};
            let Some(job)=job else{break};
            if job.reply.as_ref().is_none_or(|r|r.is_closed()){continue}
            let boot_generation=if let Some(p)=persistent.as_ref(){
                match p.generation(){
                    Ok(g) if !accelerator||g==1=>g,
                    Ok(_)=>{
                        if let Some(tx)=job.reply{let _=tx.send(plain(StatusCode::SERVICE_UNAVAILABLE,"Immutable accelerator generation changed; restart required"));}
                        continue
                    },
                    Err(_)=>{
                        if let Some(tx)=job.reply{let _=tx.send(plain(StatusCode::SERVICE_UNAVAILABLE,"Persistent generation unavailable"));}
                        continue
                    }
                }
            }else{0};
            if warm&&!adaptive{next=(id+1)%capacity;}
            quantum+=1;
            if diagnostic {
                if let Some(queued)=job.queued_at{queue_ns+=queued.elapsed().as_nanos();queue_count+=1;}
            }
            let mut f=Frame::new(job);admitted+=1;
            let wait=unsafe{if let Some(p)=persistent.as_ref(){
                pr_fixed32_warm_begin(id as i32,&f.request,&mut f.response,p.bootstrap.as_ptr(),boot_generation)
            }else{pr_fixed32_begin(id as i32,&f.request,&mut f.response)}};
            if wait==0{f.complete(id,false,warm);completed+=1}
            else{f.armed_at=diagnostic.then(Instant::now);f.arm(id,&mut generations,wait);native_waits+=u64::from(f.native_wait);slots[id]=Some(f);peak=peak.max(slots.iter().filter(|x|x.is_some()).count());}
        }
        if slots.iter().all(Option::is_none){if closed{break}continue}
        // Bound both sides: up to eight ready resumptions, then revisit
        // cancellations and new admissions. Never wait on subsequent polls.
        for resume_index in 0..(if ready_batch {8.min(capacity)} else {1}) {
        let(mut id,mut generation,mut ticket,mut status)=(0,0,0,-1);
        match unsafe{broker::isekai_ready_take(if resume_index==0{2}else{0},&mut id,&mut generation,&mut ticket,&mut status)}{
            0=>break,1=>{
                let id=id as usize;assert!(id<capacity);
                let mut f=slots[id].take().expect("completion without live slot");
                assert_eq!((generation,ticket),(f.generation,f.ticket));
                let native=std::mem::take(&mut f.native_wait);
                if native{
                    assert!(warm&&f.timer.is_none()&&matches!(status,-1|0|1));
                }else{
                    let fd=f.timer.take().unwrap();
                    assert_eq!(status,1,"unexpected timer readiness failure");
                    let mut ticks=0u64;
                    assert_eq!(unsafe{libc::read(fd.as_raw_fd(),(&mut ticks as *mut u64).cast(),8)},8);
                    assert_eq!(ticks,1);drop(fd);
                }
                let cancel=f.closed();
                let resume=if cancel{1}else if native&&status!=1{2}else{0};
                if diagnostic && native {
                    if let (Some(armed),Some(age))=(f.armed_at.take(),broker::isekai_ready_age_ns()){
                        fd_wait_ns+=armed.elapsed().as_nanos().saturating_sub(age);
                        ready_resume_ns+=age;fd_count+=1;
                    }
                }
                let wait=unsafe{if warm{pr_fixed32_warm_resume(id as i32,resume)}else{pr_fixed32_resume(id as i32,resume)}};
                if wait==0{f.complete(id,cancel,warm);if cancel{abandoned+=1}else{completed+=1}}
                else{assert!(!cancel);f.armed_at=diagnostic.then(Instant::now);f.arm(id,&mut generations,wait);native_waits+=u64::from(f.native_wait);slots[id]=Some(f);}
            },_=>panic!("invalid broker result")
        }
        }
    }
    assert_eq!(broker::isekai_ready_pending(),0);assert_eq!(broker::isekai_ready_shutdown(),1);
    unsafe{if warm{pr_fixed32_warm_shutdown()}else{pr_fixed32_root_shutdown()}};
    assert_eq!(admitted,completed+abandoned);
    if diagnostic{println!("ISEKAI_SCHEDULER_PHASE owner={owner} queue_count={queue_count} queue_ns={queue_ns} fd_count={fd_count} fd_submit_to_ready_ns={fd_wait_ns} ready_to_resume_ns={ready_resume_ns}");}
    if warm{println!("ISEKAI_NATIVE_FD_WAITS owner={owner} count={native_waits}");}
    if warm{println!("ISEKAI_WARM_FIXED32_DRAINED admitted={admitted} completed={completed} abandoned={abandoned} peak={peak} owner={owner}");}
    else{println!("SAKER_FIXED32_MAIN_DRAINED admitted={admitted} completed={completed} abandoned={abandoned} peak={peak} owner={owner}");}
}


