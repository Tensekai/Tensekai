/* Qualified candidate, not a second memory engine. Each slot uses the same
 * original create_with_boot, seal, restore_world, destroy_worlds_range.
 * No PHP stack or Zend pointer crosses the native boundary. */
#include "../../native/isekai_wait.h"
#include "Zend/zend_interfaces.h"
extern void pr_pg_probe_scope(unsigned scope);
extern void pr_mysqlnd_probe_scope(unsigned scope);
extern void pr_mysql_wait_scope(zend_fiber *owner);
extern int isekai_fiber_stack_arm(unsigned slot,zend_fiber_context *context);
extern int isekai_fiber_stack_prewarm(unsigned slot);
extern int isekai_fiber_stack_disarm(void);
extern int isekai_fiber_stack_idle(unsigned slot);
extern int isekai_fiber_stack_drain(uint64_t *hits);
static void sched_db_scope(unsigned scope){
    pr_pg_probe_scope(scope);
    pr_mysqlnd_probe_scope(scope);
}
static void sched_wait_scope(zend_fiber *owner){
    pr_mysql_wait_scope(owner);
    pr_isekai_wait_scope(owner);
}

enum { PROBE_SCHED_CAP=32 };
typedef struct { zval fiber; http_reply *out; int live; } probe_sched_slot;
static _Thread_local probe_sched_slot sched_slots[PROBE_SCHED_CAP];
static _Thread_local unsigned sched_width;
static _Thread_local int sched_reuse_stacks;

int tensei_scheduler_owner_init(unsigned owner,unsigned width){
    CHECK(width>=2&&width<=PROBE_SCHED_CAP&&!sched_width,"scheduler width");
    CHECK(tensei_owner_init(owner)==1,"scheduler root");
    const char *historic=getenv("TENSEKAI_PROBE_HISTORIC_SCHEDULER");
    CHECK(tracked_reset&&(product_snapshot_profile||tracked_verify||(historic&&!strcmp(historic,"1")))&&epoch_k==128&&!disposable&&!warm_diagnostic&&
          !phase_enabled&&!mm_census&&!mm_split&&!f0_profile&&!epoch_detail&&
          !literal_plan_len,"scheduler requires fully checked neutral K128");
    const char *ci=getenv("GITHUB_ACTIONS"),*stack_mode=getenv("TENSEKAI_CI_REUSE_FIBER_STACK");
    sched_reuse_stacks=product_snapshot_profile||(ci&&!strcmp(ci,"true")&&stack_mode&&!strcmp(stack_mode,"1"));
    sched_width=width;
    for(unsigned i=0;i<width;i++){
        ZVAL_UNDEF(&sched_slots[i].fiber);
        if(i){
            sched_db_scope(i+1);
            stage1_create_http_world(i);
        }
    }
    if(sched_reuse_stacks){
        for(unsigned i=0;i<width;i++){
            /* Reserve the same size Zend would allocate in start(), before
             * readiness. No PHP arguments or continuation have run. */
            CHECK(tensekai_tsrm_probe_select(i),"prewarm stack select");
            sched_db_scope(i+1);
            CHECK(zend_mm_get_heap()==worlds[i].heap&&!EG(current_execute_data)&&!EG(active_fiber),"prewarm stack owner boundary");
            CHECK(isekai_fiber_stack_prewarm(i)&&isekai_fiber_stack_idle(i),"prewarm guarded stack");
            CHECK(!EG(exception)&&tensekai_tsrm_probe_select(-1),"prewarm stack root");
        }
        fprintf(stderr,"TENSEKAI_PROBE_STACK_PREWARMED owner=%u slots=%u\n",owner,width);
    }
    sched_db_scope(0);
    fprintf(stderr,"TENSEKAI_PROBE_PREWARMED owner=%u worlds=%u preborn=%d\n",owner,width,!Z_ISUNDEF(worlds[0].standby_fiber));
    return 1;
}

