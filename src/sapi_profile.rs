//! Worker-local sampled wall-clock profiling. No shared hot-path counters,
//! no application data, no timings on ordinary unprofiled requests.
//! bridge_total includes startup + execute + shutdown; do not add them twice.
pub const PHASES:[&str;7]=["queue","marshal","startup","execute","shutdown","bridge_total","response"];
#[derive(Default)]
pub struct Profile{
    count:u64,
    totals:[u64;7],
    maxima:[u64;7],
    body_bytes:u64,
    pub failed:u64,
}
pub fn ns(d:std::time::Duration)->u64{d.as_nanos().min(u64::MAX as u128) as u64}
impl Profile{
    pub fn record(&mut self,values:[u64;7],body:usize){
        self.count+=1;
        self.body_bytes=self.body_bytes.saturating_add(body as u64);
        for (i,v) in values.into_iter().enumerate(){
            self.totals[i]=self.totals[i].saturating_add(v);
            self.maxima[i]=self.maxima[i].max(v);
        }
    }
    pub fn report(&self,worker:usize,requests:u64){
        // One atomic stdout line per worker, after all requests finish.
        let phases=PHASES.iter().enumerate().map(|(i,p)|format!("{p}_ns={} {p}_max_ns={}",self.totals[i],self.maxima[i])).collect::<Vec<_>>().join(" ");
        println!("TENSEKAI_SAPI_PROFILE worker={worker} requests={requests} samples={} failed={} body_bytes={} {phases}",self.count,self.failed,self.body_bytes);
    }
}
