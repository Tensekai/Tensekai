#!/usr/bin/env python3
"""Experimental PHP 8.5.13 SDK only; no changes to production allocator."""
import pathlib,re,sys
root=pathlib.Path(sys.argv[1])
version_id=int(re.search(r"(?m)^#define PHP_VERSION_ID (\d+)$",(root/"main/php_version.h").read_text()).group(1))
assert 80100 <= version_id < 80700, "unqualified PHP minor"
minor=version_id//100
p=root/'Zend/zend_alloc.c'
s=p.read_text()
marker='static void alloc_globals_ctor(zend_alloc_globals *alloc_globals)'
assert s.count(marker)==1
s=s.replace(marker,r'''
#ifdef ZTS
/* Only the owner creating a detached experimental world can arm a
 * custom chunk allocator. Root and all ordinary PHP heaps stay stock. */
ZEND_TLS const zend_mm_handlers *isekai_next_handlers;
ZEND_TLS void *isekai_next_data;
ZEND_TLS size_t isekai_next_data_size;
ZEND_API void isekai_mm_arm(const zend_mm_handlers *handlers,void *data,size_t size)
{
    isekai_next_handlers=handlers;
    isekai_next_data=data;
    isekai_next_data_size=size;
}
#endif
'''+marker)
old='alloc_globals->mm_heap = zend_mm_init();'
assert s.count(old)==1
s=s.replace(old,r'''
#ifdef ZTS
    if (isekai_next_handlers) {
        alloc_globals->mm_heap=zend_mm_startup_ex(isekai_next_handlers,isekai_next_data,isekai_next_data_size);
        if (!alloc_globals->mm_heap) abort();
        isekai_mm_arm(NULL,NULL,0);
    } else
#endif
    alloc_globals->mm_heap = zend_mm_init();''')
# PHP 8.5.13's custom-storage constructor omits the hard-limit fields
# initialized by zend_mm_init(). Restore identical defaults before any
# allocation or INI memory_limit update. Do not bypass debug assertions.
marker='ZEND_API zend_mm_heap *zend_mm_startup_ex('
assert s.count(marker)==1
prefix,tail=s.split(marker,1)
old='\theap->limit = ZEND_MM_LIMIT_MAX;\n\theap->overflow = 0;'
new='\theap->limit = ZEND_MM_LIMIT_MAX;\n\theap->hard_limit = ZEND_MM_LIMIT_MAX;\n\theap->hard_limit_percent = -1;\n\theap->overflow = 0;'
if minor == 801:
    # PHP 8.1 uses the original limit field and has no hard-limit members.
    legacy='\theap->limit = (size_t)Z_L(-1) >> 1;\n\theap->overflow = 0;'
    assert prefix.count(legacy)==1 and tail.count(legacy)==1
    assert 'hard_limit_percent' not in prefix
else:
    assert tail.count(old)==1,'custom heap memory limit initialization changed'
    tail=tail.replace(old,new,1)
s=prefix+marker+tail
# Upstream's custom-storage alignment assertion masks off every high
# address bit before comparing with the entire pointer. Check the actual
# alignment invariant instead, and allow NULL for failed allocations.
old='ZEND_ASSERT(((uintptr_t)((char*)ptr + (alignment-1)) & (alignment-1)) == (uintptr_t)ptr);'
new='ZEND_ASSERT(ptr == NULL || ZEND_MM_ALIGNED_OFFSET(ptr, alignment) == 0);'
if minor in (801,802):
    old=old.replace('uintptr_t','zend_uintptr_t')
assert s.count(old)==1,'custom chunk alignment assertion changed'
s=s.replace(old,new)
p.write_text(s)

p=root/'TSRM/TSRM.c';s=p.read_text()
marker='/* fetches the requested resource for the current thread */'
assert s.count(marker)==1 and 'probe_slots[TENSEKAI_TSRM_CAPACITY]' in s
s=s.replace(marker,r'''
/* This snapshot owns copies of the registered TSRM resource bytes only.
 * It is NOT a recursive snapshot of arbitrary native allocations or OS
 * resources. The caller must prove that all mutable referents are in its
 * private arena and that no active PHP frame remains. */
typedef struct {
    tsrm_tls_entry *entry;
    int count;
    size_t total;
    unsigned char bytes[];
} isekai_tsrm_image;
TSRM_API void *isekai_tsrm_capture(int slot)
{
    if(slot<0||slot>=TENSEKAI_TSRM_CAPACITY||!probe_slots[slot]||
        tsrm_tls_get()!=probe_slots[slot]||id_count!=probe_resource_count)return NULL;
    tsrm_tls_entry *entry=probe_slots[slot];
    size_t total=0;
    for(int i=0;i<id_count;i++)if(!resource_types_table[i].done){
        if(!entry->storage[i]||resource_types_table[i].size>SIZE_MAX-total)return NULL;
        total+=resource_types_table[i].size;
    }
    if(total>SIZE_MAX-sizeof(isekai_tsrm_image))return NULL;
    isekai_tsrm_image *im=malloc(sizeof(*im)+total);
    if(!im)return NULL;
    im->entry=entry;im->count=id_count;im->total=total;
    size_t pos=0;
    for(int i=0;i<id_count;i++)if(!resource_types_table[i].done){
        size_t n=resource_types_table[i].size;
        memcpy(im->bytes+pos,entry->storage[i],n);pos+=n;
    }
    return im;
}
TSRM_API size_t isekai_tsrm_image_size(void *image)
{
    return image?((isekai_tsrm_image*)image)->total:0;
}
TSRM_API int isekai_tsrm_restore(int slot,void *image)
{
    isekai_tsrm_image *im=image;
    if(!im||slot<0||slot>=TENSEKAI_TSRM_CAPACITY||!probe_slots[slot]||
       im->entry!=probe_slots[slot]||tsrm_tls_get()!=im->entry||
       im->count!=id_count||id_count!=probe_resource_count)return 0;
    size_t pos=0;
    for(int i=0;i<id_count;i++)if(!resource_types_table[i].done){
        size_t n=resource_types_table[i].size;
        if(!im->entry->storage[i]||n>im->total-pos)return 0;
        memcpy(im->entry->storage[i],im->bytes+pos,n);pos+=n;
    }
    return pos==im->total;
}
TSRM_API int isekai_tsrm_verify(int slot,void *image)
{
    isekai_tsrm_image *im=image;
    if(!im||slot<0||slot>=TENSEKAI_TSRM_CAPACITY||im->entry!=probe_slots[slot]||
       tsrm_tls_get()!=im->entry||im->count!=id_count)return 0;
    size_t pos=0;
    for(int i=0;i<id_count;i++)if(!resource_types_table[i].done){
        size_t n=resource_types_table[i].size;
        if(pos>im->total||n>im->total-pos||memcmp(im->entry->storage[i],im->bytes+pos,n))return 0;
        pos+=n;
    }
    return pos==im->total;
}

'''+marker)
p.write_text(s)
print('ISEKAI_MEMORY_SNAPSHOT_SDK_PATCH_OK')