int tensei_scheduler_canonical_negotiated(void){
    if(!stage1_canonical_available||!sched_width)return 0;
    for(unsigned i=0;i<sched_width;i++)if(!worlds[i].canonical_headers)return 0;
    return 1;
}
static void sched_select(unsigned id){
    CHECK(id<sched_width&&tensekai_tsrm_probe_select(id),"scheduler select");
    sched_db_scope(id+1);
    CHECK(zend_mm_get_heap()==worlds[id].heap&&SG(server_context)==&worlds[id].marker&&
          !EG(current_execute_data)&&!EG(active_fiber),"scheduler world boundary");
}
static void sched_root(void){
    CHECK(!EG(current_execute_data)&&!EG(active_fiber),"scheduler idle boundary");
    sched_db_scope(0);
    CHECK(tensekai_tsrm_probe_select(-1),"scheduler root");
}

/* Bounded buffered result; never hand PHP pointers to Rust or live headers to
 * ingress before restore. Malformed application output fails closed. */
static void sched_marshal(zval *retval,http_reply *out){
    CHECK(Z_TYPE_P(retval)==IS_ARRAY,"scheduler response array");
    zval *status=zend_hash_index_find(Z_ARRVAL_P(retval),0),
         *headers=zend_hash_index_find(Z_ARRVAL_P(retval),1),
         *body=zend_hash_index_find(Z_ARRVAL_P(retval),2);
    CHECK(status&&Z_TYPE_P(status)==IS_LONG&&Z_LVAL_P(status)>=100&&Z_LVAL_P(status)<=599&&
          headers&&Z_TYPE_P(headers)==IS_ARRAY&&body&&Z_TYPE_P(body)==IS_STRING&&
          Z_STRLEN_P(body)<=out->body_cap,"scheduler response bounds");
    out->status=(int)Z_LVAL_P(status);
    out->body_len=Z_STRLEN_P(body);out->header_len=0;
    memcpy(out->body,Z_STRVAL_P(body),out->body_len);
    zval *pair;
    ZEND_HASH_FOREACH_VAL(Z_ARRVAL_P(headers),pair){
        CHECK(Z_TYPE_P(pair)==IS_ARRAY,"scheduler header pair");
        zval *k=zend_hash_index_find(Z_ARRVAL_P(pair),0),
             *v=zend_hash_index_find(Z_ARRVAL_P(pair),1);
        CHECK(k&&v&&Z_TYPE_P(k)==IS_STRING&&Z_TYPE_P(v)==IS_STRING,"scheduler header types");
        size_t kl=Z_STRLEN_P(k),vl=Z_STRLEN_P(v);
        CHECK(kl<=65535&&vl<=65535&&4+kl+vl<=out->header_cap-out->header_len,"scheduler header bound");
        unsigned char *p=out->headers+out->header_len;
        p[0]=kl>>8;p[1]=kl;p[2]=vl>>8;p[3]=vl;
        memcpy(p+4,Z_STRVAL_P(k),kl);memcpy(p+4+kl,Z_STRVAL_P(v),vl);out->header_len+=4+kl+vl;
    }ZEND_HASH_FOREACH_END();
}
static int sched_step_complete(unsigned id,int allow_wait,int discard_reply,zval *result){
    probe_sched_slot *s=&sched_slots[id];
    zend_fiber *f=(zend_fiber *)Z_OBJ(s->fiber);
    if(f->context.status==ZEND_FIBER_STATUS_SUSPENDED){
        CHECK(allow_wait&&!EG(exception)&&Z_TYPE_P(result)==IS_LONG&&Z_LVAL_P(result)==1,
              "scheduler only accepts trusted native waits");
        zval_ptr_dtor(result);
        sched_root();
        return 1;
    }
    CHECK(f->context.status==ZEND_FIBER_STATUS_DEAD,"scheduler terminated fiber");
    if(Z_TYPE_P(result)!=IS_UNDEF)zval_ptr_dtor(result);
    /* Arbitrary retained exceptions/Fibers are still outside the qualified
     * buffered fixture contract. Do not clear and restore an unknown graph. */
    CHECK(!EG(exception),"scheduler uncaught application exception");
    /* A disconnected client cannot receive a reply. Still require a clean
     * Fiber unwind and run the same world restore and native lease checks. */
    if(!discard_reply)sched_marshal(&f->result,s->out);
    if(worlds[id].native_session_open)tensei_native_session_response(&worlds[id],s->out,!discard_reply);
    CHECK(GC_REFCOUNT(Z_OBJ(s->fiber))==1,"scheduler Fiber must not escape");
    zval_ptr_dtor(&s->fiber);ZVAL_UNDEF(&s->fiber);
    if(sched_reuse_stacks)CHECK(isekai_fiber_stack_idle(id),"scheduler native stack returned");
    s->out=NULL;s->live=0;
    tensei_logical_input_finish(&worlds[id]);
    restore_world(id);
    if(worlds[id].stream_context){worlds[id].stream_context=NULL;worlds[id].stream_started=false;worlds[id].stream_active=false;worlds[id].stream_failed=false;}
    if(!Z_ISUNDEF(worlds[id].standby_fiber)){
        zend_fiber *f=(zend_fiber *)Z_OBJ(worlds[id].standby_fiber);
        CHECK(f->context.status==ZEND_FIBER_STATUS_INIT&&!f->context.stack&&GC_REFCOUNT(Z_OBJ(worlds[id].standby_fiber))==1,"preborn restored boundary");
    }
    ++http_requests;
    sched_root();
    return 0;
}
static int tensei_scheduler_begin_impl(unsigned id,span method,span uri,span body,const http_header *headers,size_t n,
        const http_header *server,size_t server_n,http_reply *out){
    sched_select(id);probe_sched_slot *s=&sched_slots[id];
    CHECK(!s->live&&Z_ISUNDEF(s->fiber),"scheduler vacant slot");
    s->live=1;s->out=out;
    zval params[5],ignored,result;
    unsigned params_n=server?5:4;
    ZVAL_UNDEF(&ignored);ZVAL_UNDEF(&result);
    span_string(&params[0],method);span_string(&params[1],uri);span_string(&params[2],body);
    tensei_logical_input_begin(&worlds[id],&params[2],server,server_n);
    array_init_size(&params[3],n);
    for(size_t i=0;i<n;i++){
        zval pair,name,value;array_init_size(&pair,2);
        span_string(&name,headers[i].name);span_string(&value,headers[i].value);
        add_next_index_zval(&pair,&name);add_next_index_zval(&pair,&value);
        add_next_index_zval(&params[3],&pair);
    }
    if(server)tensei_server_metadata(&params[4],server,server_n);
    zend_first_try{
        if(!Z_ISUNDEF(worlds[id].standby_fiber)){
            /* Borrow the single baseline reference. Ordinary destruction
             * releases all live native state; the sealed image restores
             * the unstarted object (never a live continuation). */
            ZVAL_COPY_VALUE(&s->fiber,&worlds[id].standby_fiber);
            zend_fiber *f=(zend_fiber *)Z_OBJ(s->fiber);
            CHECK(f->context.status==ZEND_FIBER_STATUS_INIT&&!f->context.stack&&GC_REFCOUNT(Z_OBJ(s->fiber))==1,"preborn reuse boundary");
        }else{
            object_init_ex(&s->fiber,zend_ce_fiber);
            zend_call_method_with_1_params(Z_OBJ(s->fiber),zend_ce_fiber,NULL,"__construct",&ignored,&worlds[id].callable);
        }
        CHECK(!EG(exception),"scheduler Fiber constructor");
        zend_function *start=zend_hash_str_find_ptr(&zend_ce_fiber->function_table,"start",5);
        CHECK(start,"Fiber start method");
        sched_wait_scope((zend_fiber *)Z_OBJ(s->fiber));
        if(sched_reuse_stacks)
            CHECK(isekai_fiber_stack_arm(id,&((zend_fiber *)Z_OBJ(s->fiber))->context),"scheduler native stack arm");
        zend_call_known_instance_method(start,Z_OBJ(s->fiber),&result,params_n,params);
        if(sched_reuse_stacks)CHECK(isekai_fiber_stack_disarm(),"scheduler native stack arm consumed");
        sched_wait_scope(NULL);
    }zend_catch{CHECK(false,"scheduler bailout");}zend_end_try();
    if(!Z_ISUNDEF(ignored))zval_ptr_dtor(&ignored);
    for(unsigned i=0;i<params_n;i++)zval_ptr_dtor(&params[i]);
    return sched_step_complete(id,1,0,&result);
}
int tensei_scheduler_begin(unsigned id,span method,span uri,span body,const http_header *headers,size_t n,http_reply *out){
    return tensei_scheduler_begin_impl(id,method,uri,body,headers,n,NULL,0,out);
}
int tensei_scheduler_begin_meta(unsigned id,span method,span uri,span body,const http_header *headers,size_t n,
        const http_header *server,size_t server_n,http_reply *out){
    CHECK(stage1_registration_enabled&&server&&server_n,"registered metadata required");
    return tensei_scheduler_begin_impl(id,method,uri,body,headers,n,server,server_n,out);
}
int tensei_scheduler_begin_stream(unsigned id,span method,span uri,span body,const http_header *headers,size_t n,
        const http_header *server,size_t server_n,http_reply *out,void *stream){
    CHECK(product_snapshot_profile&&native_stream_enabled&&stream&&id<sched_width&&
          !worlds[id].stream_context&&!worlds[id].stream_active&&!worlds[id].stream_started,
          "declared stream requires vacant product world");
    worlds[id].stream_context=stream;
    return tensei_scheduler_begin_meta(id,method,uri,body,headers,n,server,server_n,out);
}
/* Pick the already-warm smallest captured arena for the idle fast path.
 * First world may include one-time OPcache compilation allocations; all
 * worlds remain available for concurrent Fiber scheduling and verified
 * independently. No new world, no cold request and no weakened restore. */
