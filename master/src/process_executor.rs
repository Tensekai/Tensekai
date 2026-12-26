//! Linux native foreground executor. No shell, inherited environment or
//! root application execution. The caller owns a private history lock and
//! uses an independently supervised thread, never the HTTP request path.
use crate::{cgroup::{Group,Limits},process_manager::{Definition,Outcome},process_logs::{Logs,nonblocking}};
use std::{ffi::CString,io,os::{fd::AsRawFd,unix::{ffi::OsStrExt,process::{CommandExt,ExitStatusExt}}},path::Path,process::{Child,ChildStdout,ChildStderr,Command,Stdio}};

fn invalid(msg:&str)->io::Error{io::Error::new(io::ErrorKind::InvalidInput,msg)}
fn os_result(value:i32)->io::Result<()>{if value==0{Ok(())}else{Err(io::Error::last_os_error())}}
fn identity(uid:u32,gid:u32)->io::Result<()>{
    if unsafe{libc::geteuid()}!=0||uid<1000||gid<1000||uid==65534||gid==65534||uid==u32::MAX||gid==u32::MAX{
        return Err(invalid("process execution requires root supervisor and nonprivileged site identity"))
    }
    Ok(())
}

pub struct Running{
    child:Child,
    group:Group,
    out:Option<ChildStdout>,
    err:Option<ChildStderr>,
    reaped:bool,
}
impl Running{
    pub fn launch(def:&Definition,uid:u32,gid:u32,parent:&Path,limits:&Limits,nonce:&str)->io::Result<Self>{
        identity(uid,gid)?;
        def.validate().map_err(invalid)?;
        if !def.executable.is_absolute(){return Err(invalid("unresolved process executable"))}
        let cwd=CString::new(def.cwd.as_os_str().as_bytes()).map_err(|_|invalid("invalid working directory"))?;
        let group=Group::create_process(parent,uid,&def.name,nonce,limits)?;
        let attach=group.attach_file()?;
        let owner=unsafe{libc::getpid()};
        let mut cmd=Command::new(&def.executable);
        cmd.args(&def.args).env_clear().envs(&def.env)
            .stdin(Stdio::null()).stdout(Stdio::piped()).stderr(Stdio::piped());
        // Only syscalls, no allocation, logging or locks in the child.
        unsafe{cmd.pre_exec(move||{
            os_result(libc::setpgid(0,0))?;
            let zero=b"0";
            if libc::write(attach.as_raw_fd(),zero.as_ptr().cast(),1)!=1{return Err(io::Error::last_os_error())}
            os_result(libc::setgroups(0,std::ptr::null()))?;
            os_result(libc::setresgid(gid,gid,gid))?;
            os_result(libc::setresuid(uid,uid,uid))?;
            if libc::geteuid()!=uid||libc::getegid()!=gid{return Err(io::Error::from_raw_os_error(libc::EPERM))}
            os_result(libc::prctl(libc::PR_SET_NO_NEW_PRIVS,1,0,0,0))?;
            let core=libc::rlimit{rlim_cur:0,rlim_max:0};
            os_result(libc::setrlimit(libc::RLIMIT_CORE,&core))?;
            // Set after credential changes, which clear PDEATHSIG.
            os_result(libc::prctl(libc::PR_SET_PDEATHSIG,libc::SIGTERM,0,0,0))?;
            if libc::getppid()!=owner{return Err(io::Error::from_raw_os_error(libc::ESRCH))}
            // Check cwd access under the actual tenant identity.
            os_result(libc::chdir(cwd.as_ptr()))?;
            // The child must not inherit a management thread's signal mask.
            let mut mask:libc::sigset_t=std::mem::zeroed();
            os_result(libc::sigemptyset(&mut mask))?;
            os_result(libc::sigprocmask(libc::SIG_SETMASK,&mask,std::ptr::null_mut()))?;
            Ok(())
        });}
        let mut child=cmd.spawn()?;
        let out=child.stdout.take();let err=child.stderr.take();
        let run=Self{child,group,out,err,reaped:false};
        if let Some(p)=&run.out{nonblocking(p)?;}
        if let Some(p)=&run.err{nonblocking(p)?;}
        Ok(run)
    }
    pub fn metrics(&self)->io::Result<serde_json::Value>{self.group.process_metrics()}
    pub fn pid(&self)->u32{self.child.id()}
    pub fn terminate(&mut self)->io::Result<()>{
        if self.reaped{return Ok(())}
        // The unreaped leader's PID cannot be reused. Signal its process
        // group; detached descendants are handled by cgroup.kill.
        let result=unsafe{libc::kill(-(self.pid() as i32),libc::SIGTERM)};
        if result!=0{let e=io::Error::last_os_error();if e.raw_os_error()!=Some(libc::ESRCH){return Err(e)}}
        Ok(())
    }
    pub fn kill(&self)->io::Result<()>{self.group.clear()}
    pub fn poll(&mut self,logs:&mut Logs)->io::Result<Option<Outcome>>{
        logs.drain(&mut self.out,&mut self.err)?;
        let Some(status)=self.child.try_wait()?else{return Ok(None)};
        self.reaped=true;
        // Do not permit a restart while old descendants are still alive.
        self.group.clear()?;
        // With writers gone, the kernel pipe has a finite residual buffer.
        // Bound the drain even if a child passed a descriptor to an outsider.
        for _ in 0..32{
            if self.out.is_none()&&self.err.is_none(){break}
            logs.drain(&mut self.out,&mut self.err)?;
        }
        self.out.take();self.err.take();logs.sync()?;
        Ok(Some(if let Some(code)=status.code(){Outcome::Exit(code)}else{Outcome::Signal(status.signal().unwrap_or(0))}))
    }
}
impl Drop for Running{
    fn drop(&mut self){
        // On log I/O errors, unwind, or failed setup, never leave a live
        // child behind merely because a caller dropped the handle.
        if let Err(e)=self.group.clear(){eprintln!("TENSEKAI_PROCESS_CGROUP_CLEANUP_FAILED: {e}");}
        if !self.reaped{
            let _=self.child.kill();
            let _=self.child.wait();
        }
    }
}
#[cfg(test)]
mod tests{
    use super::*;
    #[test]fn rejects_privileged_identity(){
        assert!(identity(0,1000).is_err());assert!(identity(1000,0).is_err());
        assert!(identity(65534,1000).is_err());assert!(identity(1000,u32::MAX).is_err());
    }
}