# GC's roots are allocated with persistent malloc, outside ZendMM. For
# this limited fixture capture the live prefix and require the buffer
# address/capacity to remain fixed. Reallocation invalidates the world,
# so reject it before any heap/TSRM rollback. No production fallback.
p=root/'Zend/zend_gc.c';s=p.read_text()
marker='void gc_reset(void)'
assert s.count(marker)==1
s=s.replace(marker,r'''
typedef struct {
    gc_root_buffer *address;
    uint32_t capacity;
    uint32_t count;
    gc_root_buffer entries[];
} isekai_gc_image;
ZEND_API void *isekai_gc_capture(void)
{
    if (!GC_G(buf) || GC_G(gc_active) || GC_G(dtor_fiber) ||
        GC_G(first_unused) > GC_G(buf_size)) return NULL;
    uint32_t n=GC_G(first_unused);
    isekai_gc_image *im=malloc(sizeof(*im)+(size_t)n*sizeof(gc_root_buffer));
    if(!im)return NULL;
    im->address=GC_G(buf);im->capacity=GC_G(buf_size);im->count=n;
    memcpy(im->entries,im->address,(size_t)n*sizeof(gc_root_buffer));
    return im;
}
ZEND_API int isekai_gc_restore(void *image)
{
    isekai_gc_image *im=image;
    if(!im||GC_G(buf)!=im->address||GC_G(buf_size)!=im->capacity||
       GC_G(gc_active)||GC_G(dtor_fiber)||im->count>im->capacity)return 0;
    memcpy(im->address,im->entries,(size_t)im->count*sizeof(gc_root_buffer));
    return 1;
}
ZEND_API size_t isekai_gc_image_size(void *image)
{
    isekai_gc_image *im=image;return im?(size_t)im->count*sizeof(gc_root_buffer):0;
}
ZEND_API int isekai_gc_verify(void *image)
{
    isekai_gc_image *im=image;
    return im&&GC_G(buf)==im->address&&GC_G(buf_size)==im->capacity&&
        !GC_G(gc_active)&&!GC_G(dtor_fiber)&&im->count<=im->capacity&&
        !memcmp(im->address,im->entries,(size_t)im->count*sizeof(gc_root_buffer));
}
'''+marker)
if minor <= 803:
    original=p.read_text()
    assert 'dtor_fiber' not in original and 'zend_fiber_switch_block();' in original and 'zend_fiber_switch_unblock();' in original
    assert s.count('GC_G(dtor_fiber)')==3
    s=s.replace(' || GC_G(dtor_fiber)','').replace('||GC_G(dtor_fiber)','').replace('&&!GC_G(dtor_fiber)','')
p.write_text(s)
print('TENSEI_EXTERNAL_GC_IMAGE_PATCH_OK')

# PCRE's compiled code/cache is persistent, but named-capture tables
# point into request ZendMM. Standard PCRE RSHUTDOWN clears those pointers.
# Preserve the live persistent cache header across TSRM rollback; clear
# request-local subpattern tables while their arena is still mapped.
if minor <= 803:
    p=root/'ext/pcre/php_pcre.h';s=p.read_text()
    old='\tHashTable pcre_cache;'
    assert s.count(old)==1 and 'per_request_cache' in s
    p.write_text(s.replace(old,old+'\n\tuint32_t tensei_refs;'))
    p=root/'ext/pcre/php_pcre.c';s=p.read_text()
    # These versions build and free named capture tables locally per call.
    # Preserve their persistent compiled cache only for persistent SAPIs.
    assert 'subpats_table;' not in s and 'subpat_names = make_subpats_table(' in s
    marker='static PHP_RSHUTDOWN_FUNCTION(pcre)\n{'
    assert s.count(marker)==1
    s=s.replace(marker,r'''
PHPAPI int tensei_pcre_quiesce(HashTable *image)
{
    if(!image||PCRE_G(per_request_cache)||mdata_used||PCRE_G(tensei_refs))return 0;
    *image=PCRE_G(pcre_cache);
    return 1;
}
PHPAPI void tensei_pcre_restore_cache(const HashTable *image)
{
    PCRE_G(pcre_cache)=*image;
}
'''+marker)
    init='pcre_globals->per_request_cache = strcmp(sapi_module.name, "cli") == 0;'
    assert s.count(init)==1
    s=s.replace(init,init+'\n\tpcre_globals->tensei_refs=0;')
    assert s.count('pce->refcount++;')==6 and s.count('pce->refcount--;')==6
    s=s.replace('pce->refcount++;','pce->refcount++; PCRE_G(tensei_refs)++;')
    s=s.replace('pce->refcount--;','pce->refcount--; ZEND_ASSERT(PCRE_G(tensei_refs)>0); PCRE_G(tensei_refs)--;')
    p.write_text(s)
    print('TENSEI_PCRE_LEGACY_PERSISTENT_CACHE_PATCH_OK')
