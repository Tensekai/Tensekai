//! Experimental native physical lease. No session actor or duplex channel.
//! All command/result framing is validated on the owning PHP thread.
//! Tokio is used only for socket readiness/timeouts and asynchronous reset.
//! No raw socket or borrowed PHP data escapes into a task.
use super::*;
use tokio::io::{AsyncBufRead,AsyncBufReadExt};

use super::framing::{Phase,command_phase,next_phase,frame_len};

// Experimental synchronous read-ahead on the sole PHP owner thread.
// The socket remains nonblocking and owned by Backend; no fd escapes,
// no flags are changed, and no read runs concurrently with Tokio reset.
struct PollReader{
    bytes:Box<[u8;16*1024]>,
    pos:usize,
    end:usize,
    partial:Vec<u8>,
}
impl PollReader{
    fn new()->Self{Self{bytes:Box::new([0;16*1024]),pos:0,end:0,partial:Vec::new()}}
    fn empty(&self)->bool{self.pos==self.end}
    // Receive first; only EAGAIN may become a scheduler wait. No poll or
    // extra PHP/Rust call for already-buffered or immediately-ready data.
    fn try_fill(&mut self,fd:std::os::fd::RawFd,deadline:Instant)->Result<bool>{
        if !self.empty(){return Err(invalid())}
        loop{
            if Instant::now()>=deadline{return Err(timed_out())}
            let n=unsafe{libc::recv(fd,self.bytes.as_mut_ptr().cast(),self.bytes.len(),libc::MSG_DONTWAIT)};
            if n>0{self.pos=0;self.end=n as usize;return Ok(true)}
            if n==0{return Err(io::Error::from(io::ErrorKind::UnexpectedEof))}
            let e=io::Error::last_os_error();
            if e.kind()==io::ErrorKind::Interrupted{continue}
            if e.kind()==io::ErrorKind::WouldBlock{return Ok(false)}
            return Err(e)
        }
    }
    // A split packet is retained internally across EAGAIN; no frame or
    // sequence number is published until the whole frame validates.
    fn cooperative_frame(&mut self,fd:std::os::fd::RawFd,deadline:Instant,seq:&mut u8,reply:&mut Packet)->Result<bool>{
        loop{
            if Instant::now()>=deadline{return Err(timed_out())}
            if self.empty()&&!self.try_fill(fd,deadline)?{return Ok(false)}
            let available=&self.bytes[self.pos..self.end];
            if self.partial.is_empty()&&available.len()>=4{
                let total=frame_len(available)?;
                if available[3]!=*seq{return Err(invalid())}
                if available.len()>=total{
                    reply.0.clear();reply.0.extend_from_slice(&available[..total]);
                    self.pos+=total;*seq=seq.wrapping_add(1);
                    return Ok(true)
                }
            }
            if self.partial.len()<4{
                let n=(4-self.partial.len()).min(self.end-self.pos);
                self.partial.extend_from_slice(&self.bytes[self.pos..self.pos+n]);self.pos+=n;
                if self.partial.len()<4{continue}
            }
            let total=frame_len(&self.partial)?;
            if self.partial[3]!=*seq{return Err(invalid())}
            let n=(total-self.partial.len()).min(self.end-self.pos);
            self.partial.extend_from_slice(&self.bytes[self.pos..self.pos+n]);self.pos+=n;
            if self.partial.len()==total{
                std::mem::swap(&mut self.partial,&mut reply.0);
                self.partial.clear();
                if self.partial.capacity()>256*1024{self.partial=Vec::new();}
                *seq=seq.wrapping_add(1);
                return Ok(true)
            }
        }
    }
    fn fill(&mut self,fd:std::os::fd::RawFd,deadline:Instant)->Result<bool>{
        if !self.empty(){return Err(invalid())}
        let mut waited=false;
        loop{
            if Instant::now()>=deadline{return Err(timed_out())}
            // SAFETY: live exclusively leased socket, valid writable buffer,
            // nonblocking receive; neither fd ownership nor buffer escapes.
            let n=unsafe{libc::recv(fd,self.bytes.as_mut_ptr().cast(),self.bytes.len(),libc::MSG_DONTWAIT)};
            if n>0{self.pos=0;self.end=n as usize;return Ok(waited)}
            if n==0{return Err(io::Error::from(io::ErrorKind::UnexpectedEof))}
            let error=io::Error::last_os_error();
            if error.kind()==io::ErrorKind::Interrupted{continue}
            if error.kind()!=io::ErrorKind::WouldBlock{return Err(error)}
            let remaining=deadline.checked_duration_since(Instant::now()).filter(|d|!d.is_zero()).ok_or_else(timed_out)?;
            let ms=remaining.as_millis().saturating_add(1).min(i32::MAX as u128) as i32;
            let mut p=libc::pollfd{fd,events:libc::POLLIN,revents:0};
            waited=true;
            // SAFETY: one initialized pollfd on stack; no descriptor mutation.
            let result=unsafe{libc::poll(&mut p,1,ms)};
            if result<0{let e=io::Error::last_os_error();if e.kind()==io::ErrorKind::Interrupted{continue}return Err(e)}
            if result==0{return Err(timed_out())}
            // EOF/error/HUP is resolved by recv, with the original deadline.
        }
    }
    fn exact(&mut self,fd:std::os::fd::RawFd,deadline:Instant,mut out:&mut[u8])->Result<bool>{
        let mut waited=false;
        while !out.is_empty(){
            if Instant::now()>=deadline{return Err(timed_out())}
            if self.empty(){waited|=self.fill(fd,deadline)?;}
            let n=out.len().min(self.end-self.pos);
            out[..n].copy_from_slice(&self.bytes[self.pos..self.pos+n]);
            self.pos+=n;out=&mut out[n..];
        }
        Ok(waited)
    }
    fn frame(&mut self,fd:std::os::fd::RawFd,deadline:Instant,seq:&mut u8,reply:&mut Packet)->Result<bool>{
        // Common path: an entire frame is already in read-ahead (or one
        // recv delivers it). Validate before copying; no separate header
        // copy, zero-fill, or fragmented-body loop in this case.
        if !self.partial.is_empty(){return Err(invalid())}
        if Instant::now()>=deadline{return Err(timed_out())}
        let mut waited=false;
        if self.empty(){waited=self.fill(fd,deadline)?;}
        let available=&self.bytes[self.pos..self.end];
        if available.len()>=4{
            let total=frame_len(available)?;
            if available[3]!=*seq{return Err(invalid())}
            if available.len()>=total{
                reply.0.clear();reply.0.extend_from_slice(&available[..total]);
                self.pos+=total;*seq=seq.wrapping_add(1);
                return Ok(waited)
            }
        }
        let mut header=[0;4];
        waited|=self.exact(fd,deadline,&mut header)?;
        let total=frame_len(&header)?;
        if header[3]!=*seq{return Err(invalid())}
        reply.0.resize(total,0);reply.0[..4].copy_from_slice(&header);
        waited|=self.exact(fd,deadline,&mut reply.0[4..])?;
        *seq=seq.wrapping_add(1);
        Ok(waited)
    }
}