unsigned tensei_scheduler_preferred_idle_slot(void){
    CHECK(sched_width,"preferred idle slot requires initialized owner");
    unsigned best=0;
    if(product_snapshot_profile){
        for(unsigned i=1;i<sched_width;i++)
            if(worlds[i].image_len<worlds[best].image_len)best=i;
    }
    fprintf(stderr,"TENSEKAI_PREFERRED_IDLE_WORLD owner=%u slot=%u bytes=%zu original_slot0_bytes=%zu\n",
        owner_rank,best,worlds[best].image_len,worlds[0].image_len);
    return best;
}
/* Only an entirely idle owner may use the direct stack. Correct per-world
 * DB leases, cancellation, snapshot selection and restore are unchanged. */
static uint64_t tensei_scheduler_direct_impl(unsigned id,span method,span uri,span body,const http_header *headers,size_t n,
        const http_header *server,size_t server_n,http_reply *out,pr_wait_cancel_fn cancel,const void *context){
    CHECK(id<sched_width&&!sched_slots[id].live&&Z_ISUNDEF(sched_slots[id].fiber),"direct slot vacant");
    for(unsigned i=0;i<sched_width;i++)CHECK(!sched_slots[i].live,"direct owner idle");
    sched_db_scope(id+1);
    sched_wait_scope(NULL);
    pr_isekai_direct_begin(cancel,context);
    CHECK(tensei_http_request_impl(method,uri,body,headers,n,server,server_n,out,0,id)==1,"direct request");
    uint64_t wait=pr_isekai_direct_end();
    sched_db_scope(0);
    return wait;
}
uint64_t tensei_scheduler_direct(span method,span uri,span body,const http_header *headers,size_t n,
        http_reply *out,pr_wait_cancel_fn cancel,const void *context){
    return tensei_scheduler_direct_impl(0,method,uri,body,headers,n,NULL,0,out,cancel,context);
}
uint64_t tensei_scheduler_direct_meta(span method,span uri,span body,const http_header *headers,size_t n,
        const http_header *server,size_t server_n,http_reply *out,pr_wait_cancel_fn cancel,const void *context){
    CHECK(stage1_registration_enabled&&server&&server_n,"registered metadata required");
    return tensei_scheduler_direct_impl(0,method,uri,body,headers,n,server,server_n,out,cancel,context);
}
uint64_t tensei_scheduler_direct_meta_slot(unsigned id,span method,span uri,span body,const http_header *headers,size_t n,
        const http_header *server,size_t server_n,http_reply *out,pr_wait_cancel_fn cancel,const void *context){
    CHECK(product_snapshot_profile&&stage1_registration_enabled&&server&&server_n,"preferred slot requires production registered metadata");
    return tensei_scheduler_direct_impl(id,method,uri,body,headers,n,server,server_n,out,cancel,context);
}
/* -1: client disconnected; 0: I/O failed with a live client; 1: ready. */
int tensei_scheduler_resume(unsigned id,int readable){
    sched_select(id);probe_sched_slot *s=&sched_slots[id];
    CHECK(s->live,"scheduler live slot");
    if(readable==-1){worlds[id].native_session_cancelled=true;if(worlds[id].stream_context)worlds[id].stream_failed=true;}
    zend_fiber *fiber=(zend_fiber *)Z_OBJ(s->fiber);
    CHECK(fiber->context.status==ZEND_FIBER_STATUS_SUSPENDED&&fiber->caller==NULL&&!zend_fiber_switch_blocked(),"scheduler live Fiber");
    zval arg,result;ZVAL_BOOL(&arg,readable==1);ZVAL_UNDEF(&result);
    zend_first_try{
        /* On timeout/disconnect resume the trusted driver's original call
         * with false. Its existing unwind taints and discards the lease.
         * Do not enable a subsequent wait during the cancellation unwind. */
        if(readable==1)sched_wait_scope(fiber);
#if PHP_VERSION_ID >= 80400
        if(sched_reuse_stacks){
            /* Stock Zend API, same transfer/exception propagation as
             * Fiber::resume after checks above; no userland method frame. */
            zend_fiber_resume(fiber,&arg,&result);
        }else
#endif
        {
            /* PHP 8.1–8.3 expose only Fiber::resume, not the public C ABI.
             * Keep the stock transfer/exception semantics on these minors. */
            zend_call_method_with_1_params(Z_OBJ(s->fiber),zend_ce_fiber,NULL,"resume",&result,&arg);
        }
        sched_wait_scope(NULL);
    }zend_catch{CHECK(false,"scheduler resume bailout");}zend_end_try();
    return sched_step_complete(id,readable==1,readable==-1,&result);
}
void tensei_scheduler_owner_end(void){
    if(native_session_locks)fprintf(stderr,"TENSEKAI_NATIVE_SESSION_LOCKS owner=%u acquisitions=%llu contended=%llu waits=%llu failures=%llu\n",
        owner_rank,(unsigned long long)native_session_locks,(unsigned long long)native_session_contended,
        (unsigned long long)native_session_lock_waits,(unsigned long long)native_session_lock_failures);
    for(unsigned i=0;i<sched_width;i++){
        CHECK(!sched_slots[i].live&&Z_ISUNDEF(sched_slots[i].fiber),"scheduler drained");
        sched_db_scope(i+1);require_no_native_leases();
        CHECK(worlds[i].epoch_pos==worlds[i].restore_seq%epoch_k,"scheduler per-world K128 phase");
        fprintf(stderr,"TENSEKAI_PROBE_SCHEDULER_WORLD owner=%u slot=%u restores=%llu rearmed=%llu\n",
                owner_rank,i,(unsigned long long)worlds[i].restore_seq,(unsigned long long)(worlds[i].restore_seq/epoch_k));
    }
    sched_db_scope(0);
    if(sched_reuse_stacks){
        uint64_t hits=0;
        CHECK(isekai_fiber_stack_drain(&hits),"scheduler stack mappings drained");
        fprintf(stderr,"TENSEKAI_PROBE_STACK_REUSE owner=%u slots=%u hits=%llu\n",owner_rank,sched_width,(unsigned long long)hits);
    }
    destroy_worlds_range(sched_width,1);
    sched_width=0;
    tensei_owner_end();
}
