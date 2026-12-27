/* CI-only experiment: fixed-address private Zend chunk arena plus TSRM
 * resource image. No fork, no HTTP, no framework, no extension safety claim. */
#define _GNU_SOURCE
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <stdbool.h>
#include <string.h>
#include <errno.h>
#include <fcntl.h>
#include <unistd.h>
#include <time.h>
#include <pthread.h>
#include <stdatomic.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/ioctl.h>
#include <sys/syscall.h>
#include <linux/userfaultfd.h>
#include <linux/fs.h>
#ifndef UFFD_FEATURE_WP_ASYNC
#define UFFD_FEATURE_WP_ASYNC (1ULL<<15)
#endif
#ifndef UFFD_FEATURE_WP_UNPOPULATED
#define UFFD_FEATURE_WP_UNPOPULATED (1ULL<<13)
#endif
#ifndef UFFD_USER_MODE_ONLY
#define UFFD_USER_MODE_ONLY 1
#endif
#ifndef PAGEMAP_SCAN
struct page_region {uint64_t start,end,categories;};
struct pm_scan_arg {
    uint64_t size,flags,start,end,walk_end,vec,vec_len,max_pages;
    uint64_t category_inverted,category_mask,category_anyof_mask,return_mask;
};
#define PAGEMAP_SCAN _IOWR('f',16,struct pm_scan_arg)
#define PAGE_IS_WRITTEN (1U<<1)
#define PM_SCAN_CHECK_WPASYNC (1U<<1)
#endif
#ifdef TENSEKAI_CORE_EPOCH
#include "../../native/isekai_epoch.h"
#endif
#include "php.h"
#include "../../native/php_minor_compat.h"
#include "ext/standard/basic_functions.h"
#include "SAPI.h"
#include "sapi/embed/php_embed.h"
#include "zend_alloc.h"
#include "zend_virtual_cwd.h"
#include "zend_exceptions.h"
#include "zend_ini.h"
#include "zend_map_ptr.h"
#ifdef TENSEKAI_PRODUCT_PROBE
#include "Zend/zend_fibers.h"
#include "Zend/zend_interfaces.h"
#endif
#include "TSRM.h"
extern int tensekai_tsrm_probe_create(int);
extern int tensekai_tsrm_probe_select(int);
extern int tensekai_tsrm_probe_destroy(int);
extern void isekai_mm_arm(const zend_mm_handlers*,void*,size_t);
extern void *isekai_tsrm_capture(int);
extern size_t isekai_tsrm_image_size(void*);
extern int isekai_tsrm_restore(int,void*);
extern void *isekai_gc_capture(void);
extern int isekai_gc_restore(void*);
extern int isekai_gc_verify(void*);
extern size_t isekai_gc_image_size(void*);
extern int isekai_tsrm_verify(int,void*);
extern int tensei_pcre_quiesce(HashTable*);
extern void tensei_pcre_restore_cache(const HashTable*);
extern void *tensei_hash_bind(HashTable*,void*,size_t);
extern int tensei_hash_unbind(HashTable*,void*,void*,size_t);
extern int tensei_mm_split_begin(zend_mm_heap*,void*,size_t,const unsigned char*);
extern int tensei_mm_split_end(zend_mm_heap*);
extern int tensei_mm_seal_pages(zend_mm_heap*,void*,size_t,unsigned char*);
extern void tensei_mm_observe(zend_mm_heap*,void(*)(void*,unsigned,void*,size_t,unsigned),void*);

#define CHECK(x,label) do{if(!(x)){fprintf(stderr,"ISEKAI_MEMORY_FAIL %s line=%d errno=%d\n",label,__LINE__,errno);fflush(stderr);_Exit(1);}}while(0)
#define ALIGN (2ul*1024*1024)
#define CAPACITY (64ul*1024*1024)
typedef struct {
    HashTable *address;
    HashTable header;
    unsigned char *data;
    size_t length;
    void *original;
    size_t full_length,span;
} table_image;
typedef struct {
    unsigned char *base,*track_base;
    size_t used,baseline,peak,prefix,image_len,reserved_prefix;
    uint64_t alloc_calls,free_calls;
    int fd;
    const unsigned char *resident_image;
    int uffd,pagemap;
#ifdef TENSEKAI_CORE_EPOCH
    pr_epoch *core_epoch;
#endif
    struct page_region *dirty_regions;
    size_t dirty_capacity,tracked_len;
    uint64_t *epoch_seen,*epoch_now;
    size_t epoch_words;
    unsigned epoch_pos;
    uint64_t epoch_generation,restore_seq,verify_seed;
    bool verify_this;
    unsigned char *mm_touched,*mm_sealed;
    uint64_t mm_alloc[32],mm_free[32],mm_bytes[32],mm_slow[32],mm_realloc,mm_outside;
    void *tsrm_image;
    void *gc_image;
    void **map_image;
    size_t map_static_size,map_last;
    table_image native_tables[3];
    zend_ini_entry *precision_entry;
    zend_ini_entry precision_image;
    zend_mm_heap *heap;
    zval callable;
#ifdef TENSEKAI_PRODUCT_PROBE
    bool canonical_headers;
    zend_long regular_resource_floor;
    zend_string *logical_post_body,*logical_content_type;
    size_t logical_post_offset;
    bool logical_active,shutdown_finalized;
    void *stream_context;
    bool stream_started,stream_active,stream_failed;
    bool native_session_ready,native_session_open,native_session_done,native_session_cancelled;
    sapi_headers_struct native_session_neutral_headers;
    zval standby_fiber;
#endif
    int marker;
} arena;
#if defined(TENSEKAI_CORE_EPOCH) || defined(TENSEKAI_PRODUCT_PROBE)
#define PROBE_WORLDS 32
#else
#define PROBE_WORLDS 4
#endif
static _Thread_local arena worlds[PROBE_WORLDS];
#ifdef TENSEKAI_PRODUCT_PROBE
static bool product_snapshot_profile;
static char *product_bootstrap_eval;
static void tensei_native_session_capture(arena *a);
#endif
static _Thread_local bool resident_reset,tracked_reset,tracked_verify;
static _Thread_local unsigned epoch_k,owner_rank,scan_vec_limit,native_copy_mode;
static _Thread_local bool native_census,scan_detail;
static _Thread_local unsigned prefix_mask,map_mode;
static _Thread_local bool map_census,mm_census,mm_split,mm_exact;
static _Thread_local uint64_t map_calls,map_slots,map_changed,map_zero_filled,map_nonzero_changed,map_tail_slots,map_tail_nonzero,map_copied,map_high,map_moves;
static _Thread_local uint64_t density_pages[3],density_lines[3],density_bytes[3],density_diff[3],density_alloc_overlap[3],density_alloc_only,mm_observed;
static _Thread_local void *last_map_real;

static _Thread_local uint64_t prefix_bytes,prefix_copied,prefix_checked;
static _Thread_local uint64_t scan_ioctls,scan_retries,scan_ioctl_ns,scan_validate_ns,scan_bitmap_ns,scan_wp_ns,scan_clean_ns;
static _Thread_local uint64_t census_calls[4],census_bytes[4],census_diff[4],census_lines[4],census_pages[4],census_hash[4],census_header[4],census_tail[4],census_high[4],native_written[4];
static uint64_t mix64(uint64_t x){
    x+=UINT64_C(0x9e3779b97f4a7c15);x=(x^(x>>30))*UINT64_C(0xbf58476d1ce4e5b9);
    x=(x^(x>>27))*UINT64_C(0x94d049bb133111eb);return x^(x>>31);
}
static bool block_pick(uint64_t seq,uint64_t seed,unsigned bits){
    uint64_t mask=(UINT64_C(1)<<bits)-1;
    return (seq&mask)==(mix64(seed^(seq>>bits))&mask);
}
/* Set before PHP owner creation. The original first-request and mandatory
 * tracked-verified checks are independent of this additional schedule. */