// Same maintenance frames as the existing batched reset, but on the sole
// owning thread (like libpq). No Tokio handoff, no application commands,
// no unconfirmed release. The same absolute timeout covers all three replies.
fn owner_reset_batch(fd:std::os::fd::RawFd,frames:&[u8],reader:&mut PollReader,reply:&mut Packet,deadline:Instant)->Result<u16>{
    if !reader.empty()||!reader.partial.is_empty(){return Err(invalid())}
    let mut rest=frames;
    while !rest.is_empty(){
        if Instant::now()>=deadline{return Err(timed_out())}
        let n=unsafe{libc::send(fd,rest.as_ptr().cast(),rest.len(),libc::MSG_DONTWAIT|libc::MSG_NOSIGNAL)};
        if n>0{rest=&rest[n as usize..];continue}
        if n==0{return Err(invalid())}
        let err=io::Error::last_os_error();
        if err.kind()==io::ErrorKind::Interrupted{continue}
        if err.kind()!=io::ErrorKind::WouldBlock{return Err(err)}
        let left=deadline.checked_duration_since(Instant::now()).filter(|d|!d.is_zero()).ok_or_else(timed_out)?;
        let mut p=libc::pollfd{fd,events:libc::POLLOUT,revents:0};
        let rc=unsafe{libc::poll(&mut p,1,left.as_millis().saturating_add(1).min(i32::MAX as u128) as i32)};
        if rc==0{return Err(timed_out())}
        if rc<0{let e=io::Error::last_os_error();if e.kind()==io::ErrorKind::Interrupted{continue}return Err(e)}
    }
    let mut status=0;
    for _ in 0..3{
        let mut seq=1;
        reader.frame(fd,deadline,&mut seq,reply)?;
        status=ok_status(reply.body())?;
        if status&MORE!=0{return Err(invalid())}
    }
    if !reader.empty()||status&1!=0{return Err(invalid())}
    Ok(status)
}

pub(super) enum CooperativeRead{Data(usize),Wait(i32,u64)}