else:
    p=root/'ext/pcre/php_pcre.c';s=p.read_text()
    marker='static PHP_RSHUTDOWN_FUNCTION(pcre)\n{'
    assert s.count(marker)==1
    s=s.replace(marker,r'''
PHPAPI int tensei_pcre_quiesce(HashTable *image)
{
    pcre_cache_entry *pce;
    if(!image||mdata_used||PCRE_G(tensei_refs))return 0;
    while((pce=PCRE_G(tensei_named_head))!=NULL){
        if(!pce->subpats_table||pce->refcount)return 0;
        tensei_named_unlink(pce);
        free_subpats_table(pce->subpats_table,pce->capture_count+1);
        pce->subpats_table=NULL;
    }
    *image=PCRE_G(pcre_cache);
    return 1;
}
PHPAPI void tensei_pcre_restore_cache(const HashTable *image)
{
    PCRE_G(pcre_cache)=*image;
}
'''+marker)
    p.write_text(s)
    print('TENSEI_PCRE_CACHE_BOUNDARY_PATCH_OK')

    # PCRE compiled patterns remain native/persistent; only the intrusive list
    # of touched named-capture records needs cleanup. Track every refcount
    # increment/decrement (including public APIs) to retain the idle guard.
    p=root/'ext/pcre/php_pcre.h';s=p.read_text()
    old='\tHashTable pcre_cache;'
    assert s.count(old)==1
    s=s.replace(old,old+'\n\tpcre_cache_entry *tensei_named_head;\n\tuint32_t tensei_refs;')
    p.write_text(s)
    p=root/'ext/pcre/php_pcre.c';s=p.read_text()
    def once(a,b):
        global s
        assert s.count(a)==1,a
        s=s.replace(a,b)
    once('\tuint32_t refcount;','\tuint32_t refcount;\n\tpcre_cache_entry *tensei_next;\n\tpcre_cache_entry **tensei_prev;')
    once('static void php_free_pcre_cache(zval *data)',r'''
static void tensei_named_unlink(pcre_cache_entry *pce)
{
    if(!pce->tensei_prev)return;
    *pce->tensei_prev=pce->tensei_next;
    if(pce->tensei_next)pce->tensei_next->tensei_prev=pce->tensei_prev;
    pce->tensei_prev=NULL;pce->tensei_next=NULL;
}
static void tensei_named_link(pcre_cache_entry *pce)
{
    ZEND_ASSERT(!pce->tensei_prev);
    pce->tensei_next=PCRE_G(tensei_named_head);
    pce->tensei_prev=&PCRE_G(tensei_named_head);
    if(pce->tensei_next)pce->tensei_next->tensei_prev=&pce->tensei_next;
    PCRE_G(tensei_named_head)=pce;
}
static void php_free_pcre_cache(zval *data)''')
    once('\tif (!pce) return;','\tif (!pce) return;\n\ttensei_named_unlink(pce);')
    once('\tzend_hash_init(&pcre_globals->pcre_cache, 0, NULL, php_free_pcre_cache, 1);',
    '\tzend_hash_init(&pcre_globals->pcre_cache, 0, NULL, php_free_pcre_cache, 1);\n\tpcre_globals->tensei_named_head=NULL;\n\tpcre_globals->tensei_refs=0;')
    once('\tnew_entry.refcount = 0;','\tnew_entry.refcount = 0;\n\tnew_entry.tensei_next=NULL;\n\tnew_entry.tensei_prev=NULL;')
    once('\t\tpce->subpats_table = make_subpats_table(name_cnt, pce);','\t\tpce->subpats_table = make_subpats_table(name_cnt, pce);\n\t\tif(pce->subpats_table)tensei_named_link(pce);')
    once('\t\t\tfree_subpats_table(pce->subpats_table, pce->capture_count + 1);\n\t\t\tpce->subpats_table = NULL;',
    '\t\t\ttensei_named_unlink(pce);\n\t\t\tfree_subpats_table(pce->subpats_table, pce->capture_count + 1);\n\t\t\tpce->subpats_table = NULL;')
    assert s.count('pce->refcount++;')==7 and s.count('pce->refcount--;')==7
    s=s.replace('pce->refcount++;','pce->refcount++; PCRE_G(tensei_refs)++;')
    s=s.replace('pce->refcount--;','pce->refcount--; ZEND_ASSERT(PCRE_G(tensei_refs)>0); PCRE_G(tensei_refs)--;')
    p.write_text(s)
    print('TENSEI_PCRE_TOUCHED_CACHE_PATCH_OK')