static uint64_t restore_verify_interval=1024,restore_verify_step=1;
static bool restore_verify_pick(uint64_t seq,uint64_t seed){
    const uint64_t interval=restore_verify_interval,step=restore_verify_step;
    if(!step)return false;
    if(step==interval)return true;
    if(interval==1024&&step==1)return block_pick(seq,seed,10);
    const uint64_t block=seq/interval,pos=seq%interval;
    const uint64_t offset=mix64(seed^block)%interval;
    const uint64_t relative=pos>=offset?pos-offset:interval-(offset-pos);
    // Circularly shift equally spaced positions; exactly step selections
    // per complete interval, without multiplication overflow.
    return ((__uint128_t)relative*step)%interval<step;
}
static _Thread_local bool epoch_detail, epoch_word_ranges;
static _Thread_local uint64_t epoch_new,epoch_overlap,epoch_final_diff,epoch_final_same,epoch_rearms,epoch_verify_ns,epoch_profiled,epoch_peak,epoch_growth_bytes;
static _Thread_local uint64_t step_ns[10],step_bytes[10],step_calls[10];
static void epoch_config(void){
#ifdef TENSEKAI_PRODUCT_PROBE
    if(product_snapshot_profile){epoch_k=128;scan_vec_limit=128;prefix_mask=7;map_mode=256;return;}
#endif
    epoch_word_ranges=getenv("TENSEI_Z2_WORD_RANGES")&&!strcmp(getenv("TENSEI_Z2_WORD_RANGES"),"1");
    const char *s=getenv("TENSEI_TRACKED_EPOCH");
    if(s){CHECK(!strcmp(s,"1")||!strcmp(s,"8")||!strcmp(s,"32")||!strcmp(s,"64")||!strcmp(s,"128"),"epoch K");epoch_k=(unsigned)atoi(s);}
    epoch_detail=getenv("TENSEI_DETAIL")&&!strcmp(getenv("TENSEI_DETAIL"),"1");
    CHECK(!epoch_k||tracked_reset,"epoch requires tracked mode");
    s=getenv("TENSEI_SCAN_VEC");if(s){CHECK(!strcmp(s,"64")||!strcmp(s,"128")||!strcmp(s,"full"),"scan vec");scan_vec_limit=(unsigned)atoi(s);}
    s=getenv("TENSEI_NATIVE_COPY");if(s){CHECK(!strcmp(s,"full")||!strcmp(s,"equal")||!strcmp(s,"block256")||!strcmp(s,"block4096"),"native copy mode");native_copy_mode=!strcmp(s,"equal")?1:!strcmp(s,"block256")?256:!strcmp(s,"block4096")?4096:0;}
    native_census=getenv("TENSEI_NATIVE_CENSUS")&&!strcmp(getenv("TENSEI_NATIVE_CENSUS"),"1");
    scan_detail=getenv("TENSEI_SCAN_DETAIL")&&!strcmp(getenv("TENSEI_SCAN_DETAIL"),"1");
    s=getenv("TENSEI_NATIVE_PREFIX");
    if(s){CHECK(!strcmp(s,"constants")||!strcmp(s,"all"),"native prefix selection");
        prefix_mask=!strcmp(s,"constants")?4:7;
        CHECK(tracked_reset&&epoch_k&&!native_copy_mode,"prefix requires epoch tracker");
    }
    s=getenv("TENSEI_MAP_COPY");
    if(s){CHECK(!strcmp(s,"full")||!strcmp(s,"equal")||!strcmp(s,"block256")||!strcmp(s,"block4096"),"map copy");
        map_mode=!strcmp(s,"equal")?1:!strcmp(s,"block256")?256:!strcmp(s,"block4096")?4096:0;
    }
    map_census=getenv("TENSEI_MAP_CENSUS")&&!strcmp(getenv("TENSEI_MAP_CENSUS"),"1");
    mm_exact=getenv("TENSEI_MM_EXACT")&&!strcmp(getenv("TENSEI_MM_EXACT"),"1");
    mm_split=getenv("TENSEI_MM_SPLIT")&&!strcmp(getenv("TENSEI_MM_SPLIT"),"1");
    mm_census=getenv("TENSEI_MM_CENSUS")&&!strcmp(getenv("TENSEI_MM_CENSUS"),"1");
    CHECK(!(mm_census||mm_split)||epoch_k,"allocator census requires tracked epoch");
}
static _Thread_local bool block_reset,bulk_reset,light_verify,restore_sample;
static _Thread_local uint64_t restore_samples,restore_native_ns,restore_memory_ns,restore_context_ns,light_checks;
static _Thread_local uint64_t resident_compared,resident_copied;
static _Thread_local uint64_t tracked_scans,tracked_pages,tracked_ranges,tracked_checks,tracked_scan_ns,tracked_copy_ns,tracked_arm_ns;
typedef struct {
    int id,width,rounds;
    uint64_t dispatch,reset,elapsed;
} owner_job;
static pthread_barrier_t ready,finished;
static atomic_int active,peak;
static void barrier(pthread_barrier_t *b){
    int rc=pthread_barrier_wait(b);
    CHECK(rc==0||rc==PTHREAD_BARRIER_SERIAL_THREAD,"owner barrier");
}
static uint64_t ns(void){
    struct timespec t;CHECK(clock_gettime(CLOCK_MONOTONIC,&t)==0,"clock");
    return (uint64_t)t.tv_sec*1000000000ull+t.tv_nsec;
}
static void *chunk_alloc(zend_mm_storage *storage,size_t size,size_t alignment){
    arena *a=*(arena**)storage->data;
    if(!alignment||(alignment&(alignment-1))||alignment>ALIGN)return NULL;
    size_t start=(a->used+alignment-1)&~(alignment-1);
    if(start>CAPACITY||size>CAPACITY-start)return NULL;
    void *p=a->base+start;
    CHECK(((uintptr_t)p&(alignment-1))==0,"custom chunk alignment");
    a->used=start+size;
    if(a->used>a->peak)a->peak=a->used;
    ++a->alloc_calls;
    return p;
}
static void chunk_free(zend_mm_storage *storage,void *ptr,size_t size){
    arena *a=*(arena**)storage->data;
    uintptr_t p=(uintptr_t)ptr,b=(uintptr_t)a->base;
    CHECK(p>=b&&p-b<=CAPACITY&&size<=CAPACITY-(p-b),"foreign chunk free");
    ++a->free_calls;
    // Bump storage: Zend can reuse its own cached chunks, but physical
    // reclamation is deferred until whole-world discard.
}
static const zend_mm_handlers handlers={chunk_alloc,chunk_free,NULL,NULL};
static void reserve(arena *a){
    size_t extra=prefix_mask?ALIGN:0;
    void *p=mmap(NULL,CAPACITY+ALIGN+extra,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANONYMOUS,-1,0);
    CHECK(p!=MAP_FAILED,"reserve arena");
    uintptr_t raw=(uintptr_t)p,aligned=(raw+extra+ALIGN-1)&~(ALIGN-1);
    size_t lead=aligned-extra-raw,tail=ALIGN-lead;
    if(lead)CHECK(munmap(p,lead)==0,"unmap alignment lead");
    if(tail)CHECK(munmap((void*)(aligned+CAPACITY),tail)==0,"unmap alignment tail");
    a->base=a->track_base=(unsigned char*)aligned;a->reserved_prefix=extra;a->fd=a->uffd=a->pagemap=-1;
}
static void eval_ok(const char *code,const char *label){
    volatile int ok=0;
    zend_first_try{ok=zend_eval_string((char*)code,NULL,(char*)label)==SUCCESS&&!EG(exception);}
    zend_catch{ok=0;}zend_end_try();
    if(!ok&&EG(exception))fprintf(stderr,"ISEKAI_MEMORY_EXCEPTION class=%s\n",ZSTR_VAL(EG(exception)->ce->name));
    CHECK(ok,label);
}
static const char boot[]=
    "class SnapshotObject {public static int $counter=11;public int $value=17;public array $nested=['x'=>23];}"
    "function snapshot_counter(bool $mutate){static $n=7;if($mutate)++$n;return $n;}"
    "$GLOBALS['snapshot_obj']=new SnapshotObject();"
    "$GLOBALS['snapshot_alias']=&$GLOBALS['snapshot_obj'];"
    "$GLOBALS['snapshot_arr']=['x'=>31,'nested'=>['a','b']];"
    "$GLOBALS['snapshot_ref']=&$GLOBALS['snapshot_arr']['x'];"
    "$GLOBALS['snapshot_id']=spl_object_id($GLOBALS['snapshot_obj']);"
    "$GLOBALS['snapshot_gc']=new stdClass();$GLOBALS['snapshot_gc']->self=$GLOBALS['snapshot_gc'];"
    "$GLOBALS['snapshot_gc']->value=71;"
    "$_GET=['neutral'=>true]; snapshot_counter(false);"
    "function snapshot_request(int $token,bool $large):int{"
    "if($GLOBALS['snapshot_obj']->value!==17||$GLOBALS['snapshot_obj']->nested!==['x'=>23]"
    "||$GLOBALS['snapshot_alias']!==$GLOBALS['snapshot_obj']||SnapshotObject::$counter!==11"
    "||snapshot_counter(false)!==7||$GLOBALS['snapshot_arr']!==['x'=>31,'nested'=>['a','b']]"
    "||$GLOBALS['snapshot_ref']!==31||$_GET!==['neutral'=>true]"
    "||spl_object_id($GLOBALS['snapshot_obj'])!==$GLOBALS['snapshot_id']"
    "||isset($GLOBALS['snapshot_transient']))throw new Exception('dirty heap snapshot');"
    "if($GLOBALS['snapshot_gc']->self!==$GLOBALS['snapshot_gc']||$GLOBALS['snapshot_gc']->value!==71)"
    "throw new Exception('dirty cyclic object');"
    "if(ini_get('precision')!=='14')throw new Exception('dirty persistent INI precision');"
    "if(class_exists('TenseiTransient',false)||function_exists('tensei_transient')||defined('TENSEI_TRANSIENT'))throw new Exception('dirty symbol registry');"
    "eval('class TenseiTransient {} function tensei_transient(){return 17;}');"
    "define('TENSEI_TRANSIENT',$token);if(tensei_transient()!==17||TENSEI_TRANSIENT!==$token)throw new Exception('symbol mutation');"
    "if(preg_match('/^(?<tensei_value>[0-9]+)$/',(string)$token,$match)!==1||$match['tensei_value']!==(string)$token)throw new Exception('named PCRE capture');"
    "if(preg_match('/^(?<tensei_other>v[0-9]+)$/','v'.$token,$other)!==1||$other['tensei_other']!=='v'.$token)throw new Exception('second PCRE capture');"
    "if($large&&preg_match('/^'.($token%127).'(?<dynamic>[0-9]+)$/',($token%127).'42',$dynamic)!==1)throw new Exception('dynamic PCRE pattern');"
    "$GLOBALS['snapshot_gc']->value=$token;"
    "$GLOBALS['snapshot_alias']->value=$token;"
    "$GLOBALS['snapshot_obj']->nested['x']=$token;SnapshotObject::$counter=$token;"
    "$GLOBALS['snapshot_ref']=$token;$GLOBALS['snapshot_arr']['nested'][]=$token;"
    "$_GET=['token'=>$token];if(snapshot_counter(true)!==8)throw new Exception('static mutation');"
    "if(ini_set('precision','9')===false||ini_get('precision')!=='9')throw new Exception('INI mutation');"
    "$tmp=new stdClass();$tmp->self=$tmp;unset($tmp);if($large)gc_collect_cycles();"
    "$GLOBALS['snapshot_transient']=$large?str_repeat('x',3*1024*1024):array_fill(0,512,$token);"
    "if($GLOBALS['snapshot_obj']->value!==$token||$GLOBALS['snapshot_arr']['x']!==$token)"
    "throw new Exception('reference mutation');return $token;}";
/* The compiler's per-world class/function tables and executor constants
 * use persistent backing storage even when their entries point into the
 * request arena. A raw TSRM image restores only the table pointers.
 * Reserve bounded capacity before capture, then copy the live region.
 * Reject relocation/layout changes rather than copying into freed memory.
 * This fixture is not a general persistent-allocator snapshot. */
static void table_capture(table_image *im,HashTable *ht){
    CHECK(ht&&HT_IS_INITIALIZED(ht)&&!HT_IS_PACKED(ht),"native mixed table");
    CHECK(ht->nNumUsed<=UINT32_MAX-256,"native table reserve");
    zend_hash_extend(ht,ht->nNumUsed+256,0);
    CHECK(HT_IS_INITIALIZED(ht)&&!HT_IS_PACKED(ht),"native mixed table reserved");
    im->address=ht;im->header=*ht;
    im->length=HT_USED_SIZE(ht);
    im->data=malloc(im->length);CHECK(im->data,"native table image");
    memcpy(im->data,HT_GET_DATA_ADDR(ht),im->length);
}
/* Exact comparison, only over the initialized captured payload. This
 * does not assert absence of transient writes or general extension safety. */
static void native_payload(unsigned slot,void *dst,const void *src,size_t bytes,size_t hash_bytes){
    const unsigned char *a=dst,*b=src;
    if(native_census){
        ++census_calls[slot];census_bytes[slot]+=bytes;
        size_t last_line=SIZE_MAX,last_page=SIZE_MAX;
        for(size_t i=0;i<bytes;i++)if(a[i]!=b[i]){
            ++census_diff[slot];if(i<hash_bytes)++census_hash[slot];
            if(i/64!=last_line){++census_lines[slot];last_line=i/64;}
            if(i/4096!=last_page){++census_pages[slot];last_page=i/4096;}
        }
    }
    if(!native_copy_mode){memcpy(dst,src,bytes);native_written[slot]+=bytes;return;}
    size_t block=native_copy_mode==1?bytes:native_copy_mode;
    for(size_t off=0;off<bytes;off+=block){
        size_t n=bytes-off<block?bytes-off:block;
        if(memcmp(a+off,b+off,n)){memcpy((unsigned char*)dst+off,b+off,n);native_written[slot]+=n;}
    }
}
/* Quiescent, fixture-specific relocation of the known owned persistent
 * symbol tables, before seal. Retain/poison old allocations and restore
 * ownership before shutdown. Never protect a malloc page. */
