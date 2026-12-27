#include <php.h>
#include "php_minor_compat.h"
#include "SAPI.h"
#include "Zend/zend_alloc.h"
#include "Zend/zend_exceptions.h"
#include "Zend/zend_fibers.h"
#include "Zend/zend_ini.h"
#include "Zend/zend_map_ptr.h"
#include "Zend/zend_virtual_cwd.h"
#include "TSRM.h"
#include "isekai_epoch.h"
#include "isekai_zend_epoch.h"
#include <sys/mman.h>
#include <pthread.h>
#include <stdlib.h>
#include <stdint.h>
#include <string.h>
/* The normal SDK remains linkable. The candidate requires every pinned
 * private-heap ABI symbol, and is rejected at startup if any is absent. */
extern void isekai_mm_arm(const zend_mm_handlers*,void*,size_t) __attribute__((weak));
extern void *isekai_tsrm_capture(int) __attribute__((weak));
extern int isekai_tsrm_restore(int,void*) __attribute__((weak));
extern int isekai_tsrm_verify(int,void*) __attribute__((weak));
extern void *isekai_gc_capture(void) __attribute__((weak));
extern int isekai_gc_restore(void*) __attribute__((weak));
extern int isekai_gc_verify(void*) __attribute__((weak));
extern int tensei_pcre_quiesce(HashTable*) __attribute__((weak));
extern void tensei_pcre_restore_cache(const HashTable*) __attribute__((weak));
extern void *tensei_hash_bind(HashTable*,void*,size_t) __attribute__((weak));
extern int tensei_hash_unbind(HashTable*,void*,void*,size_t) __attribute__((weak));
enum { ALIGN=2*1024*1024, CAPACITY=64*1024*1024, PAGE=4096 };
typedef struct {
    HashTable *address,header;
    void *original;
    size_t length,span;
} prefix;
typedef struct {
    zend_ini_entry *entry;
    char *name;
    size_t name_len;
    zend_string *value,*original;
    bool modified;
} ini_ref;
struct pr_zend_epoch {
    unsigned char *base,*track;
    size_t used,baseline,prefix_bytes;
    int id;
    pthread_t owner;
    zend_mm_heap *heap;
    pr_epoch *epoch;
    void *tsrm,*gc;
    void **map;
    size_t map_static,map_last;
    prefix tables[3];
    ini_ref *ini;
    size_t ini_count;
    unsigned verification; /* 0 historic, 1 legacy, 2 exhaustive */
    uint64_t external_verified;
};
static int local(pr_zend_epoch *w){return w&&pthread_equal(w->owner,pthread_self());}
static void die(const char *reason){fprintf(stderr,"TENSEKAI_HTTP_EPOCH_FAIL %s\n",reason);fflush(stderr);abort();}
int pr_zend_epoch_available(void){
    return isekai_mm_arm&&isekai_tsrm_capture&&isekai_tsrm_restore&&isekai_tsrm_verify&&
        isekai_gc_capture&&isekai_gc_restore&&isekai_gc_verify&&tensei_pcre_quiesce&&
        tensei_pcre_restore_cache&&tensei_hash_bind&&tensei_hash_unbind;
}
static void *chunk_alloc(zend_mm_storage *storage,size_t size,size_t alignment){
    pr_zend_epoch *w=*(pr_zend_epoch**)storage->data;
    if(!local(w)||!alignment||(alignment&(alignment-1))||alignment>ALIGN)return NULL;
    size_t start=(w->used+alignment-1)&~(alignment-1);
    if(start>CAPACITY||size>CAPACITY-start)return NULL;
    w->used=start+size;
    return w->base+start;
}
static void chunk_free(zend_mm_storage *storage,void *ptr,size_t size){
    pr_zend_epoch *w=*(pr_zend_epoch**)storage->data;
    uintptr_t base=(uintptr_t)w->base,p=(uintptr_t)ptr;
    if(!local(w)||p<base||p-base>CAPACITY||size>CAPACITY-(p-base))die("foreign chunk free");
    /* Whole-generation bump arena: reclaim post-baseline growth on restore,
     * and destroy the entire mapping after the detached TSRM is destroyed. */
}
static const zend_mm_handlers handlers={chunk_alloc,chunk_free,NULL,NULL};
pr_zend_epoch *pr_zend_epoch_arm(int id){
    if(!pr_zend_epoch_available()||id<0||id>=32)return NULL;
    pr_zend_epoch *w=calloc(1,sizeof(*w));if(!w)return NULL;
    w->owner=pthread_self();w->id=id;
    const char *policy=getenv("TENSEKAI_ZEND_VERIFY");
    if(!policy||!strcmp(policy,"historical"))w->verification=0;
    else if(!strcmp(policy,"legacy"))w->verification=1;
    else if(!strcmp(policy,"exhaustive"))w->verification=2;
    else {free(w);return NULL;}
    void *raw=mmap(NULL,CAPACITY+2*ALIGN,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANONYMOUS,-1,0);
    if(raw==MAP_FAILED){free(w);return NULL;}
    uintptr_t b=(uintptr_t)raw,aligned=(b+2*ALIGN-1)&~(uintptr_t)(ALIGN-1);
    size_t lead=aligned-ALIGN-b,tail=ALIGN-lead;
    if(lead&&munmap(raw,lead))die("arena leading alignment");
    if(tail&&munmap((void*)(aligned+CAPACITY),tail))die("arena trailing alignment");
    w->base=w->track=(unsigned char*)aligned;
    /* The Zend storage constructor copies the data bytes synchronously. */
    static _Thread_local pr_zend_epoch *armed;
    armed=w;isekai_mm_arm(&handlers,&armed,sizeof(armed));
    return w;
}
void pr_zend_epoch_disarm(void){isekai_mm_arm(NULL,NULL,0);}
static int idle(void){
    return !EG(current_execute_data)&&!EG(exception)&&!EG(active_fiber)&&
        !zend_fiber_switch_blocked()&&!SG(server_context);
}
static int ini_capture(pr_zend_epoch *w){
    if(!EG(ini_directives))return 0;
    size_t n=zend_hash_num_elements(EG(ini_directives));
    w->ini=calloc(n?n:1,sizeof(*w->ini));if(!w->ini)return 0;
    zend_ini_entry *e;
    ZEND_HASH_MAP_FOREACH_PTR(EG(ini_directives),e){
        if(w->ini_count>=n||!e)return 0;
        char *name=strndup(ZSTR_VAL(e->name),ZSTR_LEN(e->name));
        if(!name)return 0;
        w->ini[w->ini_count++]=(ini_ref){e,name,ZSTR_LEN(e->name),e->value,e->orig_value,e->modified};
    }ZEND_HASH_FOREACH_END();
    return w->ini_count==n;
}
static int ini_verify(pr_zend_epoch *w){
    if(!EG(ini_directives)||zend_hash_num_elements(EG(ini_directives))!=w->ini_count)return 0;
    for(size_t i=0;i<w->ini_count;i++){
        ini_ref *r=&w->ini[i];
        zend_ini_entry *e=r->entry;
        if(zend_hash_str_find_ptr(EG(ini_directives),r->name,r->name_len)!=e||
           e->value!=r->value||e->orig_value!=r->original||e->modified!=r->modified)return 0;
    }
    return 1;
}
static int bind_prefix(pr_zend_epoch *w){
    HashTable *tabs[]={CG(class_table),CG(function_table),EG(zend_constants)};
    for(int i=0;i<3;i++){
        HashTable *ht=tabs[i];
        if(!ht||!HT_IS_INITIALIZED(ht)||HT_IS_PACKED(ht)||ht->nNumUsed>UINT32_MAX-256)return 0;
        zend_hash_extend(ht,ht->nNumUsed+256,0);
        prefix *p=&w->tables[i];p->address=ht;p->length=HT_SIZE(ht);
        if(!p->length||p->length>ALIGN)return 0;
        p->span=(p->length+PAGE-1)&~(size_t)(PAGE-1);
        if(p->span>ALIGN-w->prefix_bytes)return 0;
        w->prefix_bytes+=p->span;
    }
    w->track=w->base-w->prefix_bytes;unsigned char *next=w->track;
    for(int i=0;i<3;i++){
        prefix *p=&w->tables[i];
        p->original=tensei_hash_bind(p->address,next,p->length);
        if(!p->original||HT_GET_DATA_ADDR(p->address)!=(char*)next)return 0;
        p->header=*p->address;next+=p->span;
    }
    return next==w->base;
}
int pr_zend_epoch_capture(pr_zend_epoch *w){
    if(!local(w)||w->epoch||!idle())return 0;
    w->heap=zend_mm_get_heap();
    if((uintptr_t)w->heap<(uintptr_t)w->base||(uintptr_t)w->heap-(uintptr_t)w->base>=CAPACITY)return 0;
    HashTable cache;
    if(!tensei_pcre_quiesce(&cache)||!bind_prefix(w)||!ini_capture(w))return 0;
    w->baseline=w->used;
    if(!w->baseline||w->baseline>CAPACITY)return 0;
    /* TSRM copies the cache heads, not the libc allocations they own.
     * Seal an empty cache so the image cannot retain native allocations. */
    if(realpath_cache_size()!=0)realpath_cache_clean();
    if(realpath_cache_size()!=0)return 0;
    w->tsrm=isekai_tsrm_capture(w->id);w->gc=isekai_gc_capture();
    if(!w->tsrm||!w->gc)return 0;
    w->map_static=TENSEKAI_MAP_PTR_STATIC_SIZE;w->map_last=CG(map_ptr_last);
    if(w->map_last>CG(map_ptr_size)||w->map_static>SIZE_MAX/sizeof(void*)-w->map_last)return 0;
    size_t entries=w->map_static+w->map_last;
    if(entries){
        if(!CG(map_ptr_real_base))return 0;
        w->map=malloc(entries*sizeof(void*));if(!w->map)return 0;
        memcpy(w->map,CG(map_ptr_real_base),entries*sizeof(void*));
    }
    w->epoch=pr_epoch_create(w->track,w->prefix_bytes+w->baseline,w->prefix_bytes+CAPACITY,
        ((uintptr_t)w>>12)^((uint64_t)w->id<<32));
    if(!w->epoch)return 0;
    fprintf(stderr,"TENSEKAI_HTTP_EPOCH_READY slot=%d heap=%zu prefix=%zu K=128\n",w->id,w->baseline,w->prefix_bytes);
    fprintf(stderr,"TENSEKAI_HTTP_EPOCH_POLICY slot=%d mode=%s\n",w->id,
        w->verification==0?"historical":w->verification==1?"legacy":"exhaustive");
    return 1;
}
int pr_zend_epoch_restore(pr_zend_epoch *w){
    /* The original native HTTP cleanup and object/INI/resource checks must
     * already have succeeded. Never roll back a live Fiber or foreign heap. */
    if(!local(w)||!w->epoch||!idle()||zend_mm_get_heap()!=w->heap||!ini_verify(w))return 0;
    if(w->tables[0].address!=CG(class_table)||w->tables[1].address!=CG(function_table)||
       w->tables[2].address!=EG(zend_constants))return 0;
    for(int i=0;i<3;i++){
        prefix *p=&w->tables[i];HashTable *ht=p->address;
        if(ht->arData!=p->header.arData||ht->nTableSize!=p->header.nTableSize||
           ht->nTableMask!=p->header.nTableMask||!HT_IS_INITIALIZED(ht)||HT_IS_PACKED(ht))return 0;
    }
    size_t last=CG(map_ptr_last),size=CG(map_ptr_size);
    void *real=CG(map_ptr_real_base),*base=CG(map_ptr_base);
    if(TENSEKAI_MAP_PTR_STATIC_SIZE!=w->map_static||last<w->map_last||last>size||
       ((last||w->map_static)&&!real))return 0;
    HashTable cache;
    if(!tensei_pcre_quiesce(&cache)||!isekai_gc_restore(w->gc))return 0;
    /* Release this request's native cache entries before replacing the heads
     * with the empty baseline. Classic and non-epoch contexts are untouched. */
    if(realpath_cache_size()!=0)realpath_cache_clean();
    if(realpath_cache_size()!=0)return 0;
    /* From here on, a failure is fatal to the process; no partial restore
     * can proceed to another request, even to logical shutdown. */
    for(int i=0;i<3;i++)*w->tables[i].address=w->tables[i].header;
    size_t entries=w->map_static+w->map_last;
    for(size_t off=0;off<entries*sizeof(void*);off+=256){
        size_t bytes=entries*sizeof(void*)-off;if(bytes>256)bytes=256;
        if(memcmp((char*)real+off,(char*)w->map+off,bytes))
            memcpy((char*)real+off,(char*)w->map+off,bytes);
    }
    if(last>w->map_last)memset((void** )real+entries,0,(last-w->map_last)*sizeof(void*));
    /* The historical engine always restores all tracked pages and external
     * state. Only redundant read-back comparisons follow its sample schedule.
     * Preserve full per-request ownership, logical cleanup and restore checks. */
    int due=pr_epoch_next_verification(w->epoch);
    if(due<0)die("epoch verification schedule");
    bool external_check=due||w->verification!=0;
    if(pr_epoch_restore_checked(w->epoch,w->prefix_bytes+w->used,w->verification==2))die("differential heap restore");
    w->used=w->baseline;
    if(!isekai_tsrm_restore(w->id,w->tsrm))die("TSRM restore");
    if(external_check&&!isekai_tsrm_verify(w->id,w->tsrm))die("TSRM readback");
    tensei_pcre_restore_cache(&cache);
    CG(map_ptr_real_base)=real;CG(map_ptr_base)=base;CG(map_ptr_size)=size;CG(map_ptr_last)=last;
    if(!idle()||zend_mm_get_heap()!=w->heap)die("neutral Zend boundary");
    if(external_check){
        if(!isekai_gc_verify(w->gc))die("GC readback");
        ++w->external_verified;
    }
    pr_epoch_stats st;
    if(pr_epoch_read_stats(w->epoch,&st))die("epoch accounting");
    /* The probe also verifies external tables and the map high-water tail
     * after restoration. Keep these checks at each sample and K128 boundary. */
    if(due||w->verification==2){
        if(!ini_verify(w)||pr_epoch_verify_idle(w->epoch))die("post-TSRM epoch verification");
        if(entries&&memcmp(real,w->map,entries*sizeof(void*)))die("map image readback");
        for(size_t i=entries;i<w->map_static+last;i++)if(((void**)real)[i])die("map tail readback");
    }
    if(st.restores%128==0){
        fprintf(stderr,"TENSEKAI_HTTP_EPOCH_READBACK slot=%d restores=%llu external=%llu\n",w->id,
            (unsigned long long)st.restores,(unsigned long long)w->external_verified);
        fprintf(stderr,"TENSEKAI_HTTP_EPOCH_REARM slot=%d restores=%llu rearms=%llu\n",w->id,
            (unsigned long long)st.restores,(unsigned long long)st.rearms);
    }
    return 1;
}
void pr_zend_epoch_unseal(pr_zend_epoch *w){
    if(!local(w))die("foreign unseal");
    if(w->epoch){pr_epoch_destroy(w->epoch);w->epoch=NULL;}
    for(int i=0;i<3;i++){
        prefix *p=&w->tables[i];
        if(p->original){
            if(!tensei_hash_unbind(p->address,HT_GET_DATA_ADDR(p->address),p->original,p->length))die("native prefix unbind");
            p->original=NULL;
        }
    }
    for(size_t i=0;i<w->ini_count;i++)free(w->ini[i].name);
    free(w->ini);w->ini=NULL;w->ini_count=0;
    free(w->tsrm);w->tsrm=NULL;free(w->gc);w->gc=NULL;free(w->map);w->map=NULL;
    w->prefix_bytes=0;w->track=w->base;
}
void pr_zend_epoch_destroy(pr_zend_epoch *w){
    if(!local(w)||w->epoch||w->tsrm||w->gc)die("unreleased world");
    if(munmap(w->base-ALIGN,CAPACITY+ALIGN))die("world unmap");
    free(w);
}