# N1 experimental symbol table backing; pinned PHP 8.5.13 only.
p=root/'Zend/zend_hash.c';s=p.read_text()
marker='#define HT_ASSERT_RC1(ht)'
assert s.count(marker)==1
s=s.replace(marker,r'''
#ifdef ZTS
typedef struct { void *base; size_t size; } tensei_hash_region;
enum { TENSEI_HASH_REGION_CAPACITY = 32 * 3 };
ZEND_TLS tensei_hash_region tensei_hash_regions[TENSEI_HASH_REGION_CAPACITY];
ZEND_TLS uintptr_t tensei_hash_low,tensei_hash_high;
static void tensei_hash_bounds(void)
{
    tensei_hash_low=UINTPTR_MAX;tensei_hash_high=0;
    for(unsigned i=0;i<TENSEI_HASH_REGION_CAPACITY;i++)if(tensei_hash_regions[i].base){
        uintptr_t a=(uintptr_t)tensei_hash_regions[i].base,b=a+tensei_hash_regions[i].size;
        if(a<tensei_hash_low)tensei_hash_low=a;
        if(b>tensei_hash_high)tensei_hash_high=b;
    }
}
static zend_always_inline void tensei_hash_guard(const void *p)
{
    uintptr_t a=(uintptr_t)p;
    if(UNEXPECTED(a>=tensei_hash_low&&a<tensei_hash_high)){
        for(unsigned i=0;i<TENSEI_HASH_REGION_CAPACITY;i++)if(tensei_hash_regions[i].base&&
            a>=(uintptr_t)tensei_hash_regions[i].base&&
            a-(uintptr_t)tensei_hash_regions[i].base<tensei_hash_regions[i].size){
            fprintf(stderr,"TENSEI_PREFIX_REFUSE_RESIZE_OR_FREE\n");fflush(stderr);
            abort();
        }
    }
}
ZEND_API void *tensei_hash_bind(HashTable *ht,void *dest,size_t size)
{
    if(!ht||!dest||!HT_IS_INITIALIZED(ht)||HT_IS_PACKED(ht)||
       !(GC_FLAGS(ht)&IS_ARRAY_PERSISTENT)||size!=HT_SIZE(ht)||
       HT_USED_SIZE(ht)>size||((uintptr_t)dest&4095))return NULL;
    for(unsigned i=0;i<TENSEI_HASH_REGION_CAPACITY;i++)if(!tensei_hash_regions[i].base){
        void *old=HT_GET_DATA_ADDR(ht);
        if(!old||old==dest)return NULL;
        memset(dest,0,size);memcpy(dest,old,HT_USED_SIZE(ht));
        HT_SET_DATA_ADDR(ht,dest);memset(old,0xa5,size);
        tensei_hash_regions[i]=(tensei_hash_region){dest,size};
        tensei_hash_bounds();return old;
    }
    return NULL;
}
ZEND_API int tensei_hash_unbind(HashTable *ht,void *dest,void *old,size_t size)
{
    if(!ht||!old||!dest||!HT_IS_INITIALIZED(ht)||HT_IS_PACKED(ht)||
       !(GC_FLAGS(ht)&IS_ARRAY_PERSISTENT)||size!=HT_SIZE(ht)||HT_GET_DATA_ADDR(ht)!=dest)return 0;
    for(unsigned i=0;i<TENSEI_HASH_REGION_CAPACITY;i++)if(tensei_hash_regions[i].base==dest&&tensei_hash_regions[i].size==size){
        memcpy(old,dest,size);HT_SET_DATA_ADDR(ht,old);
        tensei_hash_regions[i]=(tensei_hash_region){0};
        tensei_hash_bounds();return 1;
    }
    return 0;
}
#else
#define tensei_hash_guard(p) ((void)0)
#endif

'''+marker)
old='void *new_data, *old_data = HT_GET_DATA_ADDR(ht);'
assert s.count(old)==5,'mixed resize sites changed'
s=s.replace(old,old+'\n\ttensei_hash_guard(old_data);')
import re
s,n=re.subn(r'(?m)^([ \t]*)(void \*new(?:Data|_data) = fperealloc2\(HT_GET_DATA_ADDR\(ht\),)',r'\1tensei_hash_guard(HT_GET_DATA_ADDR(ht));\n\1\2',s)
if minor == 801:
    assert n==0
    s,n=re.subn(r'(?m)^([ \t]*)(HT_SET_DATA_ADDR\(ht, perealloc2\(HT_GET_DATA_ADDR\(ht\),)',r'\1tensei_hash_guard(HT_GET_DATA_ADDR(ht));\n\1\2',s)
assert n==2,'packed grow sites changed'
s,n=re.subn(r'(?m)^([ \t]*)((?:pefree|efree)\(HT_GET_DATA_ADDR\(ht\)[^;\n]*;)',r'\1tensei_hash_guard(HT_GET_DATA_ADDR(ht));\n\1\2',s)
assert n==4,'hash destroy sites changed'
p.write_text(s)

# Z0 small-bin and large-run diagnostic observations. Callback and data
# are thread-local and outside snapshot storage. No allocation semantics
# change; all final comparisons/rollback still use the authoritative WP.
p=root/'Zend/zend_alloc.c';s=p.read_text()
marker='static zend_always_inline void *zend_mm_alloc_large_ex('
assert s.count(marker)==1
s=s.replace(marker,r'''
#ifdef ZTS
typedef void (*tensei_mm_observer)(void*,unsigned,void*,size_t,unsigned);
ZEND_TLS zend_mm_heap *tensei_observed_heap;
ZEND_TLS tensei_mm_observer tensei_observer;
ZEND_TLS void *tensei_observer_data;
ZEND_API void tensei_mm_observe(zend_mm_heap *heap,tensei_mm_observer fn,void *data)
{
    tensei_observed_heap=heap;tensei_observer=fn;tensei_observer_data=data;
}
static zend_always_inline void tensei_mm_note(zend_mm_heap *heap,unsigned op,void *ptr,size_t bytes,unsigned bin)
{
    if(UNEXPECTED(tensei_observer&&heap==tensei_observed_heap))tensei_observer(tensei_observer_data,op,ptr,bytes,bin);
}
#else
#define tensei_mm_note(h,o,p,s,b) ((void)0)
#endif
'''+marker)
# Large allocation uses the same helper, with class 31.
a=s.index('static zend_always_inline void *zend_mm_alloc_large_ex(')
b=s.index('static zend_never_inline void *zend_mm_alloc_large(',a)
part=s[a:b];assert part.count('\treturn ptr;')==1
part=part.replace('\treturn ptr;','\ttensei_mm_note(heap,0,ptr,(size_t)pages_count*ZEND_MM_PAGE_SIZE,31);\n\treturn ptr;')
s=s[:a]+part+s[b:]
old='\tzend_mm_free_pages(heap, chunk, page_num, pages_count);'
# restrict to the large free helper
a=s.index('static zend_always_inline void zend_mm_free_large(')
b=s.index('/**************/',a)
part=s[a:b];assert part.count(old)==1
part=part.replace(old,'\ttensei_mm_note(heap,1,(char*)chunk+(size_t)page_num*ZEND_MM_PAGE_SIZE,(size_t)pages_count*ZEND_MM_PAGE_SIZE,31);\n'+old)
s=s[:a]+part+s[b:]
old='\t/* return first element */\n\treturn bin;'
assert s.count(old)==1
s=s.replace(old,'\t/* return first element */\n\ttensei_mm_note(heap,2,bin,bin_data_size[bin_num],bin_num);\n\treturn bin;')
old='\t\theap->free_slot[bin_num] = zend_mm_get_next_free_slot(heap, bin_num, p);\n\t\treturn p;'
if minor <= 803:
    old=old.replace('zend_mm_get_next_free_slot(heap, bin_num, p)','p->next_free_slot')