static void prefix_bind(arena *a){
    if(!prefix_mask)return;
    for(unsigned i=0;i<3;i++)if(prefix_mask&(1u<<i)){
        table_image *im=&a->native_tables[i];
        im->full_length=HT_SIZE(im->address);
        CHECK(im->full_length>=im->length&&im->full_length<=ALIGN,"prefix full capacity");
        im->span=(im->full_length+4095)&~(size_t)4095;
        CHECK(im->span<=a->reserved_prefix-a->prefix,"prefix reserved capacity");
        a->prefix+=im->span;
    }
    a->track_base=a->base-a->prefix;
    unsigned char *next=a->track_base;
    for(unsigned i=0;i<3;i++)if(prefix_mask&(1u<<i)){
        table_image *im=&a->native_tables[i];
        im->original=tensei_hash_bind(im->address,next,im->full_length);
        CHECK(im->original&&HT_GET_DATA_ADDR(im->address)==(char*)next,"prefix bind");
        im->header=*im->address;
        unsigned char *image=calloc(1,im->span);CHECK(image,"independent prefix reference");
        memcpy(image,im->data,im->length);free(im->data);im->data=image;
        CHECK(!memcmp(next,im->data,im->span),"prefix independent capture");
        next+=im->span;
    }
    CHECK(next==a->base,"contiguous native prefix");
    prefix_bytes+=a->prefix;
    fprintf(stderr,"TENSEI_PREFIX_READY owner=%u world=%d mask=%u bytes=%zu\n",owner_rank,a->marker,prefix_mask,a->prefix);
}
static void prefix_verify(arena *a){
    for(unsigned i=0;i<3;i++){
        table_image *im=&a->native_tables[i];if(!im->original)continue;
        CHECK(im->address->arData==im->header.arData&&im->address->nTableSize==im->header.nTableSize&&
            im->address->nTableMask==im->header.nTableMask&&
            !memcmp(HT_GET_DATA_ADDR(im->address),im->data,im->span),"prefix independent full capacity");
        CHECK(!memcmp(im->address,&im->header,sizeof(im->header)),"prefix header bytes");
        const unsigned char *old=im->original;
        for(size_t j=0;j<im->full_length;j++)CHECK(old[j]==0xa5,"stale native backing write");
    }
    if(a->prefix)++prefix_checked;
}
static void prefix_unbind(arena *a){
    for(unsigned i=0;i<3;i++){
        table_image *im=&a->native_tables[i];if(!im->original)continue;
        CHECK(tensei_hash_unbind(im->address,HT_GET_DATA_ADDR(im->address),im->original,im->full_length),"prefix reattach");
        im->original=NULL;
    }
}
static void table_restore(unsigned slot,table_image *im,HashTable *ht){
    CHECK(ht==im->address&&ht->arData==im->header.arData&&
          ht->nTableSize==im->header.nTableSize&&ht->nTableMask==im->header.nTableMask&&
          HT_IS_INITIALIZED(ht)&&!HT_IS_PACKED(ht),"native table moved");
    CHECK(ht->nNumUsed<=ht->nTableSize,"native live used bound");
    if(native_census){
        census_header[slot]+=memcmp(ht,&im->header,sizeof(*ht))!=0;
        if(ht->nNumUsed>census_high[slot])census_high[slot]=ht->nNumUsed;
        if(ht->nNumUsed>im->header.nNumUsed)census_tail[slot]+=HT_USED_SIZE(ht)-im->length;
    }
    if(!im->original)native_payload(slot,HT_GET_DATA_ADDR(ht),im->data,im->length,(unsigned char*)ht->arData-(unsigned char*)HT_GET_DATA_ADDR(ht));
    *ht=im->header;
}
/* Linux 6.7+ async UFFD-WP dirty tracking. Per-world disjoint ranges,
 * no global clear_refs and no userspace fault handler. ABI from Linux v6.11.
 * Unsupported kernels fail explicitly; no silent resident fallback. */
static void tracked_arm(arena *a){
    struct uffdio_writeprotect wp={.range={.start=(uintptr_t)a->track_base,.len=a->tracked_len},.mode=UFFDIO_WRITEPROTECT_MODE_WP};
    uint64_t t=scan_detail?ns():0;
    CHECK(ioctl(a->uffd,UFFDIO_WRITEPROTECT,&wp)==0,"tracked writeprotect");
    if(scan_detail)scan_wp_ns+=ns()-t;
}
static bool ranges_valid(const struct page_region *v,size_t n,uintptr_t base,uintptr_t end){
    uintptr_t last=base;
    for(size_t i=0;i<n;i++){
        if(v[i].start<last||v[i].end<=v[i].start||v[i].end>end||
           (v[i].start&4095)||(v[i].end&4095)||v[i].categories!=PAGE_IS_WRITTEN)return false;
        last=v[i].end;
    }
    return true;
}
static int scan_once(arena *a,struct pm_scan_arg *scan,size_t limit){
    *scan=(struct pm_scan_arg){
        .size=sizeof(*scan),.flags=PM_SCAN_CHECK_WPASYNC,
        .start=(uintptr_t)a->track_base,.end=(uintptr_t)a->track_base+a->tracked_len,
        .vec=(uintptr_t)a->dirty_regions,.vec_len=limit,
        .category_mask=PAGE_IS_WRITTEN,.return_mask=PAGE_IS_WRITTEN
    };
    uint64_t t=scan_detail?ns():0;
    int n=ioctl(a->pagemap,PAGEMAP_SCAN,scan);++scan_ioctls;
    if(scan_detail)scan_ioctl_ns+=ns()-t;
    t=scan_detail?ns():0;
    CHECK(n>=0&&(size_t)n<=limit&&scan->walk_end>scan->start&&scan->walk_end<=scan->end&&!(scan->walk_end&4095),"tracked scan progress");
    CHECK(ranges_valid(a->dirty_regions,(size_t)n,scan->start,scan->walk_end),"tracked range validation");
    if(scan_detail)scan_validate_ns+=ns()-t;
    return n;
}
static size_t tracked_scan(arena *a){
    struct pm_scan_arg scan;
    size_t limit=scan_vec_limit&&scan_vec_limit<a->dirty_capacity?scan_vec_limit:a->dirty_capacity;
    int n=scan_once(a,&scan,limit);
    if(scan.walk_end!=scan.end){
        CHECK((size_t)n==limit&&limit<a->dirty_capacity,"tracked unexpected short result");
        ++scan_retries;
        // Discard entire prefix. No writes, no WP, and no copying between scans.
        n=scan_once(a,&scan,a->dirty_capacity);
    }
    CHECK(scan.walk_end==scan.end,"tracked complete pagemap scan");
    return (size_t)n;
}
static bool epoch_subset(const uint64_t *before,const uint64_t *after,size_t n){
    for(size_t i=0;i<n;i++)if(before[i]&~after[i])return false;
    return true;
}
static void epoch_bitmap(arena *a,size_t n){
    memset(a->epoch_now,0,a->epoch_words*sizeof(uint64_t));
    for(size_t i=0;i<n;i++){
        size_t first=(a->dirty_regions[i].start-(uintptr_t)a->track_base)/4096;
        size_t last=(a->dirty_regions[i].end-(uintptr_t)a->track_base)/4096;
        if(!epoch_word_ranges){
            for(size_t j=first;j<last;j++)a->epoch_now[j/64]|=UINT64_C(1)<<(j%64);
        }else{
            CHECK(first<last&&last<=a->dirty_capacity,"epoch word range bounds");
            while(first<last){
                size_t count=64-first%64;
                if(count>last-first)count=last-first;
                uint64_t mask=count==64?UINT64_MAX:((UINT64_C(1)<<count)-1)<<(first%64);
                a->epoch_now[first/64]|=mask;
                first+=count;
            }
        }
    }
    CHECK(epoch_subset(a->epoch_seen,a->epoch_now,a->epoch_words),"epoch lost previously written page");
}
static void epoch_clear(arena *a){
    tracked_arm(a);uint64_t t=scan_detail?ns():0;CHECK(tracked_scan(a)==0,"epoch rearm clean");
    if(scan_detail)scan_clean_ns+=ns()-t;
    memset(a->epoch_seen,0,a->epoch_words*sizeof(uint64_t));
    a->epoch_pos=0;++a->epoch_generation;
}
static void epoch_selftest(arena *a){
    CHECK(a->dirty_capacity>=4,"epoch selftest capacity");
    // A,A,B,none,A+B,rearm,C,write-then-undo,never-seen last page.
    const size_t pages[]={0,0,1,SIZE_MAX,0,SIZE_MAX,2,3,a->dirty_capacity-1};
    const size_t expected[]={1,1,2,2,2,0,1,2,3};
    for(size_t i=0;i<sizeof(pages)/sizeof(pages[0]);i++){
        if(i==5){epoch_clear(a);continue;}
        if(pages[i]!=SIZE_MAX){
            volatile unsigned char *b=a->track_base+pages[i]*4096;unsigned char v=*b;*b=v^0x5a;
            if(i==7)*b=v;
            if(i==4){volatile unsigned char *q=a->track_base+4096;*q^=0x55;}
        }
        size_t n=tracked_scan(a);epoch_bitmap(a,n);
        size_t total=0;for(size_t j=0;j<a->epoch_words;j++)total+=__builtin_popcountll(a->epoch_now[j]);
        CHECK(total==expected[i],"epoch directed write sequence");
        memcpy(a->epoch_seen,a->epoch_now,a->epoch_words*sizeof(uint64_t));
        for(size_t j=0;j<n;j++){
            size_t off=a->dirty_regions[j].start-(uintptr_t)a->track_base,bytes=a->dirty_regions[j].end-a->dirty_regions[j].start;
            size_t copy=off<a->image_len?a->image_len-off:0;if(copy>bytes)copy=bytes;
            if(copy)memcpy(a->track_base+off,a->resident_image+off,copy);
            if(copy<bytes)memset(a->track_base+off+copy,0,bytes-copy);
        }
        CHECK(!memcmp(a->track_base,a->resident_image,a->image_len),"epoch directed full restore");
    }
    uint64_t prior=3,missing=1;
    CHECK(!epoch_subset(&prior,&missing,1),"epoch missing-bit negative test");
    epoch_clear(a);
    fprintf(stderr,"TENSEI_EPOCH_SELFTEST_OK K=%u\n",epoch_k);
}
#ifdef TENSEKAI_PRODUCT_PROBE
/* Startup-only Kage+ selection. The existing sealed baseline and tracked
 * reset remain authoritative. No environment override. */