pub(super) struct Lease{
    back:Option<Backend>,
    pool:Arc<Pool>,
    slot:Option<OwnedSemaphorePermit>,
    admission:Option<OwnedSemaphorePermit>,
    phase:Phase,
    command:Vec<u8>,
    reply:Packet,
    offset:usize,
    seq:u8,
    deadline:Option<Instant>,
    started:Option<Instant>,
    cmd:u8,
    session_start:Option<Instant>,
    sampled:bool,
    poisoned:bool,
    sent_command:bool,
    poll_reader:Option<PollReader>,
}
impl Lease{
    pub(super) fn new(back:Backend,pool:Arc<Pool>,slot:OwnedSemaphorePermit,admission:OwnedSemaphorePermit,sampled:bool)->Self{
        // Allocate request-private buffers only when a physical command needs them.
        let poll_reader=None;
        Self{back:Some(back),pool,slot:Some(slot),admission:Some(admission),phase:Phase::Idle,command:Vec::new(),reply:Packet(Vec::new()),offset:0,seq:1,deadline:None,started:None,cmd:0,session_start:sampled.then(Instant::now),sampled,poisoned:false,sent_command:false,poll_reader}
    }
    fn remaining(&self)->Result<Duration>{
        self.deadline.and_then(|d|d.checked_duration_since(Instant::now())).filter(|d|!d.is_zero()).ok_or_else(timed_out)
    }
    fn finish_command(&mut self){
        if self.sampled{finish(self.pool.profile.commands.get(self.cmd as usize),self.started.take());}
        self.deadline=None;
    }
    fn send_frame(&mut self,rt:&tokio::runtime::Handle,frame:&[u8])->Result<bool>{
        if self.phase!=Phase::Idle||self.offset!=self.reply.0.len()||frame[3]!=0||frame_len(frame)?!=frame.len(){return Err(invalid())}
        let next=command_phase(&frame[4..])?;
        if next==Phase::Quit{self.phase=next;return Ok(false)} // COM_QUIT is logical only.
        // Every command except logical QUIT is potentially session-affecting.
        self.sent_command=true;
        self.cmd=frame[4];self.seq=1;
        self.deadline=Some(Instant::now()+Duration::from_secs(30));
        self.started=self.sampled.then(Instant::now);
        let remaining=self.remaining()?;
        let back=self.back.as_mut().ok_or_else(invalid)?;
        // No write may overtake an unread result. BufReader has no pending writes.
        if !back.io.buffer().is_empty()||self.poll_reader.as_ref().is_some_and(|r|!r.empty()||!r.partial.is_empty()){return Err(invalid())}
        let n=match back.io.get_ref().try_write(frame){
            Ok(n)=>n,Err(e) if e.kind()==io::ErrorKind::WouldBlock=>0,Err(e)=>return Err(e)
        };
        if n<frame.len(){
            rt.block_on(async{timeout(remaining,back.write_all(&frame[n..])).await}).map_err(|_|timed_out())??;
        }
        self.phase=next;
        if next==Phase::Idle{self.finish_command()}
        Ok(n<frame.len())
    }
    pub(super) fn write(&mut self,rt:&tokio::runtime::Handle,mut bytes:&[u8])->Result<bool>{
        // Once poisoned, never allow subsequent I/O to make a failed stream reusable.
        if self.poisoned{return Err(invalid())}
        // A panic or any error keeps this lease poisoned until destruction.
        self.poisoned=true;
        let mut waited=false;
        while !bytes.is_empty(){
            if self.phase!=Phase::Idle||self.offset!=self.reply.0.len(){return Err(invalid())}
            // Common mysqlnd path: entire packet in the caller's buffer.
            if self.command.is_empty()&&bytes.len()>=4{
                let total=frame_len(bytes)?;
                if bytes[3]!=0{return Err(invalid())}
                if bytes.len()>=total{
                    waited|=self.send_frame(rt,&bytes[..total])?;
                    bytes=&bytes[total..];continue
                }
            }
            // Fragmented header/payload: never send unvalidated fragments.
            if self.command.len()<4{
                let n=(4-self.command.len()).min(bytes.len());
                self.command.extend_from_slice(&bytes[..n]);bytes=&bytes[n..];
                if self.command.len()<4{continue}
            }
            let total=frame_len(&self.command)?;
            if self.command[3]!=0{return Err(invalid())}
            let n=(total-self.command.len()).min(bytes.len());
            self.command.extend_from_slice(&bytes[..n]);bytes=&bytes[n..];
            if self.command.len()==total{
                let mut frame=std::mem::take(&mut self.command);
                waited|=self.send_frame(rt,&frame)?;
                frame.clear();
                self.command=if frame.capacity()>256*1024{Vec::with_capacity(512)}else{frame};
            }
        }
        self.poisoned=false;Ok(waited)
    }
    fn load_reply(&mut self,rt:&tokio::runtime::Handle)->Result<bool>{
        if self.phase==Phase::Idle||self.phase==Phase::Quit||!self.command.is_empty(){return Err(invalid())}
        let remaining=self.remaining()?;
        let back=self.back.as_mut().ok_or_else(invalid)?;
        if self.pool.poll_read{
            let reader=self.poll_reader.get_or_insert_with(PollReader::new);
            // Never discard or overtake bytes buffered by the async path.
            if !back.io.buffer().is_empty(){return Err(invalid())}
            let waited=reader.frame(back.io.get_ref().as_raw_fd(),self.deadline.ok_or_else(timed_out)?,&mut self.seq,&mut self.reply)?;
            self.phase=next_phase(self.phase,self.reply.body())?;
            self.offset=0;
            if self.phase==Phase::Idle{
                if !reader.empty(){return Err(invalid())}
                self.finish_command();
            }
            return Ok(waited);
        }
        // A ready socket need not enter block_on or allocate a timeout.
        // poll_fill_buf never consumes data; on Pending the async fallback
        // immediately re-polls with its real waker, retaining partial bytes.
        if back.io.buffer().is_empty(){
            let mut cx=std::task::Context::from_waker(std::task::Waker::noop());
            if let std::task::Poll::Ready(result)=std::pin::Pin::new(&mut back.io).poll_fill_buf(&mut cx){
                if result?.is_empty(){return Err(io::Error::from(io::ErrorKind::UnexpectedEof))}
            }
        }
        let buffered=back.io.buffer();
        let ready=if buffered.len()>=4{
            let total=frame_len(buffered)?;
            if buffered[3]!=self.seq{return Err(invalid())}
            if buffered.len()>=total{
                self.reply.0.clear();self.reply.0.extend_from_slice(&buffered[..total]);
                back.io.consume(total);self.seq=self.seq.wrapping_add(1);true
            }else{false}
        }else{false};
        if !ready{
            rt.block_on(async{timeout(remaining,read_into(back,&mut self.seq,&mut self.reply)).await}).map_err(|_|timed_out())??;
        }
        self.phase=next_phase(self.phase,self.reply.body())?;
        self.offset=0;
        if self.phase==Phase::Idle{self.finish_command()}
        Ok(!ready)
    }
    pub(super) fn read(&mut self,rt:&tokio::runtime::Handle,out:&mut[u8])->(Result<usize>,usize){
        if self.poisoned{return (Err(invalid()),0)}
        self.poisoned=true;
        let mut waited=false;
        let result=(||{
            if self.offset==self.reply.0.len(){
                if self.reply.0.capacity()>256*1024{self.reply.0=Vec::with_capacity(2048);self.offset=0;}
                waited=self.load_reply(rt)?;
            }
            let n=out.len().min(self.reply.0.len()-self.offset);
            out[..n].copy_from_slice(&self.reply.0[self.offset..self.offset+n]);
            self.offset+=n;Ok(n)
        })();
        if result.is_ok(){self.poisoned=false}
        (result,usize::from(waited))
    }
    pub(super) fn cooperative_supported(&self)->bool{self.pool.poll_read}
    // The Rust borrow ends before returning an FD. C may suspend only on
    // WouldBlock, then retry this same live lease without replaying SQL.
    pub(super) fn read_cooperative(&mut self,out:&mut[u8])->Result<CooperativeRead>{
        if self.poisoned{return Err(invalid())}
        self.poisoned=true;
        let result=(||{
            if self.offset==self.reply.0.len(){
                if self.phase==Phase::Idle||self.phase==Phase::Quit||!self.command.is_empty(){return Err(invalid())}
                if self.reply.0.capacity()>256*1024{self.reply.0=Vec::with_capacity(2048);self.offset=0;}
                let deadline=self.deadline.ok_or_else(timed_out)?;
                let back=self.back.as_ref().ok_or_else(invalid)?;
                if !back.io.buffer().is_empty(){return Err(invalid())}
                if !self.pool.poll_read{return Err(invalid())}
                let reader=self.poll_reader.get_or_insert_with(PollReader::new);
                let fd=back.io.get_ref().as_raw_fd();
                if !reader.cooperative_frame(fd,deadline,&mut self.seq,&mut self.reply)?{
                    let left=deadline.checked_duration_since(Instant::now()).filter(|d|!d.is_zero()).ok_or_else(timed_out)?;
                    return Ok(CooperativeRead::Wait(fd,left.as_millis().saturating_add(1).min(30_000) as u64));
                }
                self.phase=next_phase(self.phase,self.reply.body())?;
                self.offset=0;
                if self.phase==Phase::Idle{
                    if !reader.empty()||!reader.partial.is_empty(){return Err(invalid())}
                    self.finish_command();
                }
            }
            let n=out.len().min(self.reply.0.len()-self.offset);
            out[..n].copy_from_slice(&self.reply.0[self.offset..self.offset+n]);
            self.offset+=n;
            Ok(CooperativeRead::Data(n))
        })();
        if result.is_ok(){self.poisoned=false}
        result
    }
    pub(super) fn close(mut self,rt:&tokio::runtime::Handle,failed:bool){
        if self.sampled{finish(Some(&self.pool.profile.phases[2]),self.session_start.take());}
        // Only a fully consumed, explicitly closed logical session can be reset
        // and reused. Do not attempt to recover an uncertain protocol stream.
        if failed||self.poisoned||self.phase!=Phase::Quit||!self.command.is_empty()||self.offset!=self.reply.0.len(){return}
        if self.back.as_ref().is_some_and(|b|!b.io.buffer().is_empty())||self.poll_reader.as_ref().is_some_and(|r|!r.empty()||!r.partial.is_empty()){return}
        let Some(mut back)=self.back.take() else{return};
        let Some(slot)=self.slot.take() else{return};
        let Some(admission)=self.admission.take() else{return};
        let pool=self.pool.clone();let sampled=self.sampled;
        // A logical lease that sent no physical command is still in the
        // authenticated/reset baseline. Reject readable/failed sockets and
        // retain both permits until publication. Never classify SQL by prefix.
        if !self.sent_command&&pool.skip_unused_reset&&back.meta.status&1==0&&back.idle_healthy(){
            pool.return_unused(back);
            drop(slot);drop(admission);
            return
        }
        // Compare owner-thread acknowledged reset with detached reset.
        // Keep the same timeout, commands, exclusive capacity and discard policy.
        if pool.sync_reset&&!pool.async_reset{
            // Sample only the existing diagnostic stream, never the standard profile.
            let cpu_time=||{
                let mut ts=libc::timespec{tv_sec:0,tv_nsec:0};
                if unsafe{libc::clock_gettime(libc::CLOCK_THREAD_CPUTIME_ID,&mut ts)}==0{
                    Some(ts.tv_sec as u128*1_000_000_000+ts.tv_nsec as u128)
                }else{None}
            };
            let wall=sampled.then(Instant::now);
            let cpu=if sampled{cpu_time()}else{None};
            if pool.owner_reset{
                let result=(||{
                    let frames=pool.batch_frames.as_ref().ok_or_else(invalid)?;
                    if !self.pool.poll_read{return Err(invalid())}
                    let reader=self.poll_reader.get_or_insert_with(PollReader::new);
                    let status=owner_reset_batch(back.io.get_ref().as_raw_fd(),frames,reader,&mut self.reply,Instant::now()+Duration::from_secs(5))?;
                    if !back.idle_healthy(){return Err(invalid())}
                    back.meta.status=status;
                    Ok::<(),io::Error>(())
                })();
                if result.is_ok(){
                    pool.owner_resets.fetch_add(1,Ordering::Relaxed);
                    pool.return_reset(back);
                }else{
                    drop(back);
                    pool.discarded.fetch_add(1,Ordering::Relaxed);
                }
            }else{
                rt.block_on(pool.recycle(back,if sampled{Some(&pool.profile)}else{None}));
            }
            if let (Some(wall),Some(cpu),Some(end))=(wall,cpu,if sampled{cpu_time()}else{None}){
                eprintln!("MYSQL_NATIVE_RESET_OWNER_SAMPLE wall_ns={} cpu_ns={}",wall.elapsed().as_nanos(),end.saturating_sub(cpu));
            }
            drop(slot);
            drop(admission);
            return
        }
        // The maintenance task owns only the detached native socket,
        // never a Zend pointer. Keep both permits until reset completes.
        // The existing shutdown drain waits for every admission permit.
        if pool.async_reset{pool.async_reset_submitted.fetch_add(1,Ordering::Relaxed);}
        rt.spawn(async move{
            let _admission=admission;
            pool.recycle(back,if sampled{Some(&pool.profile)}else{None}).await;
            if pool.async_reset{pool.async_reset_completed.fetch_add(1,Ordering::Relaxed);}
            drop(slot);
        });
    }
}
impl Drop for Lease{
    fn drop(&mut self){
        if let Some(back)=self.back.take(){
            drop(back);self.pool.discarded.fetch_add(1,Ordering::Relaxed);
        }
        // Drop socket before permit, and admission last.
        drop(self.slot.take());drop(self.admission.take());
    }
}
#[cfg(test)]
mod tests{
    use super::*;
    #[test]fn cooperative_frame_waits_only_for_missing_bytes(){
        use std::io::Write;
        use std::os::unix::net::UnixStream;
        let(client,mut peer)=UnixStream::pair().unwrap();
        let mut reader=PollReader::new();let mut seq=1;let mut reply=Packet(Vec::new());
        let deadline=Instant::now()+Duration::from_secs(1);
        let fd=client.as_raw_fd();
        assert!(!reader.cooperative_frame(fd,deadline,&mut seq,&mut reply).unwrap());
        peer.write_all(&[3,0]).unwrap();
        assert!(!reader.cooperative_frame(fd,deadline,&mut seq,&mut reply).unwrap());
        assert_eq!(seq,1);assert!(reply.0.is_empty());
        peer.write_all(&[0,1,9]).unwrap();
        assert!(!reader.cooperative_frame(fd,deadline,&mut seq,&mut reply).unwrap());
        assert_eq!(seq,1);assert!(reply.0.is_empty());
        peer.write_all(&[8,7,1,0,0,2,6]).unwrap();
        assert!(reader.cooperative_frame(fd,deadline,&mut seq,&mut reply).unwrap());
        assert_eq!(seq,2);assert_eq!(reply.0,[3,0,0,1,9,8,7]);
        assert!(reader.cooperative_frame(fd,deadline,&mut seq,&mut reply).unwrap());
        assert_eq!(seq,3);assert_eq!(reply.0,[1,0,0,2,6]);
        assert!(reader.empty()&&reader.partial.is_empty());
        peer.write_all(&[1,0,0,9,5]).unwrap();
        assert!(reader.cooperative_frame(fd,deadline,&mut seq,&mut reply).is_err());
        assert_eq!(seq,3);
    }
    #[test]fn owner_batch_requires_every_ack_and_no_extra_bytes(){
        use std::io::{Read,Write};
        use std::os::unix::net::UnixStream;
        for bad in 0..=5{
            let (client,mut peer)=UnixStream::pair().unwrap();
            let frames=maintenance_frames(b"test_db");
            let expected=frames.clone();
            let actor=std::thread::spawn(move||{
                let mut incoming=vec![0;expected.len()];
                peer.read_exact(&mut incoming).unwrap();assert_eq!(incoming,expected);
                let mut replies=Vec::new();
                for i in 1..=3{
                    if bad==4&&i==3{break}
                    let body=if bad==i{error_packet()}else{generic_ok()};
                    replies.extend([body.len() as u8,0,0,1]);replies.extend_from_slice(body);
                }
                if bad==5{replies.extend([1,0,0,1,0]);}
                peer.write_all(&replies).unwrap();
            });
            let mut reader=PollReader::new();let mut reply=Packet(Vec::with_capacity(256));
            let result=owner_reset_batch(client.as_raw_fd(),&frames,&mut reader,&mut reply,Instant::now()+Duration::from_secs(1));
            assert_eq!(result.is_ok(),bad==0,"case {bad}");
            actor.join().unwrap();
        }
    }
    #[test]fn direct_response_states(){
        assert_eq!(command_phase(&[1]).unwrap(),Phase::Quit);
        assert!(command_phase(&[1,0]).is_err());
        assert!(command_phase(&[0x11]).is_err());
        assert!(command_phase(&[0x17,0,0,0,0,1,0,0,0,0]).is_err());
        assert!(next_phase(Phase::First(3),&[0xfb]).is_err());
        assert!(next_phase(Phase::First(3),&[252,1]).is_err());
        assert!(next_phase(Phase::First(3),&[252,1,16]).is_err());
        let eof=[0xfe,0,0,2,0];
        let col=[0,0,0,0,0,0,12,0,0,0,0,0,0,0,0,0,0,0,0];
        let mut phase=Phase::First(0x16);
        for p in [&[0,1,0,0,0,1,0,1,0,0,0,0][..],&col,&eof,&col,&eof]{
            phase=next_phase(phase,p).unwrap();
        }
        assert_eq!(phase,Phase::Idle);
        let mut phase=Phase::First(3);
        for p in [&[1][..],&col,&eof,&[0xfb],&eof]{phase=next_phase(phase,p).unwrap();}
        assert_eq!(phase,Phase::Idle);
        let more=[0xfe,0,0,10,0];
        assert_eq!(next_phase(Phase::Rows(3),&more).unwrap(),Phase::First(3));
        assert!(next_phase(Phase::Rows(0x17),&more).is_err());
        assert!(next_phase(Phase::ColumnEnd(3),&[0,0,0,2,0,0,0]).is_err());
        assert!(frame_len(&[0,0,0,0]).is_err());
        assert!(frame_len(&[1,0,128,0]).is_err());
        assert_eq!(frame_len(&[1,0,0,0]).unwrap(),5);
    }
    // Use a real loopback socket and a scripted peer, not a real MySQL server.
    // The PHP-facing synchronous API runs outside the Tokio executor.
    fn fault_lease(rt:&tokio::runtime::Runtime, payload:Vec<u8>, stall:bool, expect_write:bool, poll_read:bool)->(Lease,Arc<Pool>,Arc<Semaphore>,tokio::task::JoinHandle<()>){
        let (socket,peer,addr)=rt.block_on(async{
            let listener=tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
            let addr=listener.local_addr().unwrap();
            let socket=TcpStream::connect(addr).await.unwrap();
            let (peer,_)=listener.accept().await.unwrap();
            (socket,peer,addr)
        });
        let mut pool=Pool::new(Arc::new(Settings{listen:addr,upstream:addr,user:b"test".to_vec(),db:b"test".to_vec(),
            password:b"test".to_vec(),upstream_password:b"test".to_vec(),max:1,rsa_key:None}));
        pool.poll_read=poll_read;pool.skip_unused_reset=true;let pool=Arc::new(pool);
        let admission=Arc::new(Semaphore::new(1));
        let slot=pool.slots.clone().try_acquire_owned().unwrap();
        let permit=admission.clone().try_acquire_owned().unwrap();
        let actor=rt.spawn(async move{
            let mut peer=peer;
            let mut cmd=[0;6];
            if !expect_write{assert!(peer.read_exact(&mut cmd).await.is_err());return}
            peer.read_exact(&mut cmd).await.unwrap();
            assert_eq!(cmd,[2,0,0,0,3,b'x']);
            if stall{tokio::time::sleep(Duration::from_millis(250)).await;}
            else if !payload.is_empty(){peer.write_all(&payload).await.unwrap();}
            // Dropping the peer simulates EOF, including mid-frame.
        });
        let back=Backend{io:BufReader::new(socket),meta:BackendMeta{thread_id:1,status:2,version:[0;128]},last_probe:None,birth:Instant::now(),physical_budget:None};
        (Lease::new(back,pool.clone(),slot,permit,false),pool,admission,actor)
    }

    #[test]fn physical_faults_discard_and_release_capacity(){
        let rt=tokio::runtime::Builder::new_multi_thread().worker_threads(1).enable_all().build().unwrap();
        for poll_read in [false,true]{
        for (payload,stall) in [
            (vec![],false), // EOF before header
            (vec![7,0],false), // truncated header
            (vec![7,0,0,1,0,0],false), // truncated payload
            (vec![7,0,0,2,0,0,0,2,0,0,0],false), // wrong sequence
            (vec![1,0,0,1,0xfb],false), // forbidden LOCAL INFILE
            (vec![],true), // actual timed read of a stalled peer
        ]{
            let (mut lease,pool,admission,actor)=fault_lease(&rt,payload,stall,true,poll_read);
            // Fragmented command must not be sent until complete.
            lease.write(rt.handle(),&[2,0]).unwrap();
            lease.write(rt.handle(),&[0,0,3,b'x']).unwrap();
            if stall{lease.deadline=Some(Instant::now()+Duration::from_millis(40));}
            let mut out=[0xa5;16];
            let (result,_)=lease.read(rt.handle(),&mut out);
            assert!(result.is_err());
            if stall{assert_eq!(result.unwrap_err().kind(),io::ErrorKind::TimedOut);}
            assert_eq!(out,[0xa5;16],"invalid data exposed to mysqlnd");
            assert!(lease.write(rt.handle(),&[1,0,0,0,1]).is_err(),"poisoned lease accepted command");
            assert!(lease.read(rt.handle(),&mut out).0.is_err(),"poisoned lease accepted read");
            lease.close(rt.handle(),false);
            assert_eq!(pool.discarded.load(Ordering::Relaxed),1);
            assert_eq!(pool.reset.load(Ordering::Relaxed),0);
            assert!(pool.idle.lock().unwrap().is_empty());
            assert_eq!(pool.slots.available_permits(),1);
            assert_eq!(admission.available_permits(),1);
            rt.block_on(actor).unwrap();
        }
        }
    }

    #[test]fn untouched_physical_lease_can_return_without_reset(){
        let rt=tokio::runtime::Runtime::new().unwrap();
        let (mut lease,pool,admission,actor)=fault_lease(&rt,vec![],false,false,true);
        assert!(lease.poll_reader.is_none());
        assert_eq!(lease.reply.0.capacity(),0);
        assert_eq!(lease.command.capacity(),0);
        lease.write(rt.handle(),&[1,0,0,0,1]).unwrap(); // logical QUIT only
        assert!(lease.poll_reader.is_none());
        lease.close(rt.handle(),false);
        assert_eq!(pool.unused_returns.load(Ordering::Relaxed),1);
        assert_eq!(pool.reset.load(Ordering::Relaxed),0);
        assert_eq!(pool.idle.lock().unwrap().len(),1);
        assert_eq!(admission.available_permits(),1);
        pool.idle.lock().unwrap().clear();
        rt.block_on(actor).unwrap();
    }
    #[test]fn physical_ready_and_fragmented_reply(){
        for poll_read in [false,true]{
        let rt=tokio::runtime::Builder::new_multi_thread().worker_threads(1).enable_all().build().unwrap();
        let (socket,peer)=rt.block_on(async{
            let listener=tokio::net::TcpListener::bind("127.0.0.1:0").await.unwrap();
            let socket=TcpStream::connect(listener.local_addr().unwrap()).await.unwrap();
            let (peer,_)=listener.accept().await.unwrap();
            (socket,peer)
        });
        let mut pool=Pool::new(Arc::new(Settings{listen:socket.local_addr().unwrap(),upstream:socket.peer_addr().unwrap(),user:b"test".to_vec(),db:b"test".to_vec(),password:b"test".to_vec(),upstream_password:b"test".to_vec(),max:1,rsa_key:None}));
        pool.poll_read=poll_read;pool.skip_unused_reset=true;let pool=Arc::new(pool);
        let admission=Arc::new(Semaphore::new(1));
        let slot=pool.slots.clone().try_acquire_owned().unwrap();
        let permit=admission.clone().try_acquire_owned().unwrap();
        let back=Backend{io:BufReader::new(socket),meta:BackendMeta{thread_id:1,status:2,version:[0;128]},last_probe:None,birth:Instant::now(),physical_budget:None};
        let mut lease=Lease::new(back,pool,slot,permit,false);
        let packet=[7u8,0,0,1,0,0,0,2,0,0,0];
        let mut peer=peer;
        for fragmented in [false,true]{
            lease.write(rt.handle(),&[2,0,0,0,3,b'x']).unwrap();
            rt.block_on(async{
                let mut command=[0;6];peer.read_exact(&mut command).await.unwrap();
                assert_eq!(command,[2,0,0,0,3,b'x']);
                peer.write_all(if fragmented{&packet[..2]}else{&packet[..]}).await.unwrap();
                lease.back.as_ref().unwrap().io.get_ref().readable().await.unwrap();
            });
            if fragmented{
                let task=rt.spawn(async move{tokio::time::sleep(Duration::from_millis(10)).await;peer.write_all(&packet[2..]).await.unwrap();peer});
                let mut reply=[0;11];
                let (result,waits)=lease.read(rt.handle(),&mut reply);
                assert_eq!(result.unwrap(),packet.len());assert_eq!(reply,packet);assert_eq!(waits,1);
                peer=rt.block_on(task).unwrap();
            }else{
                let mut reply=[0;11];
                let (result,_)=lease.read(rt.handle(),&mut reply);
                assert_eq!(result.unwrap(),packet.len());assert_eq!(reply,packet);
            }
            assert_eq!(lease.phase,Phase::Idle);
        }
        }
    }

    #[test]fn poll_reader_buffered_frames_validate_before_consuming(){
        let mut reader=PollReader::new();
        let packet=[7u8,0,0,1,0,0,0,2,0,0,0];
        reader.bytes[..11].copy_from_slice(&packet);
        let mut second=packet;second[3]=2;
        reader.bytes[11..22].copy_from_slice(&second);
        reader.end=22;
        let mut seq=1;let mut reply=Packet(Vec::new());
        let deadline=Instant::now()+Duration::from_secs(2);
        // Fully buffered path must not read from the deliberately invalid fd.
        assert!(!reader.frame(-1,deadline,&mut seq,&mut reply).unwrap());
        assert_eq!(reply.0,packet);assert_eq!(seq,2);assert_eq!(reader.pos,11);
        let mut wrong=3;
        assert!(reader.frame(-1,deadline,&mut wrong,&mut reply).is_err());
        assert_eq!(reader.pos,11);assert_eq!(wrong,3);assert_eq!(reply.0,packet);
        assert!(!reader.frame(-1,deadline,&mut seq,&mut reply).unwrap());
        assert_eq!(reply.0,second);assert_eq!(seq,3);assert!(reader.empty());
        reader.pos=0;reader.end=4;reader.bytes[..4].copy_from_slice(&[0,0,0,3]);
        assert!(reader.frame(-1,deadline,&mut seq,&mut reply).is_err());
        assert_eq!(reader.pos,0);assert_eq!(seq,3);
    }

    #[test]fn physical_failed_write_discards_socket(){
        let rt=tokio::runtime::Builder::new_multi_thread().worker_threads(1).enable_all().build().unwrap();
        let (mut lease,pool,admission,actor)=fault_lease(&rt,vec![],false,false,false);
        rt.block_on(lease.back.as_mut().unwrap().io.get_mut().shutdown()).unwrap();
        // Wait until the peer observed EOF. A send on a shut down write half fails.
        rt.block_on(actor).unwrap();
        assert!(lease.write(rt.handle(),&[2,0,0,0,3,b'x']).is_err());
        assert!(lease.write(rt.handle(),&[1,0,0,0,1]).is_err());
        lease.close(rt.handle(),false);
        assert_eq!(pool.discarded.load(Ordering::Relaxed),1);
        assert_eq!(pool.reset.load(Ordering::Relaxed),0);
        assert_eq!(pool.slots.available_permits(),1);
        assert_eq!(admission.available_permits(),1);
    }

}

