/* CI-only same-process Symfony HTTP proof. No Zend pointer escapes. */
#define main isekai_synthetic_main
#include "probe.c"
#undef main
#include "ext/json/php_json.h"
#include "ext/standard/basic_functions.h"
#include "main/php_output.h"
#include "main/php_memory_streams.h"
#include "main/php_streams.h"
#include "ext/standard/file.h"
#include "main/rfc1867.h"
#include "ext/session/php_session.h"
#include <limits.h>
#include <strings.h>
#include <openssl/sha.h>
#include <sys/stat.h>
#ifdef TENSEKAI_PRODUCT_PROBE
#include "../../native/isekai_wait.h"
#endif
typedef struct {const unsigned char *ptr;size_t len;} span;
typedef struct {span name,value;} http_header;
typedef struct {
    unsigned char *body,*headers;
    size_t body_cap,header_cap,body_len,header_len;
    int status;
} http_reply;
#ifdef TENSEKAI_PRODUCT_PROBE
#include "native_session.inc"
#include "native_stream.inc"
#endif
static _Thread_local uint64_t http_requests,http_dispatch,http_reset;
static _Thread_local uint64_t http_prepare,http_execute,http_marshal;
static _Thread_local uint64_t fault_samples,dispatch_minor,dispatch_major,reset_minor,reset_major;
static _Thread_local bool warm_diagnostic,disposable,verified_fixture_required,verified_fixture_ready;
static _Thread_local int diag_cost=-1;
static _Thread_local arena diag_shadow;
static _Thread_local unsigned char *diag_src,*diag_dst;
static _Thread_local size_t diag_bytes,diag_ranges;
static _Thread_local uint64_t diag_copy_ns,diag_scan_ns;
static _Thread_local const char *http_mode;
static _Thread_local uint64_t disposable_boot_ns,disposable_shutdown_ns;
static _Thread_local uint64_t php_handle_ns,php_terminate_ns,php_resets,php_detail_calls;
static _Thread_local bool f0_profile;
static _Thread_local uint64_t f0_ns[16],f0_count[16],f0_jobs;
typedef struct {uint64_t requests,dispatch_ns,reset_ns,samples,cpu_ns,minflt,majflt;} window_metrics;
static _Thread_local window_metrics windows[64];
typedef struct {
    uint64_t jobs,samples,verified,rearmed,gen_first,gen_last;
    uint64_t dispatch_ns,reset_ns,dispatch_cpu_ns,reset_cpu_ns,minflt,majflt;
    uint64_t dispatch_hist[24],reset_hist[24];
} phase_metrics;
static _Thread_local phase_metrics *phases;
static _Thread_local bool phase_enabled;
static _Thread_local uint64_t sample_seed;
static unsigned hist_bin(uint64_t ns){
    unsigned b=ns?63u-(unsigned)__builtin_clzll(ns):0;return b<23?b:23;
}
static uint64_t usage_ns(const struct rusage *a,const struct rusage *b){
    return (uint64_t)((b->ru_utime.tv_sec-a->ru_utime.tv_sec+b->ru_stime.tv_sec-a->ru_stime.tv_sec)*1000000LL+b->ru_utime.tv_usec-a->ru_utime.tv_usec+b->ru_stime.tv_usec-a->ru_stime.tv_usec)*1000;
}
static void disposable_start(zval *callable){
    SG(options)|=SAPI_OPTION_NO_CHDIR;
    SG(server_context)=&worlds[0].marker;
    SG(request_info).request_method="GET";
    SG(request_info).request_uri="/neutral";
    SG(request_info).argc=0;SG(request_info).argv=NULL;
    CHECK(php_request_startup()==SUCCESS,"disposable startup");
    SG(headers_sent)=1;SG(request_info).no_headers=1;
    eval_ok("require getenv('TENSEI_BOOTSTRAP');","disposable bootstrap");
    ZVAL_STRING(callable,"tensei_http_dispatch");
}
static void disposable_end(zval *callable){
    zval_ptr_dtor(callable);
    php_request_shutdown(NULL);
    SG(server_context)=NULL;
}
static void thread_usage(struct rusage *u){CHECK(getrusage(RUSAGE_THREAD,u)==0,"thread rusage");}
// Experimental data-only seed path. This payload is decoded as a literal
// value into the detached Zend heap, never interpreted as PHP source.
static char literal_plan[4096];
static size_t literal_plan_len;
static bool literal_digest_matches(const unsigned char *actual,const char *hex){
    const char digits[]="0123456789abcdef";
    if(!hex||strlen(hex)!=64)return false;
    for(size_t n=0;n<32;++n)
        if(hex[2*n]!=digits[actual[n]>>4]||hex[2*n+1]!=digits[actual[n]&15])return false;
    return true;
}
static void read_literal_plan(void){
    const char *raw=getenv("TENSEI_CI_NEUTRAL_PLAN_FD");
    literal_plan_len=0;
    const bool managed=getenv("TENSEI_CI_MANAGED_PLAN_FRAME")!=NULL;
    if(!raw){CHECK(!managed,"missing managed literal descriptor");return;}
    CHECK(getenv("TENSEI_REQUIRE_VERIFIED_FIXTURE")&&
          !strcmp(getenv("TENSEI_REQUIRE_VERIFIED_FIXTURE"),"1"),"literal plan requires verified fixture");
    CHECK(strlen(raw)>0&&strlen(raw)<=10&&strspn(raw,"0123456789")==strlen(raw),"invalid literal plan descriptor");
    const long n=strtol(raw,NULL,10);
    CHECK(n>=3&&n<=INT_MAX,"invalid literal plan descriptor");
    int fd=(int)n;
    struct stat st;
    const int required=F_SEAL_WRITE|F_SEAL_GROW|F_SEAL_SHRINK|F_SEAL_SEAL;
    const int seals=fcntl(fd,F_GET_SEALS);
    enum { header=74,trailer=SHA256_DIGEST_LENGTH };
    unsigned char wire[header+sizeof(literal_plan)+trailer];
    const size_t limit=managed?sizeof(wire):sizeof(literal_plan);
    CHECK(seals>=0&&(seals&required)==required&&fstat(fd,&st)==0&&S_ISREG(st.st_mode)&&
          st.st_size>0&&st.st_size<=(off_t)limit,"literal plan must be sealed and bounded");
    size_t total=0;
    while(total<(size_t)st.st_size){
        ssize_t got=pread(fd,wire+total,(size_t)st.st_size-total,(off_t)total);
        if(got<0&&errno==EINTR)continue;
        CHECK(got>0,"literal plan read failure");
        total+=(size_t)got;
    }
    CHECK(close(fd)==0,"literal plan close failure");
    unsetenv("TENSEI_CI_NEUTRAL_PLAN_FD");
    if(managed){
        CHECK(total>header+trailer&&memcmp(wire,"TNSPLAN1",8)==0,"invalid managed literal frame");
        const size_t payload=((size_t)wire[72]<<8)|wire[73];
        CHECK(payload==total-header-trailer&&payload<=sizeof(literal_plan),"invalid managed literal length");
        CHECK(literal_digest_matches(wire+8,getenv("TENSEI_FIXTURE_SCOPE"))&&
              literal_digest_matches(wire+40,getenv("TENSEI_FIXTURE_CODE")),"wrong managed literal scope or source");
        unsigned char hash[trailer];
        CHECK(SHA256(wire,total-trailer,hash)&&!memcmp(hash,wire+total-trailer,trailer),"invalid managed literal checksum");
        memcpy(literal_plan,wire+header,payload);
        literal_plan_len=payload;
        unsetenv("TENSEI_CI_MANAGED_PLAN_FRAME");
    }else{
        memcpy(literal_plan,wire,total);
        literal_plan_len=total;
    }
}
static bool literal_value(const zval *value,unsigned depth,unsigned *nodes){
    if(depth>6||++*nodes>128)return false;
    switch(Z_TYPE_P(value)){
        case IS_NULL: case IS_TRUE: case IS_FALSE: return true;
        case IS_LONG: return Z_LVAL_P(value)>=0&&Z_LVAL_P(value)<=999999999;
        case IS_STRING:
            if(Z_STRLEN_P(value)>256)return false;
            for(size_t i=0;i<Z_STRLEN_P(value);i++){
                unsigned char c=(unsigned char)Z_STRVAL_P(value)[i];
                if(c<32||c>126||c==39||c==92)return false;
            }
            return true;
        case IS_ARRAY:{
            if(!zend_array_is_list(Z_ARRVAL_P(value)))return false;
            zval *item;
            ZEND_HASH_FOREACH_VAL(Z_ARRVAL_P(value),item){
                if(!literal_value(item,depth+1,nodes))return false;
            }ZEND_HASH_FOREACH_END();
            return true;
        }
        default:return false;
    }
}
static void seed_literal_state(void){
    zval plan;
    ZVAL_UNDEF(&plan);
    CHECK(php_json_decode_ex(&plan,literal_plan,literal_plan_len,0,9)==SUCCESS&&Z_TYPE(plan)==IS_OBJECT,
          "invalid literal plan JSON");
    HashTable *fields=Z_OBJPROP(plan);
    zval *schema=zend_hash_str_find(fields,ZEND_STRL("schema"));
    zval *shape=zend_hash_str_find(fields,ZEND_STRL("shape"));
    zval *state=zend_hash_str_find(fields,ZEND_STRL("state"));
    unsigned nodes=0;
    CHECK(zend_hash_num_elements(fields)==3&&schema&&Z_TYPE_P(schema)==IS_LONG&&Z_LVAL_P(schema)==1&&
          shape&&Z_TYPE_P(shape)==IS_STRING&&
          (zend_string_equals_literal(Z_STR_P(shape),"combined-candidate")||zend_string_equals_literal(Z_STR_P(shape),"split-candidate"))&&
          state&&literal_value(state,0,&nodes),"unsupported neutral plan value");
    zval copy;
    ZVAL_COPY(&copy,state);
    CHECK(zend_hash_str_add_new(&EG(symbol_table),ZEND_STRL("tensekai_literal_seed"),&copy),"literal seed already defined");
    zval_ptr_dtor(&plan);
}
static const char literal_fixture_dispatch[]=
    "function tensei_http_dispatch(string $method,string $uri,string $body,array $headers):array{"
    "static $counter=0;$counter++;"
    "$old=$GLOBALS['tensekai_literal_seed'];$GLOBALS['tensekai_literal_seed']=['changed',$body];"
    "return [200,[['Content-Type','application/json']],json_encode([$body,$counter,$old],JSON_THROW_ON_ERROR)];}";