static bool shared_image_enabled,kage_plus_enabled;
static bool kage_pte_present(int fd,const void *address){
    uint64_t value=0;
    off_t offset=(off_t)(((uintptr_t)address/4096)*sizeof(value));
    ssize_t n;
    do{n=pread(fd,&value,sizeof(value),offset);}while(n<0&&errno==EINTR);
    CHECK(n==(ssize_t)sizeof(value),"Kage+ pagemap presence");
    return (value>>63)!=0; /* only the present bit; never inspect PFNs */
}
static void kage_scratch_arm(arena *a,void *base){
    struct uffdio_writeprotect wp={.range={.start=(uintptr_t)base,.len=4*4096},.mode=UFFDIO_WRITEPROTECT_MODE_WP};
    CHECK(ioctl(a->uffd,UFFDIO_WRITEPROTECT,&wp)==0,"Kage+ scratch writeprotect");
}
static void kage_scratch_scan(arena *a,void *base,unsigned expected){
    struct page_region regions[4]={0};
    struct pm_scan_arg scan={
        .size=sizeof(scan),.flags=PM_SCAN_CHECK_WPASYNC,
        .start=(uintptr_t)base,.end=(uintptr_t)base+4*4096,
        .vec=(uintptr_t)regions,.vec_len=4,
        .category_mask=PAGE_IS_WRITTEN,.return_mask=PAGE_IS_WRITTEN
    };
    int n=ioctl(a->pagemap,PAGEMAP_SCAN,&scan);
    CHECK(n>=0&&n<=4&&scan.walk_end==scan.end&&ranges_valid(regions,(size_t)n,scan.start,scan.end),"Kage+ scratch complete scan");
    unsigned actual=0;
    for(int i=0;i<n;i++)for(uintptr_t p=regions[i].start;p<regions[i].end;p+=4096)actual|=1u<<((p-scan.start)/4096);
    CHECK(actual==expected,"Kage+ scratch dirty sequence");
}
static _Thread_local bool kage_sparse_kernel_verified;
static void kage_sparse_kernel_selftest(arena *a){
    if(kage_sparse_kernel_verified)return;
    void *region=mmap(NULL,4*4096,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANONYMOUS,-1,0);
    CHECK(region!=MAP_FAILED&&madvise(region,4*4096,MADV_NOHUGEPAGE)==0,"Kage+ scratch anonymous reserve");
    volatile unsigned char *p=region;
    p[0]=0x29; /* genuinely populated */
    CHECK(p[2*4096]==0,"Kage+ scratch read-zero");
    CHECK(kage_pte_present(a->pagemap,region)&&
          !kage_pte_present(a->pagemap,(const unsigned char*)region+4096)&&
          !kage_pte_present(a->pagemap,(const unsigned char*)region+3*4096),"Kage+ scratch initially missing");
    struct uffdio_register reg={.range={.start=(uintptr_t)region,.len=4*4096},.mode=UFFDIO_REGISTER_MODE_WP};
    CHECK(ioctl(a->uffd,UFFDIO_REGISTER,&reg)==0,"Kage+ scratch register");
    kage_scratch_arm(a,region);kage_scratch_scan(a,region,0);
    p[4096]=0x53;                /* first write without an earlier read */
    kage_scratch_scan(a,region,2);
    p[0]=0x17;p[2*4096]=0x33;p[3*4096]=0x41;p[3*4096]=0;
    kage_scratch_scan(a,region,15); /* write-then-undo must still be dirty */
    p[0]=0x29;p[4096]=0;p[2*4096]=0;
    kage_scratch_arm(a,region);kage_scratch_scan(a,region,0);
    p[4096]=0x11;kage_scratch_scan(a,region,2);
    p[4096]=0;kage_scratch_arm(a,region);kage_scratch_scan(a,region,0);
    struct uffdio_range range={.start=(uintptr_t)region,.len=4*4096};
    CHECK(ioctl(a->uffd,UFFDIO_UNREGISTER,&range)==0&&munmap(region,4*4096)==0,"Kage+ scratch release");
    kage_sparse_kernel_verified=true;
    fprintf(stderr,"TENSEKAI_KAGE_PLUS_SPARSE_KERNEL_OK owner=%u\n",owner_rank);
}
/* Only full, independently verified zero pages in the owned anonymous live
 * mapping, before UFFD registration. Never reclaim an active epoch or the
 * immutable restoration source. This requires the Kage+ startup profile. */
static size_t kage_zero_pages(arena *a,bool reclaim){
    static const unsigned char zero[4096]={0};
    CHECK(resident_reset&&a->resident_image&&a->track_base==a->base-a->prefix&&
          a->prefix<=a->reserved_prefix&&a->image_len<=CAPACITY+a->prefix,"Kage+ owned live image bounds");
    size_t pages=a->image_len/4096,count=0,run=0;
    for(size_t i=0;i<=pages;i++){
        bool is_zero=i<pages&&!memcmp(a->resident_image+i*4096,zero,sizeof(zero));
        if(is_zero){
            CHECK(!memcmp(a->track_base+i*4096,zero,sizeof(zero)),"Kage+ live zero equality");
            if(!run)run=i+1;
            ++count;
        }else if(run){
            if(reclaim)CHECK(madvise(a->track_base+(run-1)*4096,(i-(run-1))*4096,MADV_DONTNEED)==0,"Kage+ pre-arm zero reclaim");
            run=0;
        }
    }
    if(reclaim)CHECK(!memcmp(a->track_base,a->resident_image,a->image_len),"Kage+ pre-arm full equality");
    return count;
}
#endif
static void tracked_setup(arena *a){
    CHECK(sysconf(_SC_PAGESIZE)==4096,"tracked 4K pages");
    if(!a->image_len)a->image_len=a->baseline;
    a->tracked_len=(a->image_len+4095)&~(size_t)4095;
    CHECK(a->tracked_len<=CAPACITY+a->prefix,"tracked length");
    CHECK(madvise(a->track_base,a->tracked_len,MADV_NOHUGEPAGE)==0,"tracked no hugepage");
#ifdef TENSEKAI_PRODUCT_PROBE
    if(kage_plus_enabled){
        size_t reclaimed=kage_zero_pages(a,true);
        fprintf(stderr,"TENSEKAI_KAGE_PLUS_RECLAIM owner=%u world=%d zero_pages=%zu\n",owner_rank,a->marker,reclaimed);
    }else
#endif
    {
        for(size_t off=0;off<a->tracked_len;off+=4096){
            volatile unsigned char *p=a->track_base+off;unsigned char v=*p;*p=v;
        }
    }
    a->uffd=(int)syscall(SYS_userfaultfd,O_CLOEXEC|O_NONBLOCK|UFFD_USER_MODE_ONLY);
    CHECK(a->uffd>=0,"tracked userfaultfd unavailable");
    struct uffdio_api api={.api=UFFD_API,.features=UFFD_FEATURE_WP_ASYNC|UFFD_FEATURE_WP_UNPOPULATED};
    CHECK(ioctl(a->uffd,UFFDIO_API,&api)==0&&
          (api.features&UFFD_FEATURE_WP_ASYNC)&&(api.features&UFFD_FEATURE_WP_UNPOPULATED),"tracked WP_ASYNC unavailable");
    struct uffdio_register reg={.range={.start=(uintptr_t)a->track_base,.len=a->tracked_len},.mode=UFFDIO_REGISTER_MODE_WP};
    CHECK(ioctl(a->uffd,UFFDIO_REGISTER,&reg)==0,"tracked register");
    a->pagemap=open("/proc/self/pagemap",O_RDONLY|O_CLOEXEC);
    CHECK(a->pagemap>=0,"tracked pagemap open");
#ifdef TENSEKAI_PRODUCT_PROBE
    if(kage_plus_enabled)kage_sparse_kernel_selftest(a);
#endif
    a->dirty_capacity=a->tracked_len/4096;
    a->dirty_regions=calloc(a->dirty_capacity,sizeof(*a->dirty_regions));
    CHECK(a->dirty_regions,"tracked region vector");
    tracked_arm(a);
    CHECK(tracked_scan(a)==0,"tracked initially clean");
    volatile unsigned char *p=a->track_base;unsigned char v=*p;*p=v^0x5a;
    CHECK(tracked_scan(a)==1&&a->dirty_regions[0].start==(uintptr_t)a->track_base&&
          a->dirty_regions[0].end==(uintptr_t)a->track_base+4096,"tracked first write detected");
    *p=v;tracked_arm(a);CHECK(tracked_scan(a)==0,"tracked selftest clean");
    // Deliberately saturate a short vector with 129 disjoint writes.
    unsigned saved_limit=scan_vec_limit;
    if(a->dirty_capacity>=258){
        for(unsigned i=0;i<129;i++){volatile unsigned char *q=a->track_base+2*i*4096;*q^=0x5a;}
        uint64_t retries=scan_retries;scan_vec_limit=64;
        CHECK(tracked_scan(a)==129&&scan_retries==retries+1,"short-vector full retry");
        for(unsigned i=0;i<129;i++){volatile unsigned char *q=a->track_base+2*i*4096;*q^=0x5a;}
        tracked_arm(a);CHECK(tracked_scan(a)==0,"short vector selftest clean");
    }
    struct page_region bad={.start=(uintptr_t)a->track_base+1,.end=(uintptr_t)a->track_base+4096,.categories=PAGE_IS_WRITTEN};
    CHECK(!ranges_valid(&bad,1,(uintptr_t)a->track_base,(uintptr_t)a->track_base+a->tracked_len),"reject malformed range");
    scan_vec_limit=saved_limit;
    if(a->prefix){
        for(unsigned i=0;i<3;i++){
            table_image *im=&a->native_tables[i];if(!im->original)continue;
            volatile unsigned char *first=(unsigned char*)HT_GET_DATA_ADDR(im->address);
            volatile unsigned char *last=first+im->span-1;
            *first^=0x53;*last^=0x42;
        }
        a->track_base[a->prefix-1]^=0x17;a->base[0]^=0x28;
        size_t n=tracked_scan(a);CHECK(n>0,"prefix directed dirty");
        for(size_t j=0;j<n;j++){
            size_t off=a->dirty_regions[j].start-(uintptr_t)a->track_base;
            size_t bytes=a->dirty_regions[j].end-a->dirty_regions[j].start;
            CHECK(off+bytes<=a->image_len,"prefix directed bounds");
            memcpy(a->track_base+off,a->resident_image+off,bytes);
        }
        CHECK(!memcmp(a->track_base,a->resident_image,a->image_len),"prefix directed full restore");
        prefix_verify(a);
        tracked_arm(a);CHECK(tracked_scan(a)==0,"prefix directed clean");
    }
    if(epoch_k){
        a->epoch_words=(a->dirty_capacity+63)/64;
        a->epoch_seen=calloc(a->epoch_words,sizeof(uint64_t));
        a->epoch_now=calloc(a->epoch_words,sizeof(uint64_t));
        CHECK(a->epoch_seen&&a->epoch_now,"epoch bitmap allocation");
        epoch_selftest(a);
    }
    fprintf(stderr,"TENSEI_TRACKED_READY pages=%zu verify=%d\n",a->dirty_capacity,(int)tracked_verify);
}
static void tracked_restore(arena *a,size_t len){
    len+=a->prefix;
    CHECK(len>=a->tracked_len,"tracked range");
    uint64_t start=ns();
    size_t n=tracked_scan(a);tracked_scan_ns+=ns()-start;++tracked_scans;
    start=ns();
    for(size_t i=0;i<n;i++){
        struct page_region *r=&a->dirty_regions[i];
        size_t off=r->start-(uintptr_t)a->track_base,bytes=r->end-r->start;
        size_t copy=off<a->image_len?a->image_len-off:0;
        if(copy>bytes)copy=bytes;
        if(copy)memcpy(a->track_base+off,a->resident_image+off,copy);
        if(copy<bytes)memset(a->track_base+off+copy,0,bytes-copy);
        tracked_pages+=bytes/4096;
    }
    tracked_ranges+=n;
    if(len>a->tracked_len)CHECK(madvise(a->track_base+a->tracked_len,len-a->tracked_len,MADV_DONTNEED)==0,"tracked discard growth");
    tracked_copy_ns+=ns()-start;
    start=ns();tracked_arm(a);tracked_arm_ns+=ns()-start;
    // Independent full-image verification, every gate request and sampled
    // during timing. Failure terminates the experimental server.
    if(a->verify_this){
        CHECK(memcmp(a->track_base,a->resident_image,a->image_len)==0,"tracked full-image mismatch");
        for(size_t i=a->image_len;i<a->tracked_len;i++)CHECK(a->track_base[i]==0,"tracked tail mismatch");
        CHECK(tracked_scan(a)==0,"tracked rearm mismatch");
        ++tracked_checks;
    }
}
/* The kernel scan is cumulative until rearm. Its complete, validated
 * current result is the copy plan; the bitmap proves no page disappeared.
 * Never defer the restore itself. */
/* Per-request allocator observations are diagnostic, not a write barrier.
 * No allocation hook during boot/restore/teardown; specialized small-bin
 * entry points converge on the instrumented allocator. */
