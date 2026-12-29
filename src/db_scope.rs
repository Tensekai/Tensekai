//! Experimental, trusted Classic application and Observer generation scope.
//! This is not an authentication token. Callers still pass driver credentials.
use std::{cell::Cell,io,sync::{Arc,OnceLock,atomic::{AtomicU64,Ordering}}};

static GENERATION:OnceLock<Arc<AtomicU64>>=OnceLock::new();
// Set once by runtime startup, after its existing admission policy has
// validated the managed supervisor or the restricted standalone CI profile.
// Native drivers consume the same process-local decision, not env flags.
static COOPERATIVE_MODE:OnceLock<bool>=OnceLock::new();
pub fn configure_cooperative_mode(enabled:bool)->io::Result<()>{
    COOPERATIVE_MODE.set(enabled).map_err(|_|io::Error::other("database cooperative mode already configured"))
}
pub fn cooperative_mode()->bool{COOPERATIVE_MODE.get().copied().unwrap_or(false)}
#[no_mangle]
pub extern "C" fn pr_db_scope_cooperative_mode()->i32{i32::from(cooperative_mode())}
#[derive(Clone,Copy,PartialEq,Eq)]
pub struct Scope { pub app:[u8;32], pub generation:u64 }
thread_local!{static CURRENT:Cell<Option<Scope>>=const{Cell::new(None)};}
pub fn configure(generation:Arc<AtomicU64>)->io::Result<()>{
    GENERATION.set(generation).map_err(|_|io::Error::other("database scope already configured"))
}
pub struct Guard { previous:Option<Scope> }
impl Drop for Guard{fn drop(&mut self){CURRENT.with(|slot|slot.set(self.previous));}}
pub fn enter(app:[u8;32])->Option<Guard>{
    let generation=GENERATION.get()?.load(Ordering::Acquire);
    let scope=(generation!=0).then_some(Scope{app,generation});
    Some(Guard{previous:CURRENT.with(|slot|slot.replace(scope))})
}
// Bind a request to the same generation admitted by the opcode gate.
pub fn enter_at(app:[u8;32],generation:u64)->Option<Guard>{
    let scope=Scope{app,generation};
    if generation==0||!still_current(scope){return None}
    Some(Guard{previous:CURRENT.with(|slot|slot.replace(Some(scope)))})
}
pub fn current()->Option<Scope>{
    let scope=CURRENT.with(Cell::get)?;
    still_current(scope).then_some(scope)
}
pub fn still_current(scope:Scope)->bool{
    GENERATION.get().is_some_and(|g|g.load(Ordering::Acquire)==scope.generation)
}
pub fn observer_generation()->u64{
    GENERATION.get().map_or(0,|g|g.load(Ordering::Acquire))
}


/// Request-owned identity for the scheduler. It is deliberately independent
/// of the readiness ticket, allocator address and PHP-visible request data.
/// A suspended frame holds no active thread-local binding. A retired frame
/// may resume for cleanup, but current() refuses new checkouts.
#[derive(Clone,Copy,PartialEq,Eq)]
pub struct FrameScope(Scope);
impl FrameScope {
    pub fn capture(app:[u8;32],generation:u64)->Option<Self>{
        GENERATION.get()?;
        (generation!=0).then_some(Self(Scope{app,generation}))
    }
    pub fn bind(self)->Guard{
        Guard{previous:CURRENT.with(|slot|slot.replace(Some(self.0)))}
    }
}
#[cfg(test)]
mod tests{
    use super::*;
    #[test]
    fn scheduler_frames_rebind_and_retired_generation_refuses_checkout(){
        let epoch=Arc::new(AtomicU64::new(1));
        configure(epoch.clone()).unwrap();
        let a=FrameScope::capture([1;32],1).unwrap();
        let b=FrameScope::capture([2;32],1).unwrap();
        assert!(current().is_none());
        {
            let _a=a.bind();
            assert_eq!(current().unwrap().app,[1;32]);
        }
        assert!(current().is_none());
        {
            let _b=b.bind();
            assert_eq!(current().unwrap().app,[2;32]);
        }
        assert!(current().is_none());
        {
            let _a=a.bind();
            assert_eq!(current().unwrap().app,[1;32]);
            epoch.store(2,Ordering::Release);
            assert!(current().is_none());
        }
        // Old frame can still enter its teardown without gaining the new
        // signed identity. The new frame, and only it, may use the new epoch.
        let fresh=FrameScope::capture([1;32],2).unwrap();
        {
            let _old=a.bind();
            assert!(current().is_none());
            let _fresh=fresh.bind();
            assert_eq!(current().unwrap().generation,2);
        }
        assert!(current().is_none());
        {let _fresh=fresh.bind();assert_eq!(current().unwrap().app,[1;32]);}
        assert!(current().is_none());
    }
}
