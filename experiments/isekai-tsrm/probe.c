/* Standalone disposable PHP ZTS engine probe. Not linked into phrunner.
 * Drive up to 32 actual request lifecycles on ONE OS thread, yielding PHP Fibers
 * back to their own roots before selecting a different TSRM resource set.
 * This is a falsifiable engine experiment, not a production isolation claim. */
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <string.h>
#include <pthread.h>
#include <time.h>
#include <sys/resource.h>
#include "php.h"
#include "SAPI.h"
#include "sapi/embed/php_embed.h"
#include "zend_alloc.h"
#include "zend_exceptions.h"
#include "TSRM.h"

extern int tensekai_tsrm_probe_create(int);
extern int tensekai_tsrm_probe_select(int);
extern int tensekai_tsrm_probe_destroy(int);

#define CHECK(cond, step) do { if (!(cond)) { \
    fprintf(stderr,"SAKER_TSRM_EXPERIMENT_FAIL step=%s\n",step); \
    fflush(stderr); _Exit(1); \
} } while (0)

typedef struct {
    void *cache, *executor, *sapi, *core, *heap;
    int marker;
    char uri[80];
} probe;
enum { CAPACITY=32 };
static probe slots[CAPACITY];
static pthread_t owner;
static int trace, diagnostic_no_output, diagnostic_legacy_order;
static void phase(const char *step,int slot,int generation){
    if(trace){fprintf(stderr,"SAKER_TSRM_PHASE step=%s slot=%d generation=%d\n",step,slot,generation);fflush(stderr);}
}
static uint64_t clock_ns(clockid_t clock){
    struct timespec t; CHECK(clock_gettime(clock,&t)==0,"clock");
    return (uint64_t)t.tv_sec*1000000000ull+(uint64_t)t.tv_nsec;
}
static uint64_t now_ns(void){return clock_ns(CLOCK_MONOTONIC);}
static long pss_kib(void){
    FILE *f=fopen("/proc/self/smaps_rollup","r");
    if(!f)return -1;
    char line[256];long n=-1;
    while(fgets(line,sizeof(line),f)){
        if(sscanf(line,"Pss: %ld kB",&n)==1)break;
    }
    fclose(f);return n;
}
static void select_slot(int id){
    CHECK(pthread_equal(owner,pthread_self()),"owner thread");
    CHECK(tensekai_tsrm_probe_select(id),"select");
}
static void eval_ok(const char *script,const char *label){
    volatile int ok=0;
    zend_first_try {
        ok=zend_eval_string((char*)script,NULL,(char*)label)==SUCCESS && !EG(exception);
    } zend_catch {
        fprintf(stderr,"SAKER_TSRM_BAILOUT %s\n",label);
        fflush(stderr);_Exit(2);
    } zend_end_try();
    if(!ok){
        fprintf(stderr,"SAKER_TSRM_EVAL_FAILURE label=%s\n",label);
        if(EG(exception)){
            zend_object *ex=EG(exception);zval rv;
            zval *msg=zend_read_property(ex->ce,ex,"message",sizeof("message")-1,1,&rv);
            fprintf(stderr,"SAKER_TSRM_EXCEPTION class=%s message=%s\n",
                ZSTR_VAL(ex->ce->name),msg&&Z_TYPE_P(msg)==IS_STRING?Z_STRVAL_P(msg):"(non-string)");
        }
        fflush(stderr);
    }
    CHECK(ok,label);
}
static void start_request(int id,int generation,int create){
    if(create)CHECK(tensekai_tsrm_probe_create(id),"create TSRM resources");
    select_slot(id);
    probe *p=&slots[id];
    p->marker=generation*100+id+1;
    snprintf(p->uri,sizeof(p->uri),"/isekai/%d/%d",generation,id);
    p->cache=tsrm_get_ls_cache();
    p->executor=(void*)&EG(symbol_table);
    p->sapi=(void*)&SG(request_info);
    p->core=(void*)&PG(http_globals);
    SG(server_context)=&p->marker;
    SG(options)|=SAPI_OPTION_NO_CHDIR;
    SG(request_info).request_method="GET";
    SG(request_info).request_uri=p->uri;
    SG(request_info).argc=0;
    SG(request_info).argv=NULL;
    CHECK(php_request_startup()==SUCCESS,"request startup");
    p->heap=zend_mm_get_heap();
    /* The original embed-only matrix deliberately suppresses headers.
     * The compiled/session gate must use normal unsent request headers:
     * ext/session rejects INI changes and session_start with headers_sent.
     * Keep the historical baseline identical, and never reset these flags
     * after application execution has started. Embed discards wire headers. */
    if(getenv("ISEKAI_COMPILED_FIXTURE")) {
        CHECK(!SG(headers_sent)&&!SG(request_info).no_headers,"compiled SAPI startup headers");
    } else {
        SG(headers_sent)=1;
        SG(request_info).no_headers=1;
    }
    CHECK(p->cache&&p->heap,"cache and allocator");
    CHECK(SG(server_context)==&p->marker,"SAPI owner on startup");
    select_slot(-1);
}
static void verify_owner(int id){
    probe *p=&slots[id];
    CHECK(tsrm_get_ls_cache()==p->cache,"TSRM cache identity");
    CHECK((void*)&EG(symbol_table)==p->executor,"executor identity");
    CHECK((void*)&SG(request_info)==p->sapi,"SAPI identity");
    CHECK((void*)&PG(http_globals)==p->core,"core globals identity");
    CHECK(zend_mm_get_heap()==p->heap,"heap identity");
    CHECK(SG(server_context)==&p->marker,"SAPI context identity");
    CHECK(SG(request_info).request_uri&&!strcmp(SG(request_info).request_uri,p->uri),"SAPI URI identity");
}
static void begin_fiber(int id,int generation){
    select_slot(id);verify_owner(id);
    char code[4096];
    int token=generation*100+id+1;
    if(generation==0)fprintf(stderr,"SAKER_TSRM_BEGIN slot=%d generation=%d\n",id,generation);
    /* Separate eval: declarations can be early-bound by the compiler.
     * Checking class existence in the same compilation unit as the class
     * declaration is not a valid isolation canary. */
    eval_ok("if(isset($GLOBALS['probe'])||class_exists('IsekaiProbe',false)||function_exists('isekai_counter'))throw new Exception('dirty generation');","pre-declaration isolation");
    eval_ok("function isekai_counter(){static $n=0;return ++$n;} class IsekaiProbe { public static int $n=0; public int $value=0; }","declare independent symbols");
    snprintf(code,sizeof(code),
        "$GLOBALS['probe']=%d; $_GET=['token'=>%d];"
        "%s"
        "$GLOBALS['probe_object']=new IsekaiProbe();"
        "$GLOBALS['probe_object']->value=%d; IsekaiProbe::$n=%d;"
        "ini_set('precision','%d');"
        "$GLOBALS['probe_url']=new \\Uri\\WhatWg\\Url('https://bücher.example/slot-%d');"
        "if($GLOBALS['probe_url']->getAsciiHost()!=='xn--bcher-kva.example')throw new Exception('IDNA init');"
        "$GLOBALS['probe_stream']=fopen('php://temp','w+');"
        "if(!is_resource($GLOBALS['probe_stream']))throw new Exception('stream open');"
        "fwrite($GLOBALS['probe_stream'],'token-%d'); rewind($GLOBALS['probe_stream']);",
        token,token,diagnostic_no_output?"":"ob_start();",token,token,10+id%10,token,token);
    phase("private-state",id,generation);
    eval_ok(code,"initialize private state");
    snprintf(code,sizeof(code),
        "$GLOBALS['probe_fiber']=new Fiber(static function(){"
        "if(isekai_counter()!==1)throw new Exception('static initial');"
        "$GLOBALS['probe_object']->value++;"
        "%s"
        "Fiber::suspend($GLOBALS['probe']);"
        "if(isekai_counter()!==2)throw new Exception('static resumed');"
        "return $GLOBALS['probe_object']->value;});"
        "if($GLOBALS['probe_fiber']->start()!==%d)throw new Exception('first suspend');",
        diagnostic_no_output?"":"echo 'token-',$GLOBALS['probe'];",token);
    if(getenv("ISEKAI_COMPILED_FIXTURE")) {
        eval_ok("if(in_array(getenv('ISEKAI_COMPILED_FIXTURE'),get_included_files(),true))"
                "throw new Exception('dirty included file table');"
                "require_once getenv('ISEKAI_COMPILED_FIXTURE');"
                "require_once getenv('ISEKAI_COMPILED_FIXTURE');"
                "isekai_compiled_begin($GLOBALS['probe']);","compiled file and extension initialization");
    }
    phase("fiber-start",id,generation);
    eval_ok(code,"start Fiber");
    phase("fiber-suspended",id,generation);
    select_slot(-1);
}
static void finish_fiber(int id,int generation){
    select_slot(id);verify_owner(id);
    char code[4096];
    int token=generation*100+id+1;
    snprintf(code,sizeof(code),
        "if($GLOBALS['probe']!==%d||$_GET['token']!==%d||IsekaiProbe::$n!==%d"
        "||$GLOBALS['probe_object']->value!==%d||ini_get('precision')!=='%d')"
        "throw new Exception('cross-context state');"
        "if(stream_get_contents($GLOBALS['probe_stream'])!=='token-%d')throw new Exception('resource state');"
        "if($GLOBALS['probe_url']->getUnicodeHost()!=='bücher.example'||"
        "$GLOBALS['probe_url']->toAsciiString()!=='https://xn--bcher-kva.example/slot-%d')throw new Exception('URI isolation');"
        "unset($GLOBALS['probe_url']);"
        "if(%d && ob_get_contents()!=='token-%d')throw new Exception('output isolation');"
        "if(%d){"
        "try{$GLOBALS['probe_fiber']->throw(new RuntimeException('cancel-probe'));throw new LogicException('not cancelled');}"
        "catch(RuntimeException $e){if($e->getMessage()!=='cancel-probe')throw $e;}"
        "if(!$GLOBALS['probe_fiber']->isTerminated())throw new Exception('cancel did not terminate');"
        "}else{"
        "$GLOBALS['probe_fiber']->resume();"
        "if(!$GLOBALS['probe_fiber']->isTerminated()||$GLOBALS['probe_fiber']->getReturn()!==%d)"
        "throw new Exception('Fiber result');}"
        "if(%d && ob_get_clean()!=='token-%d')throw new Exception('output final');"
        "fclose($GLOBALS['probe_stream']); unset($GLOBALS['probe_fiber'],$GLOBALS['probe_stream']);",
        token,token,token,token+1,10+id%10,token,token,!diagnostic_no_output,token,(generation%4==3&&id%4==3),token+1,!diagnostic_no_output,token);
    phase("fiber-resume",id,generation);
    eval_ok(code,"resume Fiber");
    if(getenv("ISEKAI_COMPILED_FIXTURE")) {
        eval_ok("isekai_compiled_finish($GLOBALS['probe']);","compiled file and extension isolation");
    }
    phase("fiber-finished",id,generation);
    select_slot(-1);
}
static void end_request(int id,int destroy){
    select_slot(id);verify_owner(id);
    phase("request-shutdown",id,-1);
    php_request_shutdown(NULL);
    phase("request-shutdown-complete",id,-1);
    SG(server_context)=NULL;
    select_slot(-1);
    if(destroy){phase("tsrm-destroy",id,-1);CHECK(tensekai_tsrm_probe_destroy(id),"destroy TSRM resources");phase("tsrm-destroy-complete",id,-1);}
}
int main(int argc,char **argv){
    int rounds=argc>1?atoi(argv[1]):16;
    int width=argc>2?atoi(argv[2]):2;
    int reuse=argc>3&&!strcmp(argv[3],"reuse");
    trace=getenv("SAKER_TSRM_TRACE")!=NULL;
    diagnostic_no_output=getenv("SAKER_TSRM_DIAG_NO_OUTPUT")!=NULL;
    diagnostic_legacy_order=getenv("SAKER_TSRM_DIAG_LEGACY_ORDER")!=NULL;
    if(diagnostic_no_output||diagnostic_legacy_order){
        CHECK(rounds==1&&width==2&&!reuse,"diagnostic-only profile");
        fprintf(stderr,"SAKER_TSRM_DIAGNOSTIC no_output=%d legacy_order=%d\n",diagnostic_no_output,diagnostic_legacy_order);
    }
    CHECK(rounds>=1&&rounds<=256,"round count");
    CHECK(width>=1&&width<=CAPACITY,"width");
    owner=pthread_self();
    php_embed_module.php_ini_ignore=1;
    CHECK(php_embed_init(argc,argv)==SUCCESS,"embed startup");
    void *root_cache=tsrm_get_ls_cache(),*root_heap=zend_mm_get_heap();
    eval_ok("ini_set('max_execution_time','0');","root init");
    CHECK(!tensekai_tsrm_probe_create(CAPACITY)&&!tensekai_tsrm_probe_create(-1),"capacity limit");
    uint64_t started=now_ns(),cpu=clock_ns(CLOCK_PROCESS_CPUTIME_ID);
    long active_pss=-1,end_pss=-1;
    for(int g=0;g<rounds;g++){
        for(int i=0;i<width;i++)start_request(i,g,!reuse||g==0);
        CHECK(!tensekai_tsrm_probe_create(0)&&!tensekai_tsrm_probe_select(CAPACITY),"duplicate and invalid slot rejected");
        for(int i=0;i<width;i++){
            CHECK(slots[i].cache!=root_cache&&slots[i].heap!=root_heap,"root distinct");
            for(int j=0;j<i;j++){
                CHECK(slots[i].cache!=slots[j].cache&&slots[i].heap!=slots[j].heap
                   &&slots[i].executor!=slots[j].executor&&slots[i].sapi!=slots[j].sapi
                   &&slots[i].core!=slots[j].core,"independent native storage");
            }
            begin_fiber(i,g);
        }
        if(g==0||g==rounds/2||g+1==rounds){
            long p=pss_kib();if(p>active_pss)active_pss=p;
        }
        // Alternate ascending/descending resumption and shutdown order.
        for(int i=0;i<width;i++)finish_fiber(diagnostic_legacy_order?i:(g%2?i:width-1-i),g);
        for(int i=0;i<width;i++)end_request(diagnostic_legacy_order?width-1-i:(g%2?width-1-i:i),!reuse);
        CHECK(tsrm_get_ls_cache()==root_cache&&zend_mm_get_heap()==root_heap,"root restored");
        eval_ok("if(isset($GLOBALS['probe'])||class_exists('IsekaiProbe',false)||function_exists('isekai_counter'))throw new Exception('root polluted');","root isolation");
        if(g==0||g+1==rounds){
            fprintf(stderr,"SAKER_TSRM_ROUND_OK width=%d generation=%d reuse=%d\n",width,g,reuse);
            end_pss=pss_kib();
        }
    }
    if(reuse){
        for(int i=width-1;i>=0;i--)CHECK(tensekai_tsrm_probe_destroy(i),"destroy reused resources");
    }
    double ms=(now_ns()-started)/1000000.0,cpu_ms=(clock_ns(CLOCK_PROCESS_CPUTIME_ID)-cpu)/1000000.0;
    struct rusage usage;CHECK(getrusage(RUSAGE_SELF,&usage)==0,"rusage");
    long freed_pss=pss_kib();
    printf("{\"width\":%d,\"mode\":\"%s\",\"rounds\":%d,\"requests\":%d,\"elapsed_ms\":%.3f,\"requests_per_s\":%.3f,\"cpu_ms\":%.3f,\"max_rss_kib\":%ld,\"active_pss_kib\":%ld,\"end_pss_kib\":%ld,\"freed_pss_kib\":%ld}\n",
        width,reuse?"reuse-tsrm":"fresh-tsrm",rounds,rounds*width,ms,rounds*width*1000.0/ms,cpu_ms,usage.ru_maxrss,active_pss,end_pss,freed_pss);
    phase("root-shutdown",-1,-1);
    php_embed_shutdown();
    printf("SAKER_TSRM_FIXED_GATE_OK width=%d rounds=%d mode=%s\n",width,rounds,reuse?"reuse":"fresh");
    return 0;
}