static void mm_note(void *context,unsigned op,void *ptr,size_t bytes,unsigned bin){
    arena *a=context;unsigned b=bin<30?bin:31;
    if(op==0||op==2){++a->mm_alloc[b];a->mm_bytes[b]+=bytes;if(op==2)++a->mm_slow[b];}
    if(op==1)++a->mm_free[b];
    if(op==3)++a->mm_realloc;
    if(!ptr||!bytes)return;
    uintptr_t q=(uintptr_t)ptr,base=(uintptr_t)a->base;
    if(q<base||q-base>=CAPACITY||bytes>CAPACITY-(q-base)){++a->mm_outside;return;}
    size_t lo=(q-base)/4096,hi=(q-base+bytes-1)/4096;
    for(size_t i=lo;i<=hi;i++)a->mm_touched[i]=1;
}
static void mm_begin(arena *a){
    if(mm_census){
        CHECK(a->mm_touched,"allocator census storage");
        memset(a->mm_touched,0,CAPACITY/4096);
        tensei_mm_observe(a->heap,mm_note,a);
    }
    if(mm_split)CHECK(tensei_mm_split_begin(a->heap,a->base,CAPACITY,a->mm_sealed),"Z1b split begin");
}
static void mm_end(arena *a){
    if(mm_split)CHECK(tensei_mm_split_end(a->heap),"Z1b split end");
    if(mm_census)tensei_mm_observe(NULL,NULL,NULL);
    (void)a;
}
static void map_restore_exact(void *dst,const void *src,size_t entries,size_t tail){
    void **live=dst;void *const *saved=src;
    size_t bytes=entries*sizeof(void*);
    if(map_census){
        ++map_calls;map_slots+=entries;map_tail_slots+=tail;
        for(size_t i=0;i<entries;i++)if(live[i]!=saved[i]){
            ++map_changed;if(!saved[i]&&live[i])++map_zero_filled;else ++map_nonzero_changed;
        }
        for(size_t i=0;i<tail;i++)map_tail_nonzero+=live[entries+i]!=NULL;
        if(last_map_real&&last_map_real!=dst)++map_moves;
        last_map_real=dst;
        if(entries+tail>map_high)map_high=entries+tail;
    }
    if(bytes){
        if(!map_mode){native_payload(3,dst,src,bytes,0);map_copied+=bytes;}
        else{
            size_t block=map_mode==1?bytes:map_mode;
            for(size_t off=0;off<bytes;off+=block){
                size_t n=bytes-off<block?bytes-off:block;
                if(memcmp((char*)dst+off,(const char*)src+off,n)){
                    memcpy((char*)dst+off,(const char*)src+off,n);map_copied+=n;
                }
            }
        }
    }
    // Never skip clearing the live high-water tail.
    if(tail)memset(live+entries,0,tail*sizeof(void*));
}
static void epoch_restore(arena *a,size_t len){
    len+=a->prefix;
    CHECK(len>=a->tracked_len,"epoch range");
    uint64_t t=ns();size_t n=tracked_scan(a);
    uint64_t bt=scan_detail?ns():0;
    epoch_bitmap(a,n);
    uint64_t total=0,added=0;
    for(size_t i=0;i<a->epoch_words;i++){
        total+=__builtin_popcountll(a->epoch_now[i]);
        added+=__builtin_popcountll(a->epoch_now[i]&~a->epoch_seen[i]);
        a->epoch_seen[i]=a->epoch_now[i];
    }
    if(scan_detail)scan_bitmap_ns+=ns()-bt;
    tracked_scan_ns+=ns()-t;++tracked_scans;
    epoch_new+=added;epoch_overlap+=total-added;if(total>epoch_peak)epoch_peak=total;
    // Dedicated profiling only: final differences within the cumulative
    // written union, not an estimate of current-request writes.
    if(epoch_detail){
        ++epoch_profiled;
        for(size_t i=0;i<n;i++)for(uintptr_t addr=a->dirty_regions[i].start;addr<a->dirty_regions[i].end;addr+=4096){
            size_t off=addr-(uintptr_t)a->track_base,bytes=a->image_len-off<4096?a->image_len-off:4096;
            if(memcmp(a->track_base+off,a->resident_image+off,bytes))++epoch_final_diff;else ++epoch_final_same;
        }
    }
    if(mm_census){
        ++mm_observed;
        size_t z1_dirty[4]={0},z1_changed[4]={0};
        // Compare every byte in the already validated cumulative union.
        // Region 0 native prefix, 1 chunk metadata page, 2 other Zend pages.
        // Allocator-touch overlap is an attribution hint, not proof of store origin.
        for(size_t i=0;i<n;i++)for(uintptr_t q=a->dirty_regions[i].start;q<a->dirty_regions[i].end;q+=4096){
            size_t off=q-(uintptr_t)a->track_base;
            unsigned kind=q<(uintptr_t)a->base?0:((q-(uintptr_t)a->base)%ALIGN==0?1:2);
            size_t bytes=off<a->image_len?a->image_len-off:0;if(bytes>4096)bytes=4096;
            ++density_pages[kind];size_t changes=0;
            for(size_t j=0;j<bytes;j+=64){
                size_t stop=bytes-j<64?bytes-j:64;size_t diff=0;
                for(size_t k=0;k<stop;k++)diff+=a->track_base[off+j+k]!=a->resident_image[off+j+k];
                density_lines[kind]+=diff!=0;changes+=diff;
            }
            if(kind&&off<a->image_len){unsigned c=a->mm_sealed[(q-(uintptr_t)a->base)/4096];++z1_dirty[c];z1_changed[c]+=changes!=0;}
            density_bytes[kind]+=changes;density_diff[kind]+=changes!=0;
            if(kind&&a->mm_touched[(q-(uintptr_t)a->base)/4096])++density_alloc_overlap[kind];
        }
        if(mm_observed<=4)fprintf(stderr,"TENSEI_Z1_DIRTY unknown=%zu metadata=%zu free=%zu allocated=%zu changed_free=%zu changed_allocated=%zu\n",z1_dirty[0],z1_dirty[1],z1_dirty[2],z1_dirty[3],z1_changed[2],z1_changed[3]);
        for(size_t i=0;i<a->baseline/4096;i++)if(a->mm_touched[i]){
            size_t page=i+a->prefix/4096;
            if(!(a->epoch_now[page/64]&(UINT64_C(1)<<(page%64))))++density_alloc_only;
        }
    }
    t=ns();
    for(size_t i=0;i<n;i++){
        struct page_region *r=&a->dirty_regions[i];
        size_t off=r->start-(uintptr_t)a->track_base,bytes=r->end-r->start;
        size_t copy=off<a->image_len?a->image_len-off:0;if(copy>bytes)copy=bytes;
        if(copy){
            if(!mm_exact)memcpy(a->track_base+off,a->resident_image+off,copy);
            else for(size_t j=0;j<copy;j+=4096){
                size_t z=copy-j<4096?copy-j:4096;
                if(memcmp(a->track_base+off+j,a->resident_image+off+j,z))
                    memcpy(a->track_base+off+j,a->resident_image+off+j,z);
            }
        }
        if(copy<bytes)memset(a->track_base+off+copy,0,bytes-copy);
        if(off<a->prefix){size_t n=a->prefix-off;prefix_copied+=n<bytes?n:bytes;}
    }
    tracked_pages+=total;tracked_ranges+=n;
    if(len>a->tracked_len){
        CHECK(madvise(a->track_base+a->tracked_len,len-a->tracked_len,MADV_DONTNEED)==0,"epoch discard growth");
        epoch_growth_bytes+=len-a->tracked_len;
    }
    tracked_copy_ns+=ns()-t;
    if(++a->epoch_pos==epoch_k){
        t=ns();epoch_clear(a);tracked_arm_ns+=ns()-t;++epoch_rearms;
    }
}
static void tracked_release(arena *a){
    if(a->uffd<0)return;
    struct uffdio_range range={.start=(uintptr_t)a->track_base,.len=a->tracked_len};
    CHECK(ioctl(a->uffd,UFFDIO_UNREGISTER,&range)==0,"tracked unregister");
    close(a->uffd);close(a->pagemap);free(a->dirty_regions);free(a->epoch_seen);free(a->epoch_now);
    a->uffd=a->pagemap=-1;
}
#ifdef TENSEKAI_PRODUCT_PROBE
extern unsigned pr_mysqlnd_active_leases(void);
extern unsigned pr_pg_probe_active_leases(void);
static void require_no_native_leases(void){
    CHECK(pr_mysqlnd_active_leases()==0,"no MySQL lease at checkpoint");
    CHECK(pr_pg_probe_active_leases()==0,"no PostgreSQL lease at checkpoint");
}
#endif
#ifdef TENSEKAI_PRODUCT_PROBE
/* Read-only restoration source only. The live Zend arena remains anonymous,
 * private and writable; only verified-zero pages may be reclaimed at startup.
 * No COW mapping or per-request reclaim. */
static pthread_mutex_t shared_image_lock=PTHREAD_MUTEX_INITIALIZER;
static int shared_image_fd=-1,shared_zero_fd=-1;
static const unsigned char *shared_image_ref;
static size_t shared_image_len;
static void shared_image_shutdown(void){
    if(shared_image_fd<0)return;
    CHECK(munmap((void *)shared_image_ref,shared_image_len)==0,"shared reference unmap");
    CHECK(close(shared_image_fd)==0,"shared reference close");
    shared_image_fd=-1;shared_image_ref=NULL;shared_image_len=0;
    if(shared_zero_fd>=0){CHECK(close(shared_zero_fd)==0,"shared zero close");shared_zero_fd=-1;}
}
static void write_baseline_range(arena *a,size_t off,size_t end){
    while(off<end){
        ssize_t n=pwrite(a->fd,a->track_base+off,end-off,(off_t)off);
        if(n<0&&errno==EINTR)continue;
        CHECK(n>0,"write baseline");off+=(size_t)n;
    }
}
/* Each selected full zero page resolves to the same immutable sealed
 * zero object at offset zero. It never needs a private backing copy.
 * Map only inside a freshly owned source mapping, never the live arena. */
