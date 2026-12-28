//! Experimental, trusted Classic application and Observer generation scope.
//! This is not an authentication token. Callers still pass driver credentials.
use std::{cell::Cell,io,sync::{Arc,OnceLock,atomic::{AtomicU64,Ordering}}};

static GENERATION:OnceLock<Arc<AtomicU64>>=OnceLock::new();
#[derive(Clone,Copy,PartialEq,Eq)]
pub(crate) struct Scope { pub app:[u8;32], pub generation:u64 }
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
pub(crate) fn current()->Option<Scope>{
    let scope=CURRENT.with(Cell::get)?;
    still_current(scope).then_some(scope)
}
pub(crate) fn still_current(scope:Scope)->bool{
    GENERATION.get().is_some_and(|g|g.load(Ordering::Acquire)==scope.generation)
}
pub(crate) fn observer_generation()->u64{
    GENERATION.get().map_or(0,|g|g.load(Ordering::Acquire))
}
