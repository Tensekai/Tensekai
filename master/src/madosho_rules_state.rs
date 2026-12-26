//! Privileged persistence broker. A worker can propose only its own bounded
//! Madosho.rules source, never a filename, command or another site's identity.
use std::{fs::{self,File,OpenOptions},io::{self,Read,Write},os::{fd::AsRawFd,unix::{fs::{MetadataExt,OpenOptionsExt},net::UnixStream}},path::{Path,PathBuf},sync::atomic::{AtomicU64,Ordering},time::Duration};
const MAX:usize=16*1024;
const MISSING:u32=u32::MAX;
static SEQ:AtomicU64=AtomicU64::new(0);
fn invalid()->io::Error{io::Error::new(io::ErrorKind::InvalidData,"invalid Madosho.rules state")}
fn validate(bytes:&[u8])->io::Result<()>{
    if bytes.len()>MAX{return Err(invalid())}
    crate::madosho_rules::Policy::compile(std::str::from_utf8(bytes).map_err(|_|invalid())?).map_err(|_|invalid())?;
    Ok(())
}
pub struct State{path:PathBuf,initial:Option<Vec<u8>>,_lock:File}
impl State{
    pub fn open(config:&Path,uid:u32)->io::Result<Self>{
        let dir=config.parent().ok_or_else(invalid)?;
        let name=config.file_name().and_then(|s|s.to_str()).ok_or_else(invalid)?;
        if name.len()>128{return Err(invalid())}
        let path=dir.join(format!(".{name}.{uid}.madosho_rules-state"));
        // Lock the revision namespace for the lifetime of its broker. A
        // previous generation with a pending write cannot overwrite a newer
        // generation's committed state after the new broker reads it.
        let lock=OpenOptions::new().read(true).write(true).create(true).mode(0o600).custom_flags(libc::O_NOFOLLOW|libc::O_NONBLOCK).open(dir.join(format!(".{name}.{uid}.madosho_rules-lock")))?;
        let m=lock.metadata()?;
        if !m.is_file()||m.uid()!=0||m.nlink()!=1||m.mode()&0o077!=0{return Err(invalid())}
        if unsafe{libc::flock(lock.as_raw_fd(),libc::LOCK_EX|libc::LOCK_NB)}!=0{return Err(io::Error::last_os_error())}
        let initial=match OpenOptions::new().read(true).custom_flags(libc::O_NOFOLLOW|libc::O_NONBLOCK).open(&path){
            Ok(f)=>{
                let m=f.metadata()?;
                if !m.is_file()||m.uid()!=0||m.nlink()!=1||m.mode()&0o077!=0||m.len()>MAX as u64{return Err(invalid())}
                let mut bytes=Vec::new();f.take((MAX+1) as u64).read_to_end(&mut bytes)?;
                validate(&bytes)?;Some(bytes)
            },
            Err(e) if e.kind()==io::ErrorKind::NotFound=>None,
            Err(e)=>return Err(e),
        };
        Ok(Self{path,initial,_lock:lock})
    }
    fn commit(&self,bytes:&[u8])->io::Result<()>{
        validate(bytes)?;
        let dir=self.path.parent().ok_or_else(invalid)?;
        let tmp=dir.join(format!(".madosho_rules-tmp-{}-{}",std::process::id(),SEQ.fetch_add(1,Ordering::Relaxed)));
        let mut f=OpenOptions::new().write(true).create_new(true).mode(0o600).custom_flags(libc::O_NOFOLLOW).open(&tmp)?;
        let result=(||->io::Result<()>{f.write_all(bytes)?;f.sync_all()?;fs::rename(&tmp,&self.path)?;Ok(())})();
        if result.is_err(){let _=fs::remove_file(&tmp);return result}
        if let Err(e)=File::open(dir).and_then(|d|d.sync_all()){
            eprintln!("TENSEKAI_MADOSHO_RULES_STATE_DURABILITY_WARNING: {e}");
        }
        Ok(())
    }
    pub fn serve(self,mut socket:UnixStream)->io::Result<()>{
        socket.set_write_timeout(Some(Duration::from_secs(2)))?;
        match &self.initial{
            Some(bytes)=>{socket.write_all(&(bytes.len() as u32).to_be_bytes())?;socket.write_all(bytes)?;},
            None=>socket.write_all(&MISSING.to_be_bytes())?,
        }
        loop{
            let mut header=[0u8;4];
            // Idle connection consumes only one bounded broker thread per
            // generation. After the first byte, frame completion is bounded.
            socket.set_read_timeout(None)?;
            match socket.read(&mut header[..1])?{0=>return Ok(()),_=>{}}
            socket.set_read_timeout(Some(Duration::from_secs(2)))?;
            socket.read_exact(&mut header[1..])?;
            let len=u32::from_be_bytes(header) as usize;
            if len>MAX{return Err(invalid())}
            let mut bytes=vec![0;len];socket.read_exact(&mut bytes)?;
            std::thread::sleep(Duration::from_millis(250));
            let ok=self.commit(&bytes).is_ok();
            socket.write_all(&[u8::from(ok)])?;
        }
    }
}