static void map_sealed_zero_runs(unsigned char *image,const unsigned char *zero,size_t pages){
    if(!zero)return;
    CHECK(shared_zero_fd>=0,"shared sealed zero descriptor");
    for(size_t i=0;i<pages;){
        if(!zero[i]){++i;continue;}
        size_t end=i+1;while(end<pages&&zero[end])++end;
        size_t len=(end-i)*4096;
        CHECK(len<=CAPACITY+ALIGN,"sealed zero bounds");
        void *p=mmap(image+i*4096,len,PROT_READ,MAP_SHARED|MAP_FIXED,shared_zero_fd,0);
        CHECK(p==image+i*4096,"sealed zero source mapping");
        i=end;
    }
}
static void seal_shared_image(arena *a,int id){
    enum { PAGE=4096, MAX_RUNS=128 };
    const size_t pages=a->image_len/PAGE;
    unsigned char *same=calloc(pages?pages:1,1);CHECK(same,"shared baseline bitmap");
    size_t identical=0,mapped=0,runs=0,zero_count=0,zero_runs=0;
    unsigned char *zero=NULL;
    if(kage_plus_enabled){
        static const unsigned char empty[PAGE]={0};
        zero=calloc(pages?pages:1,1);CHECK(zero,"sealed zero bitmap");
        for(size_t i=0;i<pages;){
            if(memcmp(a->track_base+i*PAGE,empty,PAGE)){++i;continue;}
            if(zero_runs==MAX_RUNS)break;
            size_t end=i+1;while(end<pages&&!memcmp(a->track_base+end*PAGE,empty,PAGE))++end;
            memset(zero+i,1,end-i);zero_count+=end-i;++zero_runs;i=end;
        }
    }
    CHECK(!pthread_mutex_lock(&shared_image_lock),"shared reference lock");
    if(zero&&shared_zero_fd<0){
        shared_zero_fd=memfd_create("isekai-zend-zero",MFD_CLOEXEC|MFD_ALLOW_SEALING);
        CHECK(shared_zero_fd>=0&&ftruncate(shared_zero_fd,CAPACITY+ALIGN)==0,"sealed zero object");
        const int seals=F_SEAL_WRITE|F_SEAL_GROW|F_SEAL_SHRINK|F_SEAL_SEAL;
        CHECK(fcntl(shared_zero_fd,F_ADD_SEALS,seals)==0&&fcntl(shared_zero_fd,F_GET_SEALS)==seals,"sealed zero integrity");
    }
    if(shared_image_ref){
        for(size_t i=0;i<pages&&i<shared_image_len/PAGE;i++){
            if(zero&&zero[i])continue;
            if(memcmp(a->track_base+i*PAGE,shared_image_ref+i*PAGE,PAGE))continue;
            ++identical;
            if(i==0||!same[i-1]){
                if(runs==MAX_RUNS)continue;
                ++runs;
            }
            same[i]=1;++mapped;
        }
    }
    for(size_t i=0;i<pages;){
        bool skip=same[i]||(zero&&zero[i]);
        size_t end=i+1;while(end<pages&&(bool)(same[end]||(zero&&zero[end]))==skip)++end;
        if(!skip)write_baseline_range(a,i*PAGE,end*PAGE);
        i=end;
    }
    write_baseline_range(a,pages*PAGE,a->image_len);
    CHECK(fcntl(a->fd,F_ADD_SEALS,F_SEAL_WRITE|F_SEAL_GROW|F_SEAL_SHRINK|F_SEAL_SEAL)==0,"seal baseline");
    if(shared_image_fd<0){
        shared_image_fd=dup(a->fd);CHECK(shared_image_fd>=0,"shared reference descriptor");
        CHECK(!fcntl(shared_image_fd,F_SETFD,FD_CLOEXEC),"shared reference cloexec");
        shared_image_len=a->image_len;
        void *reference=mmap(NULL,shared_image_len,PROT_READ,MAP_SHARED,shared_image_fd,0);
        CHECK(reference!=MAP_FAILED,"shared reference readonly");
        map_sealed_zero_runs(reference,zero,pages);
        shared_image_ref=reference;
    }
    CHECK(!pthread_mutex_unlock(&shared_image_lock),"shared reference unlock");
    unsigned char *image=mmap(NULL,a->image_len,PROT_READ,MAP_SHARED,a->fd,0);
    CHECK(image!=MAP_FAILED,"private baseline source");
    for(size_t i=0;i<pages;){
        size_t end=i+1;while(end<pages&&same[end]==same[i])++end;
        if(same[i]){
            void *p=mmap(image+i*PAGE,(end-i)*PAGE,PROT_READ,MAP_SHARED|MAP_FIXED,shared_image_fd,(off_t)(i*PAGE));
            CHECK(p==image+i*PAGE,"sealed shared baseline mapping");
        }
        i=end;
    }
    map_sealed_zero_runs(image,zero,pages);
    CHECK(!memcmp(image,a->track_base,a->image_len),"deduplicated baseline byte equality");
    a->resident_image=image;
    fprintf(stderr,"TENSEKAI_KAGE_BASELINE owner=%u slot=%d pages=%zu identical=%zu shared=%zu runs=%zu\n",owner_rank,id,pages,identical,mapped,runs);
    if(zero)fprintf(stderr,"TENSEKAI_KAGE_PLUS_SEALED_ZERO owner=%u world=%d pages=%zu runs=%zu\n",owner_rank,id,zero_count,zero_runs);
    free(zero);free(same);
}
#endif
static void seal(arena *a,int id){
#ifdef TENSEKAI_PRODUCT_PROBE
    require_no_native_leases();
#endif
    CHECK(!EG(current_execute_data)&&!EG(exception),"idle capture");
    /* Native realpath entries must not outlive the detached Zend state. */
    if(realpath_cache_size()!=0)realpath_cache_clean();
    CHECK(realpath_cache_size()==0,"realpath cache ownership");
    HashTable pcre_cache;
    CHECK(tensei_pcre_quiesce(&pcre_cache),"PCRE neutral snapshot");
    table_capture(&a->native_tables[0],CG(class_table));
    table_capture(&a->native_tables[1],CG(function_table));
    table_capture(&a->native_tables[2],EG(zend_constants));
    a->baseline=a->used;
    CHECK(a->baseline&&a->baseline<=CAPACITY,"baseline range");
    prefix_bind(a);
    a->image_len=a->prefix+a->baseline;
    a->fd=memfd_create("isekai-zend-image",MFD_CLOEXEC|MFD_ALLOW_SEALING);
    CHECK(a->fd>=0&&ftruncate(a->fd,CAPACITY+a->prefix)==0,"memfd");
#ifdef TENSEKAI_PRODUCT_PROBE
    if(shared_image_enabled&&resident_reset&&tracked_reset)seal_shared_image(a,id);
    else
#endif
    {
    for(size_t off=0;off<a->image_len;){
        ssize_t n=pwrite(a->fd,a->track_base+off,a->image_len-off,(off_t)off);
        if(n<0&&errno==EINTR)continue;
        CHECK(n>0,"write baseline");off+=(size_t)n;
    }
    CHECK(fcntl(a->fd,F_ADD_SEALS,F_SEAL_WRITE|F_SEAL_GROW|F_SEAL_SHRINK|F_SEAL_SEAL)==0,"seal baseline");
    }
    a->tsrm_image=isekai_tsrm_capture(id);CHECK(a->tsrm_image,"TSRM image");
    // precision's per-world zend_ini_entry is persistently allocated.
    // Capture only the fixture-supported setting; other INI callbacks
    // and persistent pointers are explicitly not covered by this probe.
    a->precision_entry=zend_hash_str_find_ptr(EG(ini_directives),"precision",sizeof("precision")-1);
    CHECK(a->precision_entry&&a->precision_entry->modified&&a->precision_entry->value,"precision record");
    zend_string *v=a->precision_entry->value;
    CHECK(ZSTR_IS_INTERNED(v)||((uintptr_t)v>=(uintptr_t)a->base&&(uintptr_t)v<(uintptr_t)a->base+a->baseline),"precision value must be interned or owned by snapshot");
    a->precision_image=*a->precision_entry;
    a->gc_image=isekai_gc_capture();CHECK(a->gc_image,"external GC image");
    // OPcache runtime cache slots live in a persistent native table, not
    // the captured arena. Snapshot only initialized entries, not padding.
    a->map_static_size=TENSEKAI_MAP_PTR_STATIC_SIZE;
    a->map_last=CG(map_ptr_last);
    size_t entries=a->map_static_size+a->map_last;
    CHECK(a->map_last<=CG(map_ptr_size)&&entries<=SIZE_MAX/sizeof(void*),"map table bounds");
    if(entries){
        CHECK(CG(map_ptr_real_base),"map table exists");
        a->map_image=malloc(entries*sizeof(void*));CHECK(a->map_image,"map image");
        memcpy(a->map_image,CG(map_ptr_real_base),entries*sizeof(void*));
    }
    // Replace exactly our own reserved mapping, not any external address.
    if(resident_reset&&!a->resident_image){
        // Same virtual addresses as bootstrap; retain writable anonymous
        // pages. Sealed read-only image is a separate source for comparisons.
        void *p=mmap(NULL,a->image_len,PROT_READ,MAP_SHARED,a->fd,0);
        CHECK(p!=MAP_FAILED,"resident baseline map");
        a->resident_image=p;
    }else if(!resident_reset){
        void *p=mmap(a->base,CAPACITY,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_FIXED,a->fd,0);
        CHECK(p==a->base,"same-address private image");
    }
#ifdef TENSEKAI_CORE_EPOCH
    if(tracked_reset){
        CHECK(epoch_k==128&&!mm_census&&!mm_split&&!mm_exact,"core epoch mode requires K128");
        a->tracked_len=(a->image_len+4095)&~(size_t)4095;
        a->core_epoch=pr_epoch_create(a->track_base,a->image_len,CAPACITY+a->prefix,a->verify_seed);
        CHECK(a->core_epoch,"core epoch create");
    }
#else
    if(tracked_reset)tracked_setup(a);
#endif
    CHECK(zend_mm_get_heap()==a->heap,"heap identity after mapping");
    fprintf(stderr,"ISEKAI_MEMORY_BASELINE world=%d heap_bytes=%zu tsrm_bytes=%zu owner=%u thread=%lu map_last=%zu\n",id,a->baseline,isekai_tsrm_image_size(a->tsrm_image),owner_rank,(unsigned long)pthread_self(),a->map_last);
}
static void create_with_seed(int id,const char *bootstrap,const char *function,void (*seed)(void)){
    arena *a=&worlds[id];reserve(a);arena *ptr=a;
    isekai_mm_arm(&handlers,&ptr,sizeof(ptr));
    CHECK(tensekai_tsrm_probe_create(id),"create detached TSRM");
    isekai_mm_arm(NULL,NULL,0);
    CHECK(tensekai_tsrm_probe_select(id),"select detached TSRM");
    a->heap=zend_mm_get_heap();
    CHECK((uintptr_t)a->heap>=(uintptr_t)a->base&&(uintptr_t)a->heap<(uintptr_t)a->base+CAPACITY,"heap in arena");
    a->marker=id;
    a->verify_seed=mix64(UINT64_C(0x7ef105ac)^((uint64_t)owner_rank<<32)^(unsigned)id);
    SG(server_context)=&a->marker;
    SG(options)|=SAPI_OPTION_NO_CHDIR;
    SG(request_info).request_method="GET";
    SG(request_info).request_uri="/neutral";
    SG(request_info).argc=0;SG(request_info).argv=NULL;
    CHECK(php_request_startup()==SUCCESS,"request startup");
    SG(headers_sent)=1;SG(request_info).no_headers=1;
    // Exercise memory-limit updates on the custom heap with assertions
    // enabled as well as in release; the limit must remain functional.
    eval_ok("if(ini_set('memory_limit','32M')===false||ini_get('memory_limit')!=='32M')throw new Exception('memory limit');","custom heap memory limit");
    eval_ok("if(ini_set('precision','14')===false)throw new Exception('precision');","neutral precision");
    ZVAL_UNDEF(&a->callable);
    if(seed)seed();
    eval_ok(bootstrap,"bootstrap");
    if(function){CHECK(Z_ISUNDEF(a->callable),"unexpected callback registration");ZVAL_STRING(&a->callable,function);}
    else CHECK(Z_TYPE(a->callable)==IS_OBJECT&&zend_is_callable(&a->callable,0,NULL),"missing registered callback");
#ifdef TENSEKAI_PRODUCT_PROBE
    ZVAL_UNDEF(&a->standby_fiber);
    const char *preborn=getenv("TENSEKAI_CI_PREBORN_FIBER");
    if(product_snapshot_profile||(preborn&&!strcmp(preborn,"1"))){
        CHECK(!Z_ISUNDEF(a->callable)&&!EG(active_fiber),"preborn Fiber requires neutral callback owner");
        zval ignored;ZVAL_UNDEF(&ignored);
        object_init_ex(&a->standby_fiber,zend_ce_fiber);
        zend_call_method_with_1_params(Z_OBJ(a->standby_fiber),zend_ce_fiber,NULL,"__construct",&ignored,&a->callable);
        CHECK(!EG(exception),"preborn constructor");
        if(!Z_ISUNDEF(ignored))zval_ptr_dtor(&ignored);
        zend_fiber *f=(zend_fiber *)Z_OBJ(a->standby_fiber);
        CHECK(f->context.status==ZEND_FIBER_STATUS_INIT&&!f->context.stack&&GC_REFCOUNT(Z_OBJ(a->standby_fiber))==1,"preborn neutral Fiber");
    }
#endif
#ifdef TENSEKAI_PRODUCT_PROBE
    if(product_snapshot_profile){
        CHECK(!SG(request_info).request_body,"neutral bootstrap cannot retain SAPI input");
        tensei_native_session_capture(a);
        SG(post_read)=1;SG(read_post_bytes)=0;SG(request_info).content_length=0;
        a->regular_resource_floor=EG(regular_list).nNextFreeElement;
    }
#endif
    seal(a,id);
    if(mm_census||mm_split){a->mm_touched=calloc(CAPACITY/4096,1);a->mm_sealed=calloc(CAPACITY/4096,1);CHECK(a->mm_touched&&a->mm_sealed,"allocator census buffer");CHECK(tensei_mm_seal_pages(a->heap,a->base,CAPACITY,a->mm_sealed),"Z1 seal classifier");size_t counts[4]={0};for(size_t i=0;i<a->baseline/4096;i++)++counts[a->mm_sealed[i]];fprintf(stderr,"TENSEI_Z1_SEAL unknown=%zu metadata=%zu free=%zu allocated=%zu\n",counts[0],counts[1],counts[2],counts[3]);}
    #ifdef TENSEKAI_PRODUCT_PROBE
    if(!product_snapshot_profile&&prefix_mask&&getenv("TENSEI_PREFIX_NEGATIVE")){ 
#else
    if(prefix_mask&&getenv("TENSEI_PREFIX_NEGATIVE")){
#endif
        HashTable *ht=EG(zend_constants);
        zend_hash_extend(ht,ht->nTableSize*2,0);
        CHECK(false,"prefix forbidden resize unexpectedly returned");
    }
    CHECK(tensekai_tsrm_probe_select(-1),"root after capture");
}
static void create_with_boot(int id,const char *bootstrap,const char *function){
    create_with_seed(id,bootstrap,function,NULL);
}
static void create(int id){create_with_boot(id,boot,"snapshot_request");}
/* These modes operate only on the same committed anonymous arena.
 * No protection faults, hashes, approximate dirty detection, or untrusted
 * guesses. A byte-exact block equality test skips clean blocks. Bulk is
 * the minimal unconditional copy control. */
static void light_restore(arena *a,size_t len){
    size_t baseline_len=(a->baseline+4095)&~(size_t)4095;
    CHECK(baseline_len<=len,"light resident bounds");
    if(bulk_reset){
        memcpy(a->base,a->resident_image,a->baseline);
        resident_copied+=baseline_len/4096;
    }else{
        const size_t block=64*1024;
        for(size_t off=0;off<a->baseline;off+=block){
            size_t n=a->baseline-off<block?a->baseline-off:block;
            if(memcmp(a->base+off,a->resident_image+off,n)){
                // Coalesce the changed block, no per-page second comparison.
                memcpy(a->base+off,a->resident_image+off,n);
                resident_copied+=(n+4095)/4096;
            }
            resident_compared+=(n+4095)/4096;
        }
    }
    if(a->baseline<baseline_len)memset(a->base+a->baseline,0,baseline_len-a->baseline);
    if(len>baseline_len)CHECK(madvise(a->base+baseline_len,len-baseline_len,MADV_DONTNEED)==0,"light discard growth");
    // Complete independent comparison in correctness-only mode. Do not
    // run a redundant full comparison on every timed request.
    if(light_verify){
        CHECK(memcmp(a->base,a->resident_image,a->baseline)==0,"light full-image mismatch");
        ++light_checks;
    }
}
static void detail_step(unsigned i,uint64_t *t,size_t bytes){
    if(!epoch_detail||!restore_sample)return;
    uint64_t now=ns();step_ns[i]+=now-*t;step_bytes[i]+=bytes;++step_calls[i];*t=now;
}
static void restore_world(int id){
#ifdef TENSEKAI_PRODUCT_PROBE
    require_no_native_leases();
#endif
    arena *a=&worlds[id];
    CHECK(!EG(current_execute_data)&&!EG(exception),"idle discard");
    a->verify_this=tracked_verify||a->restore_seq==0||restore_verify_pick(a->restore_seq,a->verify_seed);
#ifdef TENSEKAI_PRODUCT_PROBE
    a->verify_this=a->verify_this||a->stream_started;
#endif
    ++a->restore_seq;
    uint64_t phase=restore_sample?ns():0,detail=phase;
    HashTable pcre_cache;
    CHECK(tensei_pcre_quiesce(&pcre_cache),"PCRE idle/cache boundary");detail_step(0,&detail,0);
    /* Native realpath entries must not outlive the detached Zend state. */
    if(realpath_cache_size()!=0)realpath_cache_clean();
    CHECK(realpath_cache_size()==0,"realpath cache ownership");
    // Private dirty pages revert to sealed file bytes (including zero tail).
    // No per-object traversal, allocator metadata reconstruction, or fork.
    // Restore the explicitly supported external regions before discarding
    // pages. A moved GC allocation is rejected, never resurrected.
    CHECK(isekai_gc_restore(a->gc_image),"GC buffer moved or active");detail_step(1,&detail,epoch_detail?isekai_gc_image_size(a->gc_image):0);
    CHECK(zend_hash_str_find_ptr(EG(ini_directives),"precision",sizeof("precision")-1)==a->precision_entry,"precision entry moved");
    *a->precision_entry=a->precision_image;detail_step(2,&detail,sizeof(a->precision_image));
    table_restore(0,&a->native_tables[0],CG(class_table));detail_step(3,&detail,a->native_tables[0].length);
    table_restore(1,&a->native_tables[1],CG(function_table));detail_step(4,&detail,a->native_tables[1].length);
    table_restore(2,&a->native_tables[2],EG(zend_constants));detail_step(5,&detail,a->native_tables[2].length);
    // Never restore stale map allocation metadata after a realloc. Its
    // current pointer/capacity remain owned by Zend. Static offset layout
    // cannot change after the snapshot in this experiment.
    CHECK(TENSEKAI_MAP_PTR_STATIC_SIZE==a->map_static_size,"map static layout changed");
    size_t map_last=CG(map_ptr_last),map_size=CG(map_ptr_size);
    void *map_real=CG(map_ptr_real_base),*map_base=CG(map_ptr_base);
    CHECK(map_last>=a->map_last&&map_last<=map_size,"map high water");
    CHECK(map_real||(!map_last&&!a->map_static_size),"map address");
    map_restore_exact(map_real,a->map_image,a->map_static_size+a->map_last,map_last-a->map_last);
    if(native_census){if(map_last>census_high[3])census_high[3]=map_last;census_tail[3]+=(map_last-a->map_last)*sizeof(void*);}
    detail_step(6,&detail,(a->map_static_size+map_last)*sizeof(void*));
    if(restore_sample){restore_native_ns+=ns()-phase;phase=ns();}
    size_t len=(a->used+4095)&~(size_t)4095;
    if(block_reset||bulk_reset){
        light_restore(a,len);
#ifdef TENSEKAI_CORE_EPOCH
    }else if(a->core_epoch){
        pr_epoch_stats before,after;
        CHECK(!pr_epoch_read_stats(a->core_epoch,&before),"core epoch prior stats");
        CHECK(!pr_epoch_restore(a->core_epoch,len),"core epoch restore");
        CHECK(!pr_epoch_read_stats(a->core_epoch,&after),"core epoch resulting stats");
        CHECK(after.restores==before.restores+1,"core epoch restore accounting");
        ++tracked_scans;
        tracked_pages+=after.dirty_pages-before.dirty_pages;
        tracked_ranges+=after.dirty_ranges-before.dirty_ranges;
        epoch_rearms+=after.rearms-before.rearms;
#endif
    }else if(a->uffd>=0){
        if(epoch_k)epoch_restore(a,len);else tracked_restore(a,len);
    }else if(a->resident_image){
        // Compare only committed bootstrap pages, copy changed pages, discard
        // post-bootstrap anonymous growth. No pointer/object walks.
        size_t baseline_len=(a->baseline+4095)&~(size_t)4095;
        CHECK(baseline_len<=len,"resident baseline bounds");
        for(size_t off=0;off<baseline_len;off+=4096){
            size_t bytes=a->baseline-off<4096?a->baseline-off:4096;
            if(memcmp(a->base+off,a->resident_image+off,bytes)){
                memcpy(a->base+off,a->resident_image+off,bytes);
                ++resident_copied;
            }
            ++resident_compared;
        }
        if(a->baseline<baseline_len)memset(a->base+a->baseline,0,baseline_len-a->baseline);
        if(len>baseline_len)CHECK(madvise(a->base+baseline_len,len-baseline_len,MADV_DONTNEED)==0,"discard resident growth");
    }else CHECK(madvise(a->base,len,MADV_DONTNEED)==0,"discard private pages");
    detail_step(7,&detail,0);
    if(restore_sample){restore_memory_ns+=ns()-phase;phase=ns();}
    a->used=a->baseline;
    CHECK(isekai_tsrm_restore(id,a->tsrm_image),"restore TSRM resource bytes");
    if(epoch_k&&a->verify_this)CHECK(isekai_tsrm_verify(id,a->tsrm_image),"epoch TSRM image bytes before live-cache rebind");
    tensei_pcre_restore_cache(&pcre_cache);
    CG(map_ptr_real_base)=map_real;CG(map_ptr_base)=map_base;
    CG(map_ptr_size)=map_size;CG(map_ptr_last)=map_last;
    CHECK(zend_mm_get_heap()==a->heap&&!strcmp(SG(request_info).request_uri,"/neutral"),"restored heap/SAPI");
    detail_step(8,&detail,epoch_detail?isekai_tsrm_image_size(a->tsrm_image):0);
    if(restore_sample){restore_context_ns+=ns()-phase;++restore_samples;}
    if(epoch_k&&a->verify_this){
        uint64_t t=ns();
        CHECK(!memcmp(a->track_base,a->resident_image,a->image_len),"epoch final full-image mismatch");
        for(size_t i=a->image_len;i<a->tracked_len;i++)CHECK(a->track_base[i]==0,"epoch final tail mismatch");
        prefix_verify(a);
#ifdef TENSEKAI_CORE_EPOCH
        if(a->core_epoch)CHECK(!pr_epoch_verify_idle(a->core_epoch),"core epoch final idle verification");
        else
#endif
        {
            size_t n=tracked_scan(a);epoch_bitmap(a,n);
            CHECK(!memcmp(a->epoch_seen,a->epoch_now,a->epoch_words*sizeof(uint64_t)),"epoch unexpected post-restore write");
        }
        for(int i=0;i<3;i++)CHECK(!memcmp(HT_GET_DATA_ADDR(a->native_tables[i].address),a->native_tables[i].data,a->native_tables[i].length),"epoch native table bytes");
        CHECK(a->precision_entry->value==a->precision_image.value&&a->precision_entry->modified==a->precision_image.modified,"epoch INI baseline");
        if(a->map_static_size+a->map_last)CHECK(!memcmp(map_real,a->map_image,(a->map_static_size+a->map_last)*sizeof(void*)),"epoch map baseline");
        for(size_t i=a->map_last;i<map_last;i++)CHECK(!((void**)map_real)[a->map_static_size+i],"epoch map tail");
        CHECK(isekai_gc_verify(a->gc_image),"epoch GC baseline");
        epoch_verify_ns+=ns()-t;++tracked_checks;
    }
    detail_step(9,&detail,0);
}
static void run(int id,int token,bool large,uint64_t *dispatch,uint64_t *reset){
    arena *a=&worlds[id];
    CHECK(tensekai_tsrm_probe_select(id),"select request");
    CHECK(zend_mm_get_heap()==a->heap&&SG(server_context)==&a->marker&&!strcmp(SG(request_info).request_uri,"/neutral"),"native baseline");
    SG(request_info).request_uri="/dirty";
    zval params[2],retval;ZVAL_LONG(&params[0],token);ZVAL_BOOL(&params[1],large);ZVAL_UNDEF(&retval);
    uint64_t start=ns();volatile int ok=0;
    mm_begin(a);
    zend_first_try{
        ok=call_user_function(EG(function_table),NULL,&a->callable,&retval,2,params)==SUCCESS&&!EG(exception)&&Z_TYPE(retval)==IS_LONG&&Z_LVAL(retval)==token;
    }zend_catch{ok=0;}zend_end_try();
    if(!ok&&EG(exception))fprintf(stderr,"ISEKAI_MEMORY_EXCEPTION class=%s token=%d\n",ZSTR_VAL(EG(exception)->ce->name),token);
    CHECK(ok,"mutate/verify PHP state");
    zval_ptr_dtor(&retval);
    mm_end(a);
    *dispatch+=ns()-start;
    start=ns();restore_world(id);*reset+=ns()-start;
    CHECK(tensekai_tsrm_probe_select(-1),"root after discard");
}
static void destroy_worlds_range(int width,int first){
    for(int i=width-1;i>=first;i--){
        arena *a=&worlds[i];
        CHECK(tensekai_tsrm_probe_select(i),"select for shutdown");
#ifdef TENSEKAI_CORE_EPOCH
        if(a->core_epoch){
            pr_epoch_stats stats;
            CHECK(!pr_epoch_read_stats(a->core_epoch,&stats)&&stats.restores>=128&&stats.rearms==stats.restores/128,"core epoch K128 boundary coverage");
            fprintf(stderr,"TENSEKAI_CORE_EPOCH_WORLD_OK owner=%u world=%d restores=%llu rearms=%llu\n",owner_rank,i,(unsigned long long)stats.restores,(unsigned long long)stats.rearms);
            pr_epoch_destroy(a->core_epoch);
        }
#endif
        tracked_release(a);
        prefix_unbind(a);
#ifdef TENSEKAI_PRODUCT_PROBE
        if(!Z_ISUNDEF(a->standby_fiber)){
            CHECK(((zend_fiber *)Z_OBJ(a->standby_fiber))->context.status==ZEND_FIBER_STATUS_INIT,"preborn shutdown boundary");
            zval_ptr_dtor(&a->standby_fiber);ZVAL_UNDEF(&a->standby_fiber);
        }
#endif
        zval_ptr_dtor(&a->callable);
#ifdef TENSEKAI_PRODUCT_PROBE
        if(product_snapshot_profile)php_free_shutdown_functions();
#endif
        php_request_shutdown(NULL);
        SG(server_context)=NULL;
        CHECK(tensekai_tsrm_probe_select(-1),"root for shutdown");
        CHECK(tensekai_tsrm_probe_destroy(i),"destroy TSRM");
        free(a->mm_sealed);free(a->mm_touched);free(a->tsrm_image);free(a->gc_image);free(a->map_image);for(int t=0;t<3;t++)free(a->native_tables[t].data);if(a->resident_image)CHECK(munmap((void*)a->resident_image,a->image_len)==0,"release resident image");CHECK(munmap(a->base-a->reserved_prefix,CAPACITY+a->reserved_prefix)==0,"release arena");close(a->fd);
    }
}
static void destroy_worlds(int width){destroy_worlds_range(width,0);}
static void *owner_main(void *arg){
    owner_job *job=arg;
    owner_rank=(unsigned)job->id;
    const char *mode=getenv("TENSEI_RESET_MODE");
    tracked_reset=mode&&(!strcmp(mode,"tracked")||!strcmp(mode,"tracked-verified"));
    tracked_verify=tracked_reset;
    epoch_config();
    block_reset=mode&&!strcmp(mode,"resident-block");
    bulk_reset=mode&&!strcmp(mode,"resident-bulk");
    light_verify=block_reset||bulk_reset;
    resident_reset=tracked_reset||block_reset||bulk_reset||(mode&&!strcmp(mode,"resident"));
    CHECK(!mode||resident_reset||!strcmp(mode,"cow"),"synthetic reset mode");
    (void)ts_resource(0);
    SG(options)|=SAPI_OPTION_NO_CHDIR;
    CHECK(php_request_startup()==SUCCESS,"owner root startup");
    void *root=tsrm_get_ls_cache(),*heap=zend_mm_get_heap();
    for(int i=0;i<job->width;i++)create(i);
    // Reject a foreign address/image even when this owner selects a local slot.
    if(job->width>1){
        CHECK(tensekai_tsrm_probe_select(0),"wrong image probe");
        CHECK(!isekai_tsrm_restore(0,worlds[1].tsrm_image),"wrong world image rejected");
        CHECK(tensekai_tsrm_probe_select(-1),"root after wrong image");
    }
    barrier(&ready);
    int n=atomic_fetch_add(&active,1)+1;
    int old=atomic_load(&peak);
    while(n>old&&!atomic_compare_exchange_weak(&peak,&old,n)){}
    // All owner threads must enter the live measurement region before any
    // begins dispatch; each owns its TSRM slots and never migrates a world.
    barrier(&ready);
    uint64_t start=ns();
    for(int g=0;g<job->rounds;g++)for(int j=0;j<job->width;j++){
        int i=g%2?job->width-1-j:j;
        run(i,1+job->id*1000000+g*job->width+i,g%32==0,&job->dispatch,&job->reset);
        CHECK(tsrm_get_ls_cache()==root&&zend_mm_get_heap()==heap,"owner root untouched");
    }
    job->elapsed=ns()-start;
    atomic_fetch_sub(&active,1);
    barrier(&finished);
    eval_ok("if(isset($GLOBALS['snapshot_obj'])||class_exists('SnapshotObject',false))throw new Exception('owner root polluted');","owner root check");
    if(tracked_reset){
        CHECK(tracked_scans==(uint64_t)job->width*job->rounds&&tracked_checks==tracked_scans&&tracked_pages>0,"tracked synthetic coverage");
        fprintf(stderr,"TENSEI_TRACKED_SYNTHETIC_OK scans=%llu checks=%llu pages=%llu ranges=%llu\n",(unsigned long long)tracked_scans,(unsigned long long)tracked_checks,(unsigned long long)tracked_pages,(unsigned long long)tracked_ranges);
    }
    if(epoch_k)fprintf(stderr,"TENSEI_EPOCH_SYNTHETIC_OK K=%u scans=%llu checks=%llu rearms=%llu peak=%llu\n",epoch_k,(unsigned long long)tracked_scans,(unsigned long long)tracked_checks,(unsigned long long)epoch_rearms,(unsigned long long)epoch_peak);
    if(light_verify){
        CHECK(light_checks==(uint64_t)job->width*job->rounds,"light synthetic coverage");
        fprintf(stderr,"TENSEI_LIGHT_SYNTHETIC_OK checks=%llu\n",(unsigned long long)light_checks);
    }
    if(prefix_mask){
        #ifdef TENSEKAI_CORE_EPOCH
        CHECK(prefix_checked>=tracked_checks,"core prefix synthetic coverage");
#else
        CHECK(prefix_checked>=tracked_checks&&prefix_copied>0,"prefix synthetic coverage");
#endif
        fprintf(stderr,"TENSEI_PREFIX_PROFILE owner=%u bytes=%llu copied=%llu checks=%llu\n",owner_rank,(unsigned long long)prefix_bytes,(unsigned long long)prefix_copied,(unsigned long long)prefix_checked);
    }
    destroy_worlds(job->width);
    php_request_shutdown(NULL);
    SG(server_context)=NULL;
    ts_free_thread();
    fprintf(stderr,"ISEKAI_MEMORY_OWNER_OK owner=%d worlds=%d requests=%d dispatch_mean_us=%.3f reset_mean_us=%.3f\n",
        job->id,job->width,job->width*job->rounds,(double)job->dispatch/(job->width*job->rounds)/1000,(double)job->reset/(job->width*job->rounds)/1000);
    return NULL;
}
int main(int argc,char **argv){
    int width=argc>1?atoi(argv[1]):2,rounds=argc>2?atoi(argv[2]):512,owners=argc>3?atoi(argv[3]):1;
    CHECK(width>=1&&width<=PROBE_WORLDS&&rounds>=1&&rounds<=100000&&owners>=1&&owners<=4,"bounds");
    CHECK(sysconf(_SC_PAGESIZE)==4096,"4k page size");
    php_embed_module.php_ini_ignore=1;
    CHECK(php_embed_init(1,argv)==SUCCESS,"embed startup");
    void *root=tsrm_get_ls_cache(),*heap=zend_mm_get_heap();
    CHECK(pthread_barrier_init(&ready,NULL,(unsigned)owners+1)==0,"ready barrier");
    CHECK(pthread_barrier_init(&finished,NULL,(unsigned)owners+1)==0,"finished barrier");
    owner_job jobs[4]={0};pthread_t threads[4];
    for(int i=0;i<owners;i++){
        jobs[i]=(owner_job){.id=i,.width=width,.rounds=rounds};
        CHECK(pthread_create(&threads[i],NULL,owner_main,&jobs[i])==0,"owner create");
    }
    barrier(&ready);barrier(&ready);
    uint64_t start=ns();
    barrier(&finished);
    uint64_t elapsed=ns()-start;
    CHECK(atomic_load(&peak)==owners&&atomic_load(&active)==0,"all owners entered and drained");
    uint64_t dispatch=0,reset=0;
    for(int i=0;i<owners;i++){
        CHECK(pthread_join(threads[i],NULL)==0,"owner join");
        dispatch+=jobs[i].dispatch;reset+=jobs[i].reset;
    }
    CHECK(pthread_barrier_destroy(&ready)==0&&pthread_barrier_destroy(&finished)==0,"barrier destroy");
    CHECK(tsrm_get_ls_cache()==root&&zend_mm_get_heap()==heap,"main root untouched");
    eval_ok("if(isset($GLOBALS['snapshot_obj'])||class_exists('SnapshotObject',false))throw new Exception('root polluted');","main root check");
    php_embed_shutdown();
    int total=width*rounds*owners;
    printf("ISEKAI_MEMORY_GATE_OK worlds=%d owners=%d requests=%d peak_owners=%d dispatch_mean_us=%.3f reset_mean_us=%.3f synthetic_ops_per_s=%.3f\n",
        width,owners,total,atomic_load(&peak),(double)dispatch/total/1000,(double)reset/total/1000,total*1e9/elapsed);
    return 0;
}