assert s.count(old)==1
s=s.replace(old,old.replace('\t\treturn p;','\t\ttensei_mm_note(heap,0,p,bin_data_size[bin_num],bin_num);\n\t\treturn p;'))
old='\tp = (zend_mm_free_slot*)ptr;\n\tzend_mm_set_next_free_slot'
if minor == 806:
    # Keep the newer upstream heap protection/double-free check before
    # recording the free; do not move or remove the check.
    a=s.index('static zend_always_inline void zend_mm_free_small(')
    b=s.index('/********/',a)
    part=s[a:b]
    old='\tzend_mm_set_next_free_slot(heap, bin_num, p, heap->free_slot[bin_num]);'
    assert part.count(old)==1 and 'zend_mm_panic("zend_mm_heap corrupted (double free)")' in part
    part=part.replace(old,'\ttensei_mm_note(heap,1,ptr,bin_data_size[bin_num],bin_num);\n'+old)
    s=s[:a]+part+s[b:]
else:
    if minor <= 803:
        old=old.replace('zend_mm_set_next_free_slot','p->next_free_slot = heap->free_slot[bin_num];')
    assert s.count(old)==1
    s=s.replace(old,'\ttensei_mm_note(heap,1,ptr,bin_data_size[bin_num],bin_num);\n'+old)
a=s.index('static zend_always_inline void *zend_mm_realloc_heap(')
b=s.index('\tpage_offset = ZEND_MM_ALIGNED_OFFSET(ptr, ZEND_MM_CHUNK_SIZE);',a)
s=s[:b]+'\ttensei_mm_note(heap,3,ptr,0,31);\n'+s[b:]
p.write_text(s)

# Z1a: seal-time page ownership census. Free-map classification only;
# never changes allocator behavior or permits skipping rollback.
p=root/'Zend/zend_alloc.c';s=p.read_text()
s+=r'''
#ifdef ZTS
ZEND_API int tensei_mm_seal_pages(zend_mm_heap *heap, void *base, size_t capacity, unsigned char *classes)
{
    if(!heap||!heap->main_chunk||!base||!classes||capacity%ZEND_MM_CHUNK_SIZE)return 0;
    memset(classes,0,capacity/ZEND_MM_PAGE_SIZE);
    zend_mm_chunk *c=heap->main_chunk;
    size_t seen=0;
    do {
        uintptr_t q=(uintptr_t)c,b=(uintptr_t)base;
        if(q<b||q-b>capacity-ZEND_MM_CHUNK_SIZE||(q-b)%ZEND_MM_CHUNK_SIZE||c->heap!=heap||++seen>capacity/ZEND_MM_CHUNK_SIZE)return 0;
        size_t off=(q-b)/ZEND_MM_PAGE_SIZE;
        unsigned free_count=0;
        for(unsigned i=0;i<ZEND_MM_PAGES;i++){
            if(classes[off+i])return 0;
            int used=zend_mm_bitset_is_set(c->free_map,i);
            if(!used)++free_count;
            classes[off+i]=i<ZEND_MM_FIRST_PAGE?1:!used?2:3;
        }
        if(free_count!=c->free_pages)return 0;
        c=c->next;
        if(!c)return 0;
    }while(c!=heap->main_chunk);
    return 1;
}
#endif
'''
p.write_text(s)

# Z1b.1: experimental small-bin separation. Full snapshot restore remains
# authoritative. Quarantine frees of seal-allocated small slots until rollback.
p=root/'Zend/zend_alloc.c';s=p.read_text()
marker='static zend_always_inline void zend_mm_free_small('
assert s.count(marker)==1
s=s.replace(marker,r'''
#ifdef ZTS
ZEND_TLS zend_mm_heap *tensei_split_heap;
ZEND_TLS uintptr_t tensei_split_base;
ZEND_TLS size_t tensei_split_capacity;
ZEND_TLS const unsigned char *tensei_split_classes;
ZEND_API int tensei_mm_split_begin(zend_mm_heap *heap,void *base,size_t capacity,const unsigned char *classes)
{
    if(!heap||!base||!classes||tensei_split_heap||capacity<ZEND_MM_CHUNK_SIZE)return 0;
    tensei_split_heap=heap;tensei_split_base=(uintptr_t)base;
    tensei_split_capacity=capacity;tensei_split_classes=classes;
    memset(heap->free_slot,0,sizeof(heap->free_slot));
    return 1;
}
ZEND_API int tensei_mm_split_end(zend_mm_heap *heap)
{
    if(heap!=tensei_split_heap)return 0;
    tensei_split_heap=NULL;tensei_split_classes=NULL;
    return 1;
}
static zend_always_inline int tensei_split_quarantine(zend_mm_heap *heap,void *ptr)
{
    uintptr_t q=(uintptr_t)ptr;
    return UNEXPECTED(heap==tensei_split_heap&&q>=tensei_split_base&&
        q-tensei_split_base<tensei_split_capacity&&
        tensei_split_classes[(q-tensei_split_base)/ZEND_MM_PAGE_SIZE]==3);
}
#else
#define tensei_split_quarantine(h,p) 0
#endif
'''+marker)
if minor == 806:
    old='\ttensei_mm_note(heap,1,ptr,bin_data_size[bin_num],bin_num);\n\tzend_mm_set_next_free_slot'
    assert s.count(old)==1
    s=s.replace(old,old.replace('\n\tzend_mm_set_next_free_slot','\n\tif (tensei_split_quarantine(heap,ptr)) return;\n\tzend_mm_set_next_free_slot'))
