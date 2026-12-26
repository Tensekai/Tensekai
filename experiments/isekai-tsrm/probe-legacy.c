/* Standalone disposable PHP ZTS engine probe. Not linked into phrunner.
 * Drive two actual request lifecycles on ONE OS thread, yielding PHP Fibers
 * back to their own roots before selecting a different TSRM resource set.
 * This is a falsifiable engine experiment, not a production isolation claim. */
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <string.h>
#include <pthread.h>
#include <time.h>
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
} probe;
static probe slots[2];
static pthread_t owner;
static uint64_t now_ns(void){
    struct timespec t; CHECK(clock_gettime(CLOCK_MONOTONIC,&t)==0,"clock");
    return (uint64_t)t.tv_sec*1000000000ull+(uint64_t)t.tv_nsec;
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
static void start_request(int id){
    CHECK(tensekai_tsrm_probe_create(id),"create TSRM resources");
    select_slot(id);
    probe *p=&slots[id];
    p->marker=id+100;
    p->cache=tsrm_get_ls_cache();
    p->executor=(void*)&EG(symbol_table);
    p->sapi=(void*)&SG(request_info);
    p->core=(void*)&PG(http_globals);
    SG(server_context)=&p->marker;
    SG(options)|=SAPI_OPTION_NO_CHDIR;
    SG(request_info).request_method="GET";
    SG(request_info).request_uri=id?"/isekai-b":"/isekai-a";
    SG(request_info).argc=0;
    SG(request_info).argv=NULL;
    CHECK(php_request_startup()==SUCCESS,"request startup");
    p->heap=zend_mm_get_heap();
    SG(headers_sent)=1;
    SG(request_info).no_headers=1;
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
}
static void begin_fiber(int id,int generation){
    select_slot(id);verify_owner(id);
    char code[4096];
    int token=generation*10+id+1;
    fprintf(stderr,"SAKER_TSRM_BEGIN slot=%d generation=%d\n",id,generation);
    /* Separate eval: declarations can be early-bound by the compiler.
     * Checking class existence in the same compilation unit as the class
     * declaration is not a valid isolation canary. */
    eval_ok("if(isset($GLOBALS['probe'])||class_exists('IsekaiProbe',false)||function_exists('isekai_counter'))throw new Exception('dirty generation');","pre-declaration isolation");
    eval_ok("function isekai_counter(){static $n=0;return ++$n;} class IsekaiProbe { public static int $n=0; public int $value=0; }","declare independent symbols");
    snprintf(code,sizeof(code),
        "$GLOBALS['probe']=%d; $_GET=['token'=>%d];"
        "$GLOBALS['probe_object']=new IsekaiProbe();"
        "$GLOBALS['probe_object']->value=%d; IsekaiProbe::$n=%d;"
        "ini_set('precision','%d');"
        "$GLOBALS['probe_stream']=fopen('php://temp','w+');"
        "if(!is_resource($GLOBALS['probe_stream']))throw new Exception('stream open');"
        "fwrite($GLOBALS['probe_stream'],'token-%d'); rewind($GLOBALS['probe_stream']);",
        token,token,token,token,id?12:13,token);
    eval_ok(code,"initialize private state");
    snprintf(code,sizeof(code),
        "$GLOBALS['probe_fiber']=new Fiber(static function(){"
        "if(isekai_counter()!==1)throw new Exception('static initial');"
        "$GLOBALS['probe_object']->value++;"
        "Fiber::suspend($GLOBALS['probe']);"
        "if(isekai_counter()!==2)throw new Exception('static resumed');"
        "return $GLOBALS['probe_object']->value;});"
        "if($GLOBALS['probe_fiber']->start()!==%d)throw new Exception('first suspend');",
        token);
    eval_ok(code,"start Fiber");
    select_slot(-1);
}
static void finish_fiber(int id,int generation){
    select_slot(id);verify_owner(id);
    char code[4096];
    int token=generation*10+id+1;
    snprintf(code,sizeof(code),
        "if($GLOBALS['probe']!==%d||$_GET['token']!==%d||IsekaiProbe::$n!==%d"
        "||$GLOBALS['probe_object']->value!==%d||ini_get('precision')!=='%d')"
        "throw new Exception('cross-context state');"
        "if(stream_get_contents($GLOBALS['probe_stream'])!=='token-%d')throw new Exception('resource state');"
        "$GLOBALS['probe_fiber']->resume();"
        "if(!$GLOBALS['probe_fiber']->isTerminated()||$GLOBALS['probe_fiber']->getReturn()!==%d)"
        "throw new Exception('Fiber result');"
        "fclose($GLOBALS['probe_stream']); unset($GLOBALS['probe_fiber'],$GLOBALS['probe_stream']);",
        token,token,token,token+1,id?12:13,token,token+1);
    eval_ok(code,"resume Fiber");
    select_slot(-1);
}
static void end_request(int id){
    select_slot(id);verify_owner(id);
    php_request_shutdown(NULL);
    SG(server_context)=NULL;
    select_slot(-1);
    CHECK(tensekai_tsrm_probe_destroy(id),"destroy TSRM resources");
}
int main(int argc,char **argv){
    int rounds=argc>1?atoi(argv[1]):16;
    CHECK(rounds>=1&&rounds<=256,"round count");
    owner=pthread_self();
    php_embed_module.php_ini_ignore=1;
    CHECK(php_embed_init(argc,argv)==SUCCESS,"embed startup");
    void *root_cache=tsrm_get_ls_cache(),*root_heap=zend_mm_get_heap();
    eval_ok("ini_set('max_execution_time','0');","root init");
    uint64_t started=now_ns();
    for(int g=0;g<rounds;g++){
        start_request(0);start_request(1);
        CHECK(slots[0].cache!=slots[1].cache&&slots[0].heap!=slots[1].heap
           &&slots[0].executor!=slots[1].executor&&slots[0].sapi!=slots[1].sapi
           &&slots[0].core!=slots[1].core&&slots[0].cache!=root_cache
           &&slots[1].cache!=root_cache&&slots[0].heap!=root_heap&&slots[1].heap!=root_heap,
           "independent native storage");
        begin_fiber(0,g);begin_fiber(1,g);
        finish_fiber(g%2,g);finish_fiber(1-g%2,g);
        end_request(1);end_request(0);
        CHECK(tsrm_get_ls_cache()==root_cache&&zend_mm_get_heap()==root_heap,"root restored");
        eval_ok("if(isset($GLOBALS['probe'])||class_exists('IsekaiProbe',false))throw new Exception('root polluted');","root isolation");
        if(g==0||g+1==rounds)fprintf(stderr,"SAKER_TSRM_PAIR_OK generation=%d\n",g);
    }
    printf("SAKER_TSRM_PAIR_GATE_OK pairs=%d requests=%d elapsed_ms=%.3f\n",
        rounds,rounds*2,(now_ns()-started)/1000000.0);
    php_embed_shutdown();
    return 0;
}