#ifdef TENSEKAI_PRODUCT_PROBE
extern void pr_mysqlnd_install(void);
extern void pr_mysqlnd_uninstall(void);
extern void pr_mysqlnd_probe_tracking_enable(void);
extern void pr_pg_probe_tracking_enable(void);
#endif
static char *embed_argv[]={"tensei-http",NULL};
#ifdef TENSEKAI_PRODUCT_PROBE
int tensei_configure_restore_verification(uint64_t interval,uint64_t step){
    if(!interval||step>interval)return 0;
    restore_verify_interval=interval;
    restore_verify_step=step;
    return 1;
}
#endif
static int tensei_global_init_impl(const char *ini){
#ifdef TENSEKAI_PRODUCT_PROBE
    if(!product_snapshot_profile){
#endif
    CHECK(getenv("GITHUB_ACTIONS")&&!strcmp(getenv("GITHUB_ACTIONS"),"true"),"CI only");
    read_literal_plan();
#ifdef TENSEKAI_PRODUCT_PROBE
    }
#endif
    CHECK(!literal_plan_len||!getenv("TENSEI_Z2_PRIME"),"literal plan forbids root priming");
#if defined(TENSEKAI_PRODUCT_PROBE) && PHP_VERSION_ID < 80500
    /* Before PHP 8.5, OPcache's DSO recognizes explicit web SAPI names.
       The embedded library defaults to "embed", not the real product
       SAPI. Use the same Tensekai name as the Classic bridge so legacy
       OPcache starts for the registered Isekai path as well. */
    php_embed_module.name="tensekai";
    php_embed_module.pretty_name="Tensekai embedded PHP";
#endif
    php_embed_module.php_ini_ignore_cwd=1;
    php_embed_module.php_ini_path_override=(char*)ini;
    if(php_embed_init(1,embed_argv)!=SUCCESS)return 0;
#ifdef TENSEKAI_PRODUCT_PROBE
    pr_mysqlnd_probe_tracking_enable();
    pr_pg_probe_tracking_enable();
    pr_mysqlnd_install();
#endif
#ifdef TENSEKAI_PRODUCT_PROBE
    if(!product_snapshot_profile&&getenv("TENSEI_Z2_PRIME")&&!strcmp(getenv("TENSEI_Z2_PRIME"),"1")){
#else
    if(getenv("TENSEI_Z2_PRIME")&&!strcmp(getenv("TENSEI_Z2_PRIME"),"1")){
#endif
        /* Compile only, never execute application bootstrap in the root. */
        eval_ok("foreach (['vendor/symfony/http-foundation/Request.php','vendor/symfony/http-foundation/Response.php','vendor/symfony/http-kernel/HttpKernel.php','vendor/symfony/http-kernel/Controller/ArgumentResolver.php','vendor/symfony/http-kernel/EventListener/RouterListener.php'] as $p) { if (!opcache_compile_file(getenv('TENSEI_APP').'/'.$p)) throw new Exception('prime failed'); } unset($p);","Z2 root compile prime");
        fprintf(stderr,"TENSEI_Z2_PRIME_OK\\n");
    }
    return 1;
}
int tensei_global_init(const char *ini){return tensei_global_init_impl(ini);}
#ifdef TENSEKAI_PRODUCT_PROBE
extern void pr_isekai_enable_product_fifo(void);
extern int pr_pg_enable_product_async_reset(void);
/* Called only by admitted Rust startup before owner creation. Not an env
 * override, and the path is the exact validated application entrypoint. */
static size_t tensei_logical_read_post(char *dst,size_t max);
int tensei_global_init_product(const char *ini,const char *bootstrap,int kage,int streaming){
    if(product_snapshot_profile||!bootstrap||bootstrap[0]!='/'||(kage<0||kage>2)||(streaming!=0&&streaming!=1))return 0;
    size_t n=strlen(bootstrap);if(!n||n>4096)return 0;
    unsigned char entry_digest[SHA256_DIGEST_LENGTH];
    if(!SHA256((const unsigned char*)bootstrap,n,entry_digest))return 0;
    static const char hex[]="0123456789abcdef";
    for(unsigned i=0;i<SHA256_DIGEST_LENGTH;i++){
        native_session_namespace[i*2]=hex[entry_digest[i]>>4];native_session_namespace[i*2+1]=hex[entry_digest[i]&15];
    }
    native_session_namespace[64]=0;
    product_bootstrap_eval=malloc(2*n+16);
    if(!product_bootstrap_eval)return 0;
    char *out=product_bootstrap_eval;
    memcpy(out,"require '",9);out+=9;
    for(size_t i=0;i<n;i++){
        unsigned char c=(unsigned char)bootstrap[i];
        if(c<32||c==127){free(product_bootstrap_eval);product_bootstrap_eval=NULL;return 0;}
        if(c=='\\'||c=='\'')*out++='\\';
        *out++=(char)c;
    }
    *out++='\'';*out++=';';*out=0;
    if(!pr_pg_enable_product_async_reset()){free(product_bootstrap_eval);product_bootstrap_eval=NULL;return 0;}
    shared_image_enabled=kage!=0;
    kage_plus_enabled=kage==2;
    product_snapshot_profile=true;
    php_embed_module.read_post=tensei_logical_read_post;
    native_stream_enabled=streaming!=0;
    if(native_stream_enabled){native_stream_original_write=php_embed_module.ub_write;CHECK(native_stream_original_write,"embed stream write callback");php_embed_module.ub_write=tensei_stream_ub_write;}
    pr_isekai_enable_product_fifo();
    return tensei_global_init_impl(ini);
}
#endif
void tensei_global_end(void){
#ifdef TENSEKAI_PRODUCT_PROBE
    pr_mysqlnd_uninstall();
    shared_image_shutdown();
#endif
    php_embed_shutdown();
#ifdef TENSEKAI_PRODUCT_PROBE
    free(product_bootstrap_eval);product_bootstrap_eval=NULL;
#endif
}

#ifdef TENSEKAI_PRODUCT_PROBE
/* Stage 1: native registration ONLY, retaining the original four-argument
 * dispatch, scheduler, PGO, DB and restore contracts. This remains restricted
 * to the already-authorized CI owner until full HTTP lifecycle qualification. */
#include "zend_closures.h"
#include "zend_API.h"
static _Thread_local arena *stage1_registration_target;
static _Thread_local bool stage1_registration_enabled;
static _Thread_local bool stage1_canonical_available;
ZEND_BEGIN_ARG_WITH_RETURN_TYPE_INFO_EX(arginfo_stage1_registration,0,0,_IS_BOOL,0)
ZEND_END_ARG_INFO()
ZEND_BEGIN_ARG_WITH_RETURN_TYPE_INFO_EX(arginfo_stage1_register,0,1,_IS_BOOL,0)
    ZEND_ARG_OBJ_INFO(0, callback, Closure, 0)
    ZEND_ARG_TYPE_INFO(0, canonicalHeaders, _IS_BOOL, 0)
ZEND_END_ARG_INFO()
/* Native callback boundary, invoked by the registered adapter before its
 * request globals are restored, while the original Fiber is still current.
 * A null return means there were no callbacks or native side effects. */
ZEND_BEGIN_ARG_WITH_RETURN_TYPE_INFO_EX(arginfo_snapshot_shutdown,0,0,IS_STRING,1)
ZEND_END_ARG_INFO()
static int logical_shutdown_entry(zval *value){
    php_shutdown_function_entry *entry=Z_PTR_P(value);
    tensekai_shutdown_call(entry);
    return EG(exception)?ZEND_HASH_APPLY_STOP:ZEND_HASH_APPLY_KEEP;
}
PHP_FUNCTION(tensekai_snapshot_finalize_shutdown){
    ZEND_PARSE_PARAMETERS_NONE();
    if(!product_snapshot_profile||(!BG(user_shutdown_function_names)&&SG(request_info).no_headers))RETURN_NULL();
    arena *a=NULL;
    for(unsigned id=0;id<PROBE_WORLDS;id++)if(SG(server_context)==&worlds[id].marker){a=&worlds[id];break;}
    if(!a||!a->logical_active||a->shutdown_finalized||zend_mm_get_heap()!=a->heap){
        zend_throw_error(NULL,"Native logical shutdown is outside the request boundary");RETURN_THROWS();
    }
    a->shutdown_finalized=true;
    if(!BG(user_shutdown_function_names)){
        tensei_native_session_finalize(a);
        RETURN_NULL();
    }
    int level=php_output_get_level();
    CHECK(php_output_start_default()==SUCCESS,"logical shutdown output buffer");
    zend_hash_apply(BG(user_shutdown_function_names),logical_shutdown_entry);
    CHECK(!EG(exception),"logical shutdown callback exception");
    php_free_shutdown_functions();
    CHECK(!EG(exception)&&!BG(user_shutdown_function_names),"logical shutdown table drained");
    CHECK(php_output_get_level()==level+1,"logical shutdown output boundary");
    zval contents;ZVAL_UNDEF(&contents);
    CHECK(php_output_get_contents(&contents)==SUCCESS&&Z_TYPE(contents)==IS_STRING,"logical shutdown output");
    CHECK(php_output_discard()==SUCCESS&&php_output_get_level()==level,"logical shutdown buffer discarded");
    tensei_native_session_finalize(a);
    RETURN_ZVAL(&contents,0,0);
}
PHP_FUNCTION(tensekai_snapshot_registration){
    ZEND_PARSE_PARAMETERS_NONE();
    arena *a=stage1_registration_target;
    RETURN_BOOL(a&&zend_mm_get_heap()==a->heap&&Z_ISUNDEF(a->callable));
}
PHP_FUNCTION(tensekai_snapshot_canonical_metadata){
    ZEND_PARSE_PARAMETERS_NONE();
    arena *a=stage1_registration_target;
    RETURN_BOOL(stage1_canonical_available&&a&&zend_mm_get_heap()==a->heap&&Z_ISUNDEF(a->callable));
}
PHP_FUNCTION(tensekai_snapshot_register){
    zval *callback;bool canonical=false;
    ZEND_PARSE_PARAMETERS_START(1,2)
        Z_PARAM_OBJECT_OF_CLASS(callback,zend_ce_closure)
        Z_PARAM_OPTIONAL
        Z_PARAM_BOOL(canonical)
    ZEND_PARSE_PARAMETERS_END();
    arena *a=stage1_registration_target;
    if(!a||zend_mm_get_heap()!=a->heap||SG(server_context)!=&a->marker||!Z_ISUNDEF(a->callable)){
        zend_throw_error(NULL,"Snapshot registration is closed");
        RETURN_THROWS();
    }
    if(canonical&&!stage1_canonical_available){zend_throw_error(NULL,"Canonical metadata ABI unavailable");RETURN_THROWS();}
    a->canonical_headers=canonical;
    ZVAL_COPY(&a->callable,callback);
    stage1_registration_target=NULL;
    RETURN_TRUE;
}
static const zend_function_entry stage1_registration_functions[]={
    PHP_FE(tensekai_snapshot_registration,arginfo_stage1_registration)
    PHP_FE(tensekai_snapshot_canonical_metadata,arginfo_stage1_registration)
    PHP_FE(tensekai_snapshot_register,arginfo_stage1_register)
    PHP_FE(tensekai_snapshot_finalize_shutdown,arginfo_snapshot_shutdown)
    PHP_FE(tensekai_snapshot_stream_requested,arginfo_stream_requested)
    PHP_FE(tensekai_snapshot_stream_start,arginfo_stream_start)
    PHP_FE(tensekai_snapshot_stream_write,arginfo_stream_write)
    PHP_FE(tensekai_snapshot_stream_end,arginfo_stream_end)
    PHP_FE_END
};
/* The optimizer inspects internal_function->module for function_exists and
 * is_callable. Give request-local functions a durable TEMPORARY module
 * descriptor, not a persistent module (which would allow unsafe folding
 * across worlds or into Classic). Do not register process-global functions. */
static zend_module_entry stage1_registration_module={
    .size=sizeof(zend_module_entry),
    .zend_api=ZEND_MODULE_API_NO,
    .zend_debug=ZEND_DEBUG,
    .zts=USING_ZTS,
    .name="tensekai_snapshot_qualification",
    .type=MODULE_TEMPORARY,
    .module_started=1,
    .build_id=ZEND_MODULE_BUILD_ID,
};
static void stage1_registration_seed(void){
    CHECK(stage1_registration_enabled&&!stage1_registration_target,"registration outside bootstrap");
    int *marker=SG(server_context);
    CHECK(marker&&*marker>=0&&*marker<PROBE_WORLDS,"registration world");
    arena *a=&worlds[*marker];
    CHECK(marker==&a->marker&&zend_mm_get_heap()==a->heap&&Z_ISUNDEF(a->callable),"registration owner");
    stage1_registration_target=a;
    zend_module_entry *prior=EG(current_module);
    EG(current_module)=&stage1_registration_module;
    zend_result registered=zend_register_functions(NULL,stage1_registration_functions,CG(function_table),MODULE_TEMPORARY);
    EG(current_module)=prior;
    CHECK(registered==SUCCESS,"native registration functions");
    for(const zend_function_entry *entry=stage1_registration_functions;entry->fname;entry++){
        zend_function *f=zend_hash_str_find_ptr(CG(function_table),entry->fname,strlen(entry->fname));
        CHECK(f&&f->type==ZEND_INTERNAL_FUNCTION&&f->internal_function.module==&stage1_registration_module,"registration module ownership");
    }
}
static void stage1_create_http_world(int id){
    if(stage1_registration_enabled){
        create_with_seed(id,product_snapshot_profile?product_bootstrap_eval:"require getenv('TENSEI_BOOTSTRAP');",NULL,stage1_registration_seed);
        CHECK(!stage1_registration_target,"registration not closed");
        fprintf(stderr,"TENSEKAI_STAGE1_REGISTERED owner=%u world=%d\n",owner_rank,id);
    }else create_with_boot(id,"require getenv('TENSEI_BOOTSTRAP');","tensei_http_dispatch");
}
#endif

int tensei_owner_init(uint32_t owner){
    owner_rank=owner;
    f0_profile=getenv("TENSEI_F0")&&!strcmp(getenv("TENSEI_F0"),"1");
    phase_enabled=!(getenv("TENSEI_PHASE_TELEMETRY")&&!strcmp(getenv("TENSEI_PHASE_TELEMETRY"),"0"));
#ifdef TENSEKAI_PRODUCT_PROBE
    if(product_snapshot_profile){f0_profile=false;phase_enabled=false;}
#endif
    sample_seed=mix64(UINT64_C(0x20261215)^owner);
    (void)ts_resource(0);
#ifdef TENSEKAI_PRODUCT_PROBE
    const char *mode=product_snapshot_profile?"tracked":getenv("TENSEI_RESET_MODE");
#else
    const char *mode=getenv("TENSEI_RESET_MODE");
#endif
    http_mode=mode?mode:"cow";
    disposable=mode&&!strcmp(mode,"disposable");
    block_reset=mode&&!strcmp(mode,"resident-block");
    bulk_reset=mode&&!strcmp(mode,"resident-bulk");
    light_verify=(block_reset||bulk_reset)&&getenv("TENSEI_GATE_ONLY")&&!strcmp(getenv("TENSEI_GATE_ONLY"),"1");
    tracked_reset=mode&&(!strcmp(mode,"tracked")||!strcmp(mode,"tracked-verified"));
    tracked_verify=mode&&!strcmp(mode,"tracked-verified");
#ifdef TENSEKAI_PRODUCT_PROBE
    const char *require_verified=product_snapshot_profile?NULL:getenv("TENSEI_REQUIRE_VERIFIED_FIXTURE");
#else
    const char *require_verified=getenv("TENSEI_REQUIRE_VERIFIED_FIXTURE");
#endif
    CHECK(!require_verified||!strcmp(require_verified,"1"),"invalid verified fixture setting");
    verified_fixture_required=require_verified!=NULL;
    verified_fixture_ready=false;
    epoch_config();
    /* Reject unsupported modes before any application bootstrap. This
     * integration gate is CI-only, not a user-facing activation flag. */
    if(verified_fixture_required)
        CHECK(tracked_verify&&epoch_k,"verified fixture requires tracked-verified epoch");
    if(phase_enabled&&epoch_k){phases=calloc(64*epoch_k,sizeof(*phases));CHECK(phases,"phase telemetry allocation");}
    resident_reset=tracked_reset||block_reset||bulk_reset||(mode&&!strcmp(mode,"resident"));
    warm_diagnostic=mode&&!strcmp(mode,"warm-diagnostic");
#ifdef TENSEKAI_PRODUCT_PROBE
    const char *diag=product_snapshot_profile?NULL:getenv("TENSEI_DIAG_COST");
#else
    const char *diag=getenv("TENSEI_DIAG_COST");
#endif
    if(diag){
        CHECK(warm_diagnostic&&(!strcmp(diag,"0")||!strcmp(diag,"1")||!strcmp(diag,"2")||!strcmp(diag,"3")),"diagnostic only");
        CHECK(getenv("TENSEI_NEUTRAL_CORPUS")&&!strcmp(getenv("TENSEI_NEUTRAL_CORPUS"),"1"),"diagnostic neutral only");
        diag_cost=atoi(diag);resident_reset=true; // same anonymous arena layout as T
    }
    CHECK(!mode||resident_reset||warm_diagnostic||disposable||!strcmp(mode,"cow"),"reset mode");
#ifdef TENSEKAI_PRODUCT_PROBE
    const char *stage1=product_snapshot_profile?NULL:getenv("TENSEI_REGISTERED_ADAPTER");
    stage1_registration_enabled=product_snapshot_profile||stage1!=NULL;
    const char *canonical=getenv("TENSEI_REGISTERED_METADATA");
    stage1_canonical_available=product_snapshot_profile||(stage1_registration_enabled&&canonical&&!strcmp(canonical,"1"));
    CHECK(!stage1||(strcmp(stage1,"1")==0&&getenv("GITHUB_ACTIONS")&&strcmp(getenv("GITHUB_ACTIONS"),"true")==0&&tracked_reset&&epoch_k==128&&!disposable&&!warm_diagnostic&&!literal_plan_len),"native registration qualification only");
#endif
    if(disposable){
        // Warm compiled code and native engine before opening HTTP. The
        // application instance is discarded, never handed to a real request.
        zval callable;disposable_start(&callable);disposable_end(&callable);
    }else{
        SG(options)|=SAPI_OPTION_NO_CHDIR;
        CHECK(php_request_startup()==SUCCESS,"HTTP owner root startup");
        if(literal_plan_len){
            create_with_seed(0,literal_fixture_dispatch,"tensei_http_dispatch",seed_literal_state);
            fprintf(stderr,"TENSEI_LITERAL_STATE_SEEDED owner=%u\n",owner);
        }else{
#ifdef TENSEKAI_PRODUCT_PROBE
            stage1_create_http_world(0);
#else
            create_with_boot(0,"require getenv('TENSEI_BOOTSTRAP');","tensei_http_dispatch");
#endif
        }
    }
    if(verified_fixture_required){
        const arena *a=&worlds[0];
        const int required=F_SEAL_WRITE|F_SEAL_GROW|F_SEAL_SHRINK|F_SEAL_SEAL;
        const int seals=fcntl(a->fd,F_GET_SEALS);
        CHECK(seals>=0&&(seals&required)==required&&a->resident_image&&a->image_len&&
              a->tsrm_image&&a->gc_image&&a->uffd>=0&&a->pagemap>=0&&
              a->epoch_seen&&a->epoch_now&&a->epoch_words,"verified fixture snapshot not ready");
        verified_fixture_ready=true;
        fprintf(stderr,"TENSEI_VERIFIED_FIXTURE_READY owner=%u\n",owner);
    }
    if(diag_cost>=0){
        arena *a=&worlds[0];
        size_t pages=a->baseline>ALIGN?70:39;
        diag_ranges=a->baseline>ALIGN?39:12;
        diag_bytes=pages*4096+isekai_tsrm_image_size(a->tsrm_image)+(a->map_static_size+a->map_last)*sizeof(void*);
        for(int i=0;i<3;i++)diag_bytes+=a->native_tables[i].length;
        if(diag_cost&1){
            diag_src=malloc(diag_bytes);diag_dst=malloc(diag_bytes);
            CHECK(diag_src&&diag_dst,"foreign diagnostic buffers");
            memset(diag_src,0x5b,diag_bytes);memset(diag_dst,0x3c,diag_bytes);
        }
        if(diag_cost&2){
            reserve(&diag_shadow);diag_shadow.baseline=a->baseline;
            tracked_setup(&diag_shadow);
            size_t total=diag_shadow.dirty_capacity;
            for(size_t i=0;i<diag_ranges;i++)for(size_t j=0;j<pages/diag_ranges+(i<pages%diag_ranges);j++){
                volatile unsigned char *q=diag_shadow.base+(i*total/diag_ranges+j)*4096;*q^=0x5a;
            }
            CHECK(tracked_scan(&diag_shadow)==diag_ranges,"diagnostic stable ranges");
        }
    }
    disposable_boot_ns=disposable_shutdown_ns=0;
    http_requests=http_dispatch=http_reset=http_prepare=http_execute=http_marshal=0;
    fault_samples=dispatch_minor=dispatch_major=reset_minor=reset_major=resident_compared=resident_copied=0;
    return 1;
}
/* Read only on the owner thread, after initialization and verification.
 * A true result is scoped to this CI fixture, never a production ticket. */
int tensei_owner_verified_fixture_ready(void){
    return verified_fixture_required&&verified_fixture_ready;
}
static void span_string(zval *z,span s){ZVAL_STRINGL(z,(const char*)s.ptr,s.len);}
/* Stage 2: pass canonical ingress metadata as a distinct value.
 * Copy in the selected world; no borrowed Rust pointer survives a Fiber start. */
static void tensei_server_metadata(zval *out,const http_header *server,size_t n){
    CHECK(server&&n&&n<=1024,"metadata field bound");
    array_init_size(out,n);
    for(size_t i=0;i<n;i++){
        zval value;span_string(&value,server[i].value);
        zend_hash_str_update(Z_ARRVAL_P(out),(const char *)server[i].name.ptr,server[i].name.len,&value);
    }
}
#ifdef TENSEKAI_PRODUCT_PROBE
/* The already-owned parameter zend_string is the read-only backing buffer.
 * Never retain the Rust span beyond admission. A Fiber keeps SAPI state in
 * its detached TSRM world. The logical request must close the SAPI backing
 * stream and may not escape any new native resource into the next world. */
static size_t tensei_logical_read_post(char *dst,size_t max){
    if(!product_snapshot_profile||!SG(server_context))return 0;
    arena *a=NULL;
    for(unsigned id=0;id<PROBE_WORLDS;id++)if(SG(server_context)==&worlds[id].marker){a=&worlds[id];break;}
    if(!a)return 0;
    if(!a->logical_post_body)return 0;
    size_t n=ZSTR_LEN(a->logical_post_body);
    CHECK(a->logical_post_offset<=n,"multipart body offset");
    size_t take=n-a->logical_post_offset;if(take>max)take=max;
    if(take)memcpy(dst,ZSTR_VAL(a->logical_post_body)+a->logical_post_offset,take);
    a->logical_post_offset+=take;
    return take;
}
static void tensei_logical_input_begin(arena *a,zval *body,const http_header *server,size_t server_n){
    if(!product_snapshot_profile)return;
    CHECK(!SG(request_info).request_body&&!a->logical_post_body&&!a->logical_content_type&&!a->logical_active,"logical input starts neutral");
    a->logical_active=true;a->shutdown_finalized=false;
    a->native_session_cancelled=false;
    if(!Z_STRLEN_P(body))return;
    const span *type=NULL;
    for(size_t i=0;i<server_n;i++)if(server[i].name.len==12&&!memcmp(server[i].name.ptr,"CONTENT_TYPE",12)){type=&server[i].value;break;}
    SG(request_info).content_length=(zend_long)Z_STRLEN_P(body);
    if(type&&type->len){
        a->logical_content_type=zend_string_init((const char *)type->ptr,type->len,0);
        SG(request_info).content_type=ZSTR_VAL(a->logical_content_type);
    }
    /* Native RFC1867 pulls bytes through SAPI read_post, not php://input.
     * Only this declared media type uses the callback. Neutral/raw
     * requests keep the existing read-only memory stream fast lane. */
    const char *prefix="multipart/form-data";
    const size_t prefix_len=sizeof("multipart/form-data")-1;
    if(type&&type->len>=prefix_len&&!strncasecmp((const char*)type->ptr,prefix,prefix_len)
       &&(type->len==prefix_len||type->ptr[prefix_len]==';'||type->ptr[prefix_len]==' ')){
        a->logical_post_body=zend_string_copy(Z_STR_P(body));
        a->logical_post_offset=0;
        SG(post_read)=0;SG(read_post_bytes)=0;
        PS(rfc1867_enabled)=false;
    }else{
        SG(post_read)=1;SG(read_post_bytes)=Z_STRLEN_P(body);
        php_stream *buffer=php_stream_memory_open(TEMP_STREAM_READONLY,Z_STR_P(body));
        CHECK(buffer,"logical input backing");
        SG(request_info).request_body=buffer;
    }
}
static void tensei_logical_input_finish(arena *a){
    if(!product_snapshot_profile)return;
    CHECK(a->logical_active&&!BG(user_shutdown_function_names)&&!a->native_session_open&&!a->stream_active,"logical shutdown callbacks, session and stream must finish before restore");
    a->logical_active=false;a->shutdown_finalized=false;
    php_stream *body=SG(request_info).request_body;
    if(EG(regular_list).nNextFreeElement!=a->regular_resource_floor){
        // file_put_contents/fopen can lazily allocate the default PHP stream
        // context even when they immediately close their stream. Only retire
        // an empty, uniquely owned, newly registered context. A live stream,
        // user-held context, configured options or notifier remain a
        // fail-closed resource until their lifecycle is separately qualified.
        php_stream_context *ctx=FG(default_context);
        if(ctx&&ctx->res&&ctx->res->handle>=a->regular_resource_floor&&
           ctx->res->type==php_le_stream_context()&&ctx->res->ptr==ctx&&
           GC_REFCOUNT(ctx->res)==1&&!ctx->notifier&&
           Z_TYPE(ctx->options)==IS_ARRAY&&zend_hash_num_elements(Z_ARRVAL(ctx->options))==0){
            zend_resource *resource=ctx->res;
            zval *registered=zend_hash_index_find(&EG(regular_list),resource->handle);
            CHECK(registered&&Z_TYPE_P(registered)==IS_RESOURCE&&Z_RES_P(registered)==resource,"default context registration");
            FG(default_context)=NULL;
            CHECK(zend_list_delete(resource)==SUCCESS,"logical default context retire");
        }
        zend_ulong index;zval *z;
        ZEND_HASH_FOREACH_NUM_KEY_VAL(&EG(regular_list),index,z){
            if(index<(zend_ulong)a->regular_resource_floor||Z_TYPE_P(z)!=IS_RESOURCE)continue;
            zend_resource *r=Z_RES_P(z);
            if(r->type<0)continue;
            if(body&&r->type==php_file_le_stream()){
                php_stream *stream=(php_stream*)r->ptr;
                if(stream&&(stream==body||stream->enclosing_stream==body))continue;
            }
            /* Unknown native resources must never be silently lost by
             * byte rollback. Fail this isolated app, not a second dispatch. */
            fprintf(stderr,"TENSEKAI_NATIVE_RESOURCE_RETAINED type=%d name=%s\n",r->type,zend_rsrc_list_get_rsrc_type(r)?zend_rsrc_list_get_rsrc_type(r):"unknown");
            CHECK(false,"logical request retained native resource");
        }ZEND_HASH_FOREACH_END();
    }
    if(body){SG(request_info).request_body=NULL;php_stream_close(body);}
    if(SG(rfc1867_uploaded_files))destroy_uploaded_files_hash();
    if(SG(request_info).content_type_dup){efree(SG(request_info).content_type_dup);SG(request_info).content_type_dup=NULL;}
    if(a->logical_post_body){zend_string_release(a->logical_post_body);a->logical_post_body=NULL;a->logical_post_offset=0;}
    if(a->logical_content_type){SG(request_info).content_type=NULL;zend_string_release(a->logical_content_type);a->logical_content_type=NULL;}
}
#endif
static int tensei_http_request_impl(span method,span uri,span body,const http_header *headers,size_t n,
        const http_header *server,size_t server_n,http_reply *out,uint32_t window,unsigned world){
    CHECK(!verified_fixture_required||verified_fixture_ready,"verified fixture not admitted");
    CHECK(window<64&&world<PROBE_WORLDS&&(!disposable||world==0),"window/world bounds");window_metrics *wm=&windows[window];
    arena *a=&worlds[world];
    zval fresh_callable;
    zval *callable=&a->callable;
    if(disposable){
        uint64_t t=ns();
        disposable_start(&fresh_callable);callable=&fresh_callable;
        disposable_boot_ns+=ns()-t;
    }else{
        CHECK(tensekai_tsrm_probe_select(world),"HTTP select");
        CHECK(zend_mm_get_heap()==a->heap&&SG(server_context)==&a->marker,"HTTP world identity");
    }
    bool trace=http_requests<4||(phase_enabled&&uri.len>=11&&!memcmp(uri.ptr,"/__sandbox/",11));
    if(trace)fprintf(stderr,"TENSEI_HTTP_DISPATCH_BEGIN thread=%lu seq=%llu uri=%.*s map_last=%zu map_size=%zu\n",(unsigned long)pthread_self(),(unsigned long long)http_requests,(int)uri.len,uri.ptr,CG(map_ptr_last),CG(map_ptr_size));
    unsigned pre_phase=a->epoch_pos;
    uint64_t pre_generation=a->epoch_generation;
    phase_metrics *pm=phases?&phases[window*epoch_k+pre_phase]:NULL;
    // Independent reproducible positions per block; additionally oversample
    // the first/last phase. The analyzer weights by actual phase populations.
    bool edge=epoch_k&&(pre_phase==0||pre_phase+1==epoch_k);
    bool sample=phase_enabled&&(block_pick(http_requests,sample_seed,6)||
        (edge&&(mix64(sample_seed^UINT64_C(0xc5f99)^http_requests)&7)==0));
    if(pm){if(!pm->jobs)pm->gen_first=pre_generation;pm->gen_last=pre_generation;++pm->jobs;}
    struct rusage before,after_dispatch,after_reset;
    if(sample)thread_usage(&before);
    uint64_t start=ns();
    mm_begin(a);
    zval params[5],retval;
    unsigned params_n=server?5:4;
    span_string(&params[0],method);span_string(&params[1],uri);span_string(&params[2],body);
#ifdef TENSEKAI_PRODUCT_PROBE
    tensei_logical_input_begin(a,&params[2],server,server_n);
#endif
    array_init_size(&params[3],n);
    for(size_t i=0;i<n;i++){
        zval pair,name,value;
        array_init_size(&pair,2);span_string(&name,headers[i].name);span_string(&value,headers[i].value);
        add_next_index_zval(&pair,&name);add_next_index_zval(&pair,&value);
        add_next_index_zval(&params[3],&pair);
    }
    if(server)tensei_server_metadata(&params[4],server,server_n);
    uint64_t execute_start=ns();
    http_prepare+=execute_start-start;
    ZVAL_UNDEF(&retval);volatile int ok=0;
    zend_first_try{
        ok=call_user_function(EG(function_table),NULL,callable,&retval,params_n,params)==SUCCESS&&!EG(exception);
    }zend_catch{ok=0;}zend_end_try();
    if(!ok&&EG(exception)){
        zend_object *ex=EG(exception);zval rv;
        zval *msg=zend_read_property(ex->ce,ex,"message",sizeof("message")-1,1,&rv);
        fprintf(stderr,"TENSEI_HTTP_EXCEPTION class=%s message=%s\n",ZSTR_VAL(ex->ce->name),msg&&Z_TYPE_P(msg)==IS_STRING?Z_STRVAL_P(msg):"unknown");
    }
    bool discard_reply=false;
#ifdef TENSEKAI_PRODUCT_PROBE
    discard_reply=pr_isekai_direct_cancelled();
#endif
    CHECK(ok&&(discard_reply||Z_TYPE(retval)==IS_ARRAY),"HTTP dispatch");
    uint64_t marshal_start=ns();
    http_execute+=marshal_start-execute_start;
    if(trace)fprintf(stderr,"TENSEI_HTTP_DISPATCH_OK thread=%lu seq=%llu\n",(unsigned long)pthread_self(),(unsigned long long)http_requests);
    if(!discard_reply){
    zval *status=zend_hash_index_find(Z_ARRVAL(retval),0),*h=zend_hash_index_find(Z_ARRVAL(retval),1),*b=zend_hash_index_find(Z_ARRVAL(retval),2);
    CHECK(status&&Z_TYPE_P(status)==IS_LONG&&Z_LVAL_P(status)>=100&&Z_LVAL_P(status)<=599&&h&&Z_TYPE_P(h)==IS_ARRAY&&b&&Z_TYPE_P(b)==IS_STRING,"response shape");
    CHECK(Z_STRLEN_P(b)<=out->body_cap,"response body bound");
    if(epoch_detail){
        zval *metrics=zend_hash_index_find(Z_ARRVAL(retval),3);
        CHECK(metrics&&Z_TYPE_P(metrics)==IS_ARRAY,"PHP detail metrics");
        zval *a0=zend_hash_index_find(Z_ARRVAL_P(metrics),0),*a1=zend_hash_index_find(Z_ARRVAL_P(metrics),1),*a2=zend_hash_index_find(Z_ARRVAL_P(metrics),2);
        CHECK(a0&&a1&&a2&&Z_TYPE_P(a0)==IS_LONG&&Z_TYPE_P(a1)==IS_LONG&&Z_TYPE_P(a2)==IS_LONG,"PHP detail shape");
        php_handle_ns+=Z_LVAL_P(a0);php_terminate_ns+=Z_LVAL_P(a1);php_resets+=Z_LVAL_P(a2);++php_detail_calls;
    }
    if(f0_profile){
        zval *m=zend_hash_index_find(Z_ARRVAL(retval),4);
        CHECK(m&&Z_TYPE_P(m)==IS_ARRAY&&zend_hash_num_elements(Z_ARRVAL_P(m))==32,"F0 metric array");
        for(unsigned i=0;i<32;i++){
            zval *v=zend_hash_index_find(Z_ARRVAL_P(m),i);
            CHECK(v&&Z_TYPE_P(v)==IS_LONG&&Z_LVAL_P(v)>=0,"F0 metric value");
            if(i<16)f0_ns[i]+=Z_LVAL_P(v);else f0_count[i-16]+=Z_LVAL_P(v);
        }
        ++f0_jobs;
    }
    out->status=(int)Z_LVAL_P(status);out->body_len=Z_STRLEN_P(b);out->header_len=0;
    memcpy(out->body,Z_STRVAL_P(b),out->body_len);
    zval *pair;
    ZEND_HASH_FOREACH_VAL(Z_ARRVAL_P(h),pair){
        CHECK(Z_TYPE_P(pair)==IS_ARRAY,"response header pair");
        zval *k=zend_hash_index_find(Z_ARRVAL_P(pair),0),*v=zend_hash_index_find(Z_ARRVAL_P(pair),1);
        CHECK(k&&v&&Z_TYPE_P(k)==IS_STRING&&Z_TYPE_P(v)==IS_STRING,"response header strings");
        size_t kl=Z_STRLEN_P(k),vl=Z_STRLEN_P(v);
        CHECK(kl<=65535&&vl<=65535&&4+kl+vl<=out->header_cap-out->header_len,"response headers bound");
        unsigned char *p=out->headers+out->header_len;
        p[0]=(unsigned char)(kl>>8);p[1]=(unsigned char)kl;p[2]=(unsigned char)(vl>>8);p[3]=(unsigned char)vl;
        memcpy(p+4,Z_STRVAL_P(k),kl);memcpy(p+4+kl,Z_STRVAL_P(v),vl);out->header_len+=4+kl+vl;
    }ZEND_HASH_FOREACH_END();
    }
#ifdef TENSEKAI_PRODUCT_PROBE
    if(a->native_session_open)tensei_native_session_response(a,out,!discard_reply);
#endif
    if(!Z_ISUNDEF(retval))zval_ptr_dtor(&retval);
    for(unsigned i=0;i<params_n;i++)zval_ptr_dtor(&params[i]);
#ifdef TENSEKAI_PRODUCT_PROBE
    tensei_logical_input_finish(a);
#endif
    mm_end(a);
    uint64_t dispatch_end=ns();
    http_marshal+=dispatch_end-marshal_start;
    uint64_t dispatch_elapsed=dispatch_end-start;
    http_dispatch+=dispatch_elapsed;wm->dispatch_ns+=dispatch_elapsed;
    if(sample)thread_usage(&after_dispatch);
    start=ns();
    restore_sample=sample;
    if(disposable){
        disposable_end(&fresh_callable);
        disposable_shutdown_ns+=ns()-start;
    }else if(!warm_diagnostic)restore_world(world);
    else if(diag_cost>=0){
        if(diag_cost&1){
            uint64_t t=ns();memcpy(diag_dst,diag_src,diag_bytes);
            // External buffer is not part of any Zend arena.
            __asm__ __volatile__("" : : "r"(diag_dst) : "memory");
            diag_copy_ns+=ns()-t;
        }
        if(diag_cost&2){
            uint64_t t=ns();CHECK(tracked_scan(&diag_shadow)==diag_ranges,"diagnostic twin scan");
            diag_scan_ns+=ns()-t;
        }
    }
    restore_sample=false;
    uint64_t reset_elapsed=ns()-start;http_reset+=reset_elapsed;wm->reset_ns+=reset_elapsed;++wm->requests;
    if(pm){
        pm->verified+=a->verify_this;pm->rearmed+=a->epoch_generation!=pre_generation;
        if(sample){
            ++pm->samples;pm->dispatch_ns+=dispatch_elapsed;
            pm->reset_ns+=reset_elapsed;
        }
    }
    if(sample){
        thread_usage(&after_reset);++fault_samples;++wm->samples;
        if(pm){
            pm->dispatch_cpu_ns+=usage_ns(&before,&after_dispatch);pm->reset_cpu_ns+=usage_ns(&after_dispatch,&after_reset);
            pm->minflt+=after_reset.ru_minflt-before.ru_minflt;pm->majflt+=after_reset.ru_majflt-before.ru_majflt;
            ++pm->dispatch_hist[hist_bin(dispatch_elapsed)];++pm->reset_hist[hist_bin(reset_elapsed)];
        }
        wm->minflt+=after_reset.ru_minflt-before.ru_minflt;wm->majflt+=after_reset.ru_majflt-before.ru_majflt;
        wm->cpu_ns+=(uint64_t)((after_reset.ru_utime.tv_sec-before.ru_utime.tv_sec+after_reset.ru_stime.tv_sec-before.ru_stime.tv_sec)*1000000LL+after_reset.ru_utime.tv_usec-before.ru_utime.tv_usec+after_reset.ru_stime.tv_usec-before.ru_stime.tv_usec)*1000;
        dispatch_minor+=after_dispatch.ru_minflt-before.ru_minflt;
        dispatch_major+=after_dispatch.ru_majflt-before.ru_majflt;
        reset_minor+=after_reset.ru_minflt-after_dispatch.ru_minflt;
        reset_major+=after_reset.ru_majflt-after_dispatch.ru_majflt;
    }
    ++http_requests;
    if(trace)fprintf(stderr,"TENSEI_HTTP_RESTORE_OK thread=%lu seq=%llu\n",(unsigned long)pthread_self(),(unsigned long long)http_requests-1);
    if(!disposable)CHECK(tensekai_tsrm_probe_select(-1),"HTTP root after reincarnation");
    return 1;
}
int tensei_http_request(span method,span uri,span body,const http_header *headers,size_t n,http_reply *out,uint32_t window){
    return tensei_http_request_impl(method,uri,body,headers,n,NULL,0,out,window,0);
}
/* Single stdio call per record, sharing the libc FILE lock with native
 * diagnostics. Called only while draining, not on the request hot path. */
void tensei_log_rust_window(uint32_t owner,uint32_t window,const uint64_t *m){
    fprintf(stderr,"TENSEI_RUST_WINDOW owner=%u thread=%lu window=%u requests=%llu ingress_ns=%llu queue_ns=%llu native_call_ns=%llu response_ns=%llu canceled=%llu\n",
        (unsigned)owner,(unsigned long)pthread_self(),(unsigned)window,
        (unsigned long long)m[0],(unsigned long long)m[1],(unsigned long long)m[2],
        (unsigned long long)m[3],(unsigned long long)m[4],(unsigned long long)m[5]);
}
void tensei_owner_end(void){
    if(phases){
        for(unsigned w=0;w<64;w++)for(unsigned ph=0;ph<epoch_k;ph++){
            phase_metrics *m=&phases[w*epoch_k+ph];if(!m->jobs)continue;
            char dh[512],rh[512];size_t d=0,r=0;
            for(unsigned i=0;i<24;i++){
                d+=(size_t)snprintf(dh+d,sizeof(dh)-d,"%s%llu",i?",":"",(unsigned long long)m->dispatch_hist[i]);
                r+=(size_t)snprintf(rh+r,sizeof(rh)-r,"%s%llu",i?",":"",(unsigned long long)m->reset_hist[i]);
                CHECK(d<sizeof(dh)&&r<sizeof(rh),"phase histogram");
            }
            fprintf(stderr,"TENSEI_PHASE owner=%u thread=%lu world=0 window=%u K=%u phase=%u jobs=%llu samples=%llu verified=%llu rearmed=%llu gen_first=%llu gen_last=%llu dispatch_ns=%llu reset_ns=%llu dispatch_cpu_ns=%llu reset_cpu_ns=%llu minflt=%llu majflt=%llu dispatch_hist=%s reset_hist=%s\n",
                owner_rank,(unsigned long)pthread_self(),w,epoch_k,ph,(unsigned long long)m->jobs,(unsigned long long)m->samples,(unsigned long long)m->verified,(unsigned long long)m->rearmed,(unsigned long long)m->gen_first,(unsigned long long)m->gen_last,(unsigned long long)m->dispatch_ns,(unsigned long long)m->reset_ns,(unsigned long long)m->dispatch_cpu_ns,(unsigned long long)m->reset_cpu_ns,(unsigned long long)m->minflt,(unsigned long long)m->majflt,dh,rh);
        }
        free(phases);phases=NULL;
    }
    for(unsigned i=0;i<64;i++)if(windows[i].requests){window_metrics *v=&windows[i];fprintf(stderr,"TENSEI_NATIVE_WINDOW thread=%lu window=%u requests=%llu dispatch_ns=%llu reset_ns=%llu samples=%llu sampled_cpu_ns=%llu sampled_minflt=%llu sampled_majflt=%llu\n",(unsigned long)pthread_self(),i,(unsigned long long)v->requests,(unsigned long long)v->dispatch_ns,(unsigned long long)v->reset_ns,(unsigned long long)v->samples,(unsigned long long)v->cpu_ns,(unsigned long long)v->minflt,(unsigned long long)v->majflt);}
    fprintf(stderr,"TENSEI_HTTP_OWNER_DRAINED requests=%llu dispatch_mean_us=%.3f reset_mean_us=%.3f\n",(unsigned long long)http_requests,http_requests?(double)http_dispatch/http_requests/1000:0,http_requests?(double)http_reset/http_requests/1000:0);
    fprintf(stderr,"TENSEI_HTTP_PROFILE mode=%s requests=%llu prepare_mean_us=%.3f execute_mean_us=%.3f marshal_mean_us=%.3f fault_samples=%llu dispatch_minor_per_sample=%.3f dispatch_major_per_sample=%.3f reset_minor_per_sample=%.3f reset_major_per_sample=%.3f resident_pages_compared=%llu resident_pages_copied=%llu\n",
        http_mode,(unsigned long long)http_requests,
        http_requests?(double)http_prepare/http_requests/1000:0,http_requests?(double)http_execute/http_requests/1000:0,http_requests?(double)http_marshal/http_requests/1000:0,
        (unsigned long long)fault_samples,fault_samples?(double)dispatch_minor/fault_samples:0,fault_samples?(double)dispatch_major/fault_samples:0,
        fault_samples?(double)reset_minor/fault_samples:0,fault_samples?(double)reset_major/fault_samples:0,(unsigned long long)resident_compared,(unsigned long long)resident_copied);
    if(tracked_reset){
        CHECK(tracked_scans==http_requests&&(http_requests==0||(tracked_pages>0&&tracked_checks>0)),"tracked HTTP coverage");
        if(tracked_verify)CHECK(tracked_checks==tracked_scans,"tracked verified coverage");
        fprintf(stderr,"TENSEI_TRACKED_PROFILE mode=%s scans=%llu checks=%llu pages_mean=%.3f ranges_mean=%.3f scan_mean_us=%.3f copy_mean_us=%.3f arm_mean_us=%.3f\n",
            tracked_verify?"tracked-verified":"tracked",(unsigned long long)tracked_scans,(unsigned long long)tracked_checks,
            (double)tracked_pages/tracked_scans,(double)tracked_ranges/tracked_scans,
            (double)tracked_scan_ns/tracked_scans/1000,(double)tracked_copy_ns/tracked_scans/1000,(double)tracked_arm_ns/tracked_scans/1000);
    }
    if(tracked_reset)fprintf(stderr,"TENSEI_SCAN_COST owner=%u ioctls=%llu retries=%llu ioctl_ns=%llu validate_ns=%llu bitmap_ns=%llu wp_ns=%llu clean_scan_ns=%llu\n",owner_rank,(unsigned long long)scan_ioctls,(unsigned long long)scan_retries,(unsigned long long)scan_ioctl_ns,(unsigned long long)scan_validate_ns,(unsigned long long)scan_bitmap_ns,(unsigned long long)scan_wp_ns,(unsigned long long)scan_clean_ns);
    if(native_census||native_copy_mode)for(unsigned i=0;i<4;i++)fprintf(stderr,"TENSEI_NATIVE_CENSUS owner=%u region=%u calls=%llu bytes=%llu diff=%llu lines=%llu pages=%llu hash_diff=%llu header_diff=%llu tail_bytes=%llu high_water=%llu copied=%llu\n",owner_rank,i,(unsigned long long)census_calls[i],(unsigned long long)census_bytes[i],(unsigned long long)census_diff[i],(unsigned long long)census_lines[i],(unsigned long long)census_pages[i],(unsigned long long)census_hash[i],(unsigned long long)census_header[i],(unsigned long long)census_tail[i],(unsigned long long)census_high[i],(unsigned long long)native_written[i]);
    if(f0_profile){
        CHECK(f0_jobs==http_requests,"F0 coverage");
        static const char *names[]={"input","request_create","boot","request_other","router","controller_resolver","controller_event","argument_resolver","arguments_event","controller","response_event","finish_request","terminate","marshal","view_event","unused"};
        for(unsigned i=0;i<16;i++)if(f0_count[i])fprintf(stderr,"TENSEI_F0 owner=%u phase=%s jobs=%llu calls=%llu wall_ns=%llu\n",owner_rank,names[i],(unsigned long long)f0_jobs,(unsigned long long)f0_count[i],(unsigned long long)f0_ns[i]);
    }
    if(map_census||map_mode)fprintf(stderr,"TENSEI_MAP_PROFILE owner=%u calls=%llu slots=%llu changed=%llu zero_filled=%llu nonzero_changed=%llu tail_slots=%llu tail_nonzero=%llu copied=%llu high=%llu moves=%llu\n",owner_rank,(unsigned long long)map_calls,(unsigned long long)map_slots,(unsigned long long)map_changed,(unsigned long long)map_zero_filled,(unsigned long long)map_nonzero_changed,(unsigned long long)map_tail_slots,(unsigned long long)map_tail_nonzero,(unsigned long long)map_copied,(unsigned long long)map_high,(unsigned long long)map_moves);
    if(mm_census){
        arena *a=&worlds[0];
        for(unsigned i=0;i<32;i++)if(a->mm_alloc[i]||a->mm_free[i])fprintf(stderr,"TENSEI_MM_BIN owner=%u bin=%u alloc=%llu free=%llu bytes=%llu slow=%llu\n",owner_rank,i,(unsigned long long)a->mm_alloc[i],(unsigned long long)a->mm_free[i],(unsigned long long)a->mm_bytes[i],(unsigned long long)a->mm_slow[i]);
        for(unsigned i=0;i<3;i++)fprintf(stderr,"TENSEI_MM_DENSITY owner=%u region=%u jobs=%llu pages=%llu changed_pages=%llu changed_lines=%llu changed_bytes=%llu alloc_overlap=%llu alloc_only=%llu realloc=%llu outside=%llu\n",owner_rank,i,(unsigned long long)mm_observed,(unsigned long long)density_pages[i],(unsigned long long)density_diff[i],(unsigned long long)density_lines[i],(unsigned long long)density_bytes[i],(unsigned long long)density_alloc_overlap[i],(unsigned long long)density_alloc_only,(unsigned long long)a->mm_realloc,(unsigned long long)a->mm_outside);
    }
    if(prefix_mask){
        CHECK(prefix_checked>=tracked_checks,"prefix HTTP coverage");
        fprintf(stderr,"TENSEI_PREFIX_PROFILE owner=%u bytes=%llu copied=%llu checks=%llu\n",owner_rank,(unsigned long long)prefix_bytes,(unsigned long long)prefix_copied,(unsigned long long)prefix_checked);
    }
    if(tracked_reset)fprintf(stderr,"TENSEI_RESTORE_VERIFY owner=%u interval=%llu step=%llu full_mode=%d requests=%llu complete=%llu rearms=%llu\n",
        owner_rank,(unsigned long long)restore_verify_interval,(unsigned long long)restore_verify_step,(int)tracked_verify,
        (unsigned long long)http_requests,(unsigned long long)tracked_checks,(unsigned long long)epoch_rearms);
    if(epoch_k)fprintf(stderr,"TENSEI_EPOCH_PROFILE K=%u requests=%llu new_pages=%llu overlap_pages=%llu union_peak=%llu rearms=%llu final_diff=%llu final_same=%llu detail_requests=%llu growth_bytes=%llu verification_us=%.3f\n",
        epoch_k,(unsigned long long)http_requests,(unsigned long long)epoch_new,(unsigned long long)epoch_overlap,(unsigned long long)epoch_peak,(unsigned long long)epoch_rearms,(unsigned long long)epoch_final_diff,(unsigned long long)epoch_final_same,(unsigned long long)epoch_profiled,(unsigned long long)epoch_growth_bytes,tracked_checks?(double)epoch_verify_ns/tracked_checks/1000:0);
    if(epoch_detail){
        static const char *names[]={"pcre","gc","ini","class_table","function_table","constants","map_ptr","arena","tsrm","verify"};
        for(int i=0;i<10;i++)if(step_calls[i])fprintf(stderr,"TENSEI_DETAIL_STEP name=%s samples=%llu total_ns=%llu bytes=%llu\n",names[i],(unsigned long long)step_calls[i],(unsigned long long)step_ns[i],(unsigned long long)step_bytes[i]);
        fprintf(stderr,"TENSEI_PHP_DETAIL calls=%llu handle_ns=%llu terminate_ns=%llu fixture_resets=%llu\n",(unsigned long long)php_detail_calls,(unsigned long long)php_handle_ns,(unsigned long long)php_terminate_ns,(unsigned long long)php_resets);
    }
    if(restore_samples)fprintf(stderr,"TENSEI_RESTORE_PHASE mode=%s samples=%llu native_us=%.3f memory_us=%.3f context_us=%.3f\n",http_mode,(unsigned long long)restore_samples,(double)restore_native_ns/restore_samples/1000,(double)restore_memory_ns/restore_samples/1000,(double)restore_context_ns/restore_samples/1000);
    if(light_verify){
        CHECK(light_checks==http_requests,"light HTTP verified coverage");
        fprintf(stderr,"TENSEI_LIGHT_HTTP_OK mode=%s checks=%llu\n",http_mode,(unsigned long long)light_checks);
    }
    if(diag_cost>=0){
        fprintf(stderr,"TENSEI_DIAG_COST owner=%u arm=%d requests=%llu bytes=%zu ranges=%zu copy_ns=%llu scan_ns=%llu\n",owner_rank,diag_cost,(unsigned long long)http_requests,diag_bytes,diag_ranges,(unsigned long long)diag_copy_ns,(unsigned long long)diag_scan_ns);
        free(diag_src);free(diag_dst);
        if(diag_cost&2){tracked_release(&diag_shadow);CHECK(munmap(diag_shadow.base,CAPACITY)==0,"release diagnostic twin");}
    }
    if(disposable){
        fprintf(stderr,"TENSEI_DISPOSABLE_PROFILE requests=%llu boot_us=%.3f shutdown_us=%.3f\n",(unsigned long long)http_requests,http_requests?(double)disposable_boot_ns/http_requests/1000:0,http_requests?(double)disposable_shutdown_ns/http_requests/1000:0);
        ts_free_thread();
    }else{
        destroy_worlds(1);php_request_shutdown(NULL);SG(server_context)=NULL;ts_free_thread();
    }
}

#ifdef TENSEKAI_PRODUCT_PROBE
#include "probe_scheduler.inc"
#endif