else:
    old='\ttensei_mm_note(heap,1,ptr,bin_data_size[bin_num],bin_num);\n\tp = (zend_mm_free_slot*)ptr;'
    assert s.count(old)==1
    s=s.replace(old,old.replace('\n\tp =','\n\tif (tensei_split_quarantine(heap,ptr)) return;\n\tp ='))
p.write_text(s)

# Z1b.2: quarantine seal-owned large runs, including realloc shrink/grow.
# Keep full rollback; do not change huge allocation semantics.
p=root/'Zend/zend_alloc.c';s=p.read_text()
a=s.index('#ifdef ZTS\nZEND_TLS zend_mm_heap *tensei_split_heap;')
b=s.index('static zend_always_inline void zend_mm_free_small(',a)
block=s[a:b];s=s[:a]+s[b:]
marker='static zend_always_inline void zend_mm_free_large('
assert s.count(marker)==1
s=s.replace(marker,block+marker)
a=s.index(marker);b=s.index('/**************/',a)
part=s[a:b]
old='\tzend_mm_free_pages(heap, chunk, page_num, pages_count);'
assert part.count(old)==1
part=part.replace(old,'\tif (tensei_split_quarantine(heap,(char*)chunk+(size_t)page_num*ZEND_MM_PAGE_SIZE)) return;\n'+old)
s=s[:a]+part+s[b:]
a=s.index('static zend_always_inline void *zend_mm_realloc_heap(')
b=s.index('/*********************/',a)
part=s[a:b]
old='if (size > ZEND_MM_MAX_SMALL_SIZE && size <= ZEND_MM_MAX_LARGE_SIZE) {'
assert part.count(old)==1
part=part.replace(old,'if (!tensei_split_quarantine(heap,ptr) && size > ZEND_MM_MAX_SMALL_SIZE && size <= ZEND_MM_MAX_LARGE_SIZE) {')
s=s[:a]+part+s[b:]
p.write_text(s)


# SQL scheduler experiment: retain only an anonymous native stack mapping
# per owner/world. The raw mapping and a native stack descriptor now live
# on the owner through startup/drain; VM stack/fcontext remain Zend-owned
# and are initialized normally for every request. Reclaim only after ordinary
# off-stack destroy; discard every usable page and clear the descriptor.
# Retain PROT_NONE guards and no live Zend pointers across requests.
p=root/'Zend/zend_fibers.c';s=p.read_text()
# Guard the stock public C resume ABI used by the preborn candidate.
if minor <= 803:
    assert s.count('static zend_always_inline zend_fiber_transfer zend_fiber_resume(zend_fiber *fiber, zval *value, bool exception)')==1
    assert s.count('ZEND_METHOD(Fiber, resume)')==1
else:
    assert s.count('ZEND_API void zend_fiber_resume(zend_fiber *fiber, zval *value, zval *return_value)')==1
marker='struct _zend_fiber_stack {'
assert s.count(marker)==1
s=s.replace(marker,r'''
#if defined(__linux__) && defined(ZTS) && !defined(__SANITIZE_ADDRESS__) && !BOOST_CONTEXT_SHADOW_STACK
#define ISEKAI_STACK_CACHE 1
#endif
struct _zend_fiber_stack {
#ifdef ISEKAI_STACK_CACHE
    int isekai_slot;
#endif''')
marker='static zend_fiber_stack *zend_fiber_stack_allocate(size_t size)'
assert s.count(marker)==1
s=s.replace(marker,r'''
#ifdef ISEKAI_STACK_CACHE
/* Bound by the qualified scheduler's maximum width.  No allocation,
 * cached data, or request metadata is shared between worlds/threads. */
typedef struct {
    void *base;
    size_t size;
    bool active;
    zend_fiber_stack descriptor;
} isekai_fiber_raw_stack;
ZEND_TLS isekai_fiber_raw_stack isekai_fiber_stacks[32];
ZEND_TLS zend_fiber_context *isekai_fiber_expected;
ZEND_TLS unsigned isekai_fiber_expected_slot;
ZEND_TLS uint64_t isekai_fiber_stack_hits;
ZEND_API int isekai_fiber_stack_arm(unsigned slot,zend_fiber_context *expected)
{
    if(slot>=32||!expected||isekai_fiber_expected||isekai_fiber_stacks[slot].active)return 0;
    isekai_fiber_expected_slot=slot;isekai_fiber_expected=expected;
    return 1;
}
ZEND_API int isekai_fiber_stack_disarm(void)
{
    /* A mismatched/nested Fiber must never consume the arm. */
    if(isekai_fiber_expected){isekai_fiber_expected=NULL;return 0;}
    return 1;
}
ZEND_API int isekai_fiber_stack_idle(unsigned slot)
{
    return slot<32&&!isekai_fiber_expected&&!isekai_fiber_stacks[slot].active;
}
ZEND_API int isekai_fiber_stack_drain(uint64_t *hits)
{
    if(isekai_fiber_expected)return 0;
    for(unsigned i=0;i<32;i++){
        isekai_fiber_raw_stack *e=&isekai_fiber_stacks[i];
        if(e->active)return 0;
        if(e->base&&munmap(e->base,e->size)!=0)return 0;
        e->base=NULL;e->size=0;
        memset(&e->descriptor,0,sizeof(e->descriptor));
    }
    *hits=isekai_fiber_stack_hits;isekai_fiber_stack_hits=0;
    return 1;
}
#else
ZEND_API int isekai_fiber_stack_arm(unsigned slot,zend_fiber_context *expected){(void)slot;(void)expected;return 0;}
ZEND_API int isekai_fiber_stack_disarm(void){return 0;}
ZEND_API int isekai_fiber_stack_idle(unsigned slot){(void)slot;return 0;}
ZEND_API int isekai_fiber_stack_drain(uint64_t *hits){(void)hits;return 0;}
#endif

static zend_fiber_stack *zend_fiber_stack_allocate(size_t size,int isekai_slot)''')
a=s.index('static zend_fiber_stack *zend_fiber_stack_allocate(size_t size,int isekai_slot)')
b=s.index('static void zend_fiber_stack_free',a)
part=s[a:b]
old='\tpointer = mmap(NULL, alloc_size, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANONYMOUS | MAP_STACK, -1, 0);'
assert part.count(old)==1
part=part.replace(old,r'''
#ifdef ISEKAI_STACK_CACHE
    isekai_fiber_raw_stack *cache=isekai_slot>=0?&isekai_fiber_stacks[isekai_slot]:NULL;
    pointer=NULL;
    if(cache&&cache->base){
        ZEND_ASSERT(!cache->active);
        if(cache->size==alloc_size){
            pointer=cache->base;
            isekai_fiber_stack_hits++;
        }else{
            if(munmap(cache->base,cache->size)!=0)abort();
            cache->base=NULL;cache->size=0;
        }
    }
    if(!pointer){
#endif
'''+old)
old='\t\tmunmap(pointer, alloc_size);\n\t\treturn NULL;\n\t}\n# endif\n#endif'
assert part.count(old)==1
part=part.replace(old,r'''		munmap(pointer, alloc_size);
		return NULL;
	}
# endif
#ifdef ISEKAI_STACK_CACHE
    } /* fresh mapping (stock guard/name/THP setup) */
    if(cache){
        cache->base=pointer;cache->size=alloc_size;cache->active=true;
    }
#endif
#endif''')
old='\tzend_fiber_stack *stack = emalloc(sizeof(zend_fiber_stack));'
assert part.count(old)==1
part=part.replace(old,r'''
#ifdef ISEKAI_STACK_CACHE
    zend_fiber_stack *stack=cache?&cache->descriptor:emalloc(sizeof(zend_fiber_stack));
    if(cache)memset(stack,0,sizeof(*stack));
    stack->isekai_slot=isekai_slot;
#else
'''+old+r'''
#endif''')
s=s[:a]+part+s[b:]
stack_free_end=('#ifdef ZEND_FIBER_UCONTEXT\nstatic ZEND_NORETURN void zend_fiber_trampoline' if minor <= 802 else '#ifdef ZEND_CHECK_STACK_LIMIT')
a=s.index('static void zend_fiber_stack_free');b=s.index(stack_free_end,a)
part=s[a:b]
old='\n#ifdef ZEND_WIN32\n\tVirtualFree(pointer, 0, MEM_RELEASE);'
assert part.count(old)==1
part=part.replace(old,r'''
#ifdef ISEKAI_STACK_CACHE
    if(stack->isekai_slot>=0){
        unsigned slot=(unsigned)stack->isekai_slot;
        if(slot>=32)abort();
        isekai_fiber_raw_stack *cache=&isekai_fiber_stacks[slot];
        if(!cache->active||&cache->descriptor!=stack||cache->base!=pointer||
           cache->size!=stack->size+ZEND_FIBER_GUARD_PAGES*page_size)abort();
        uintptr_t here=(uintptr_t)&cache,base=(uintptr_t)cache->base;
        if(here>=base&&here-base<cache->size)abort();
        /* The stock destroy already notified observers and cleaned the VM.
         * Never cache a live context or keep request words in native RAM. */
        cache->active=false;
        if(madvise(stack->pointer,stack->size,MADV_DONTNEED)!=0){
            if(munmap(cache->base,cache->size)!=0)abort();
            cache->base=NULL;cache->size=0;
        }
        memset(stack,0,sizeof(*stack));
        return;
    }
#endif
'''+old)
s=s[:a]+part+s[b:]
# Reserve an actual stock-protected stack at startup. The descriptor is
# returned to the clean owner cache, not the detached Zend heap.
a=s.index('static void zend_fiber_stack_free')
b=s.index(stack_free_end,a)
s=s[:b]+r'''
ZEND_API int isekai_fiber_stack_prewarm(unsigned slot)
{
#ifdef ISEKAI_STACK_CACHE
    if(slot>=32||isekai_fiber_expected||isekai_fiber_stacks[slot].active||
       isekai_fiber_stacks[slot].base)return 0;
    zend_fiber_stack *stack=zend_fiber_stack_allocate(EG(fiber_stack_size),(int)slot);
    if(!stack)return 0;
    zend_fiber_stack_free(stack);
    return isekai_fiber_stacks[slot].base!=NULL&&!isekai_fiber_stacks[slot].active;
#else
    (void)slot;
    return 0;
#endif
}

'''+s[b:]
old='\tcontext->stack = zend_fiber_stack_allocate(stack_size);'
assert s.count(old)==1
s=s.replace(old,r'''    int isekai_slot=-1;
#ifdef ISEKAI_STACK_CACHE
    if(context==isekai_fiber_expected){
        isekai_slot=(int)isekai_fiber_expected_slot;
        isekai_fiber_expected=NULL;
    }
#endif
	context->stack = zend_fiber_stack_allocate(stack_size,isekai_slot);''')
p.write_text(s)

# Native files sessions are opt-in by configured private directory and
# runtime-only hook. Weak functions keep stock CLI and unrelated builds
# unchanged. No per-request session wrapper or modification to ordinary PHP.
p=root/'ext/session/session.c';s=p.read_text()
marker='PHP_FUNCTION(session_start)'
assert s.count(marker)==1
s=s.replace(marker,r'''
#if defined(__linux__) && defined(__GNUC__)
extern int pr_tensei_session_enter(zval*) __attribute__((weak));
extern int pr_tensei_session_mutation_blocked(void) __attribute__((weak));
#endif
'''+marker)
anchor='\tif (PS(use_cookies) && SG(headers_sent)) {'
# Only the initial session_start check, not other cookie functions.
start=s.index('PHP_FUNCTION(session_start)');i=s.index(anchor,start)
s=s[:i]+r'''
#if defined(__linux__) && defined(__GNUC__)
    if(pr_tensei_session_enter&&pr_tensei_session_enter(options)<0){
        zend_throw_error(NULL,"Native Isekai session requires a private files store, strict cookies, and supported options");
        RETURN_THROWS();
    }
#endif
'''+s[i:]
anchor='PHP_FUNCTION(session_set_save_handler)\n{'
assert s.count(anchor)==1
# Declaration must precede this earlier function, too.
marker='#include "zend_attributes.h"' if minor >= 805 else '#include "php_session.h"'
assert s.count(marker)==1
s=s.replace(marker,marker+r'''
#if defined(__linux__) && defined(__GNUC__)
extern int pr_tensei_session_mutation_blocked(void) __attribute__((weak));
#endif
''')
s=s.replace(anchor,anchor+r'''
#if defined(__linux__) && defined(__GNUC__)
    if(pr_tensei_session_mutation_blocked&&pr_tensei_session_mutation_blocked()){
        zend_throw_error(NULL,"Native Isekai does not support replacing the session handler during a request");
        RETURN_THROWS();
    }
#endif
''')
p.write_text(s)
p=root/'ext/session/mod_files.c';s=p.read_text()
marker='static void ps_files_open(ps_files *data,'
assert s.count(marker)==1
s=s.replace(marker,r'''
#if defined(__linux__) && defined(__GNUC__)
extern int pr_tensei_session_lock(int fd) __attribute__((weak));
#endif
'''+marker)
anchor='\t\t\tdo {\n\t\t\t\tret = flock(data->fd, LOCK_EX);\n\t\t\t} while (ret == -1 && errno == EINTR);'
assert s.count(anchor)==1
s=s.replace(anchor,r'''
#if defined(__linux__) && defined(__GNUC__)
            int isolated_lock=pr_tensei_session_lock?pr_tensei_session_lock(data->fd):0;
            if(isolated_lock<0){
                int saved=errno;close(data->fd);data->fd=-1;errno=saved;
                php_error_docref(NULL,E_WARNING,"Cannot acquire isolated session lock: %s",strerror(errno));
                return;
            }
            if(isolated_lock==0)
#endif
'''+anchor)
p.write_text(s)
# Session runtime ini changes must not mutate the world's native INI entry
# beyond capture. Configuration and bootstrap are allowed; actual request
# use is deliberately fixed to the configured, isolated files store.
p=root/'Zend/zend_ini.c';s=p.read_text()
marker='#include "zend_ini.h"'
assert s.count(marker)==1
s=s.replace(marker,marker+r'''
#if defined(__linux__) && defined(__GNUC__)
extern int pr_tensei_session_mutation_blocked(void) __attribute__((weak));
static bool tensei_session_runtime_ini_blocked(zend_string *name,int stage){
    return stage==ZEND_INI_STAGE_RUNTIME&&ZSTR_LEN(name)>=8&&!memcmp(ZSTR_VAL(name),"session.",8)&&
        pr_tensei_session_mutation_blocked&&pr_tensei_session_mutation_blocked();
}
#endif
''')
for signature in ['ZEND_API zend_result zend_alter_ini_entry_ex(zend_string *name, zend_string *new_value, int modify_type, int stage, bool force_change) /* {{{ */\n{','ZEND_API zend_result zend_restore_ini_entry(zend_string *name, int stage) /* {{{ */\n{']:
    assert s.count(signature)==1
    s=s.replace(signature,signature+r'''
#if defined(__linux__) && defined(__GNUC__)
    if(tensei_session_runtime_ini_blocked(name,stage))return FAILURE;
#endif
''')
p.write_text(s)

# In PHP 8.1/8.2 the exact Zend enum and WeakMap handler tables are static.
# Backport identity predicates only (no change to stock handler behavior).
if minor < 803:
    for file,table,func in (
        ('Zend/zend_enum.c','enum_handlers','tensekai_legacy_enum_handlers'),
        ('Zend/zend_weakrefs.c','zend_weakmap_handlers','tensekai_legacy_weakmap_handlers'),
    ):
        p=root/file;s=p.read_text()
        marker='static zend_object_handlers '+table+';'
        assert s.count(marker)==1 and func not in s
        p.write_text(s.replace(marker,marker+'\nZEND_API bool '+func+
            '(const zend_object *obj) { return obj->handlers == &'+table+'; }\n'))
    print('ISEKAI_LEGACY_HANDLER_IDENTITY_PATCH_OK')
