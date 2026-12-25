/* Verified private-file restoration.
 *
 * The sealed memfd is the only backing for the entire owned arena. A write
 * through a private mapping creates an anonymous PTE; a clean file PTE or
 * missing PTE can only expose the immutable image (including its zero tail).
 * Scan for every present/swapped non-file page, discard it, then independently
 * prove none remain after all Zend fixups. No PHP pointer or cross-owner
 * writable memory is accepted as proof. Full byte comparison at initialization
 * and every K128 boundary checks the kernel invariant against the image.
 */
#include <sys/stat.h>
#include <sys/sysmacros.h>
#ifndef PAGE_IS_FILE
#define PAGE_IS_FILE (1U<<2)
#define PAGE_IS_PRESENT (1U<<3)
#define PAGE_IS_SWAPPED (1U<<4)
#define PAGE_IS_HUGE (1U<<6)
#endif
/* Linux 6.11 VMA query ABI, also when the build headers predate it. */
struct sealed_vma_query {
    uint64_t size,query_flags,query_addr,vma_start,vma_end,vma_flags,vma_page_size,vma_offset,inode;
    uint32_t dev_major,dev_minor,vma_name_size,build_id_size;
    uint64_t vma_name_addr,build_id_addr;
};
#define SEALED_VMA_QUERY _IOWR('f',17,struct sealed_vma_query)

static void sealed_mapping(arena *a){
    struct sealed_vma_query q={.size=sizeof(q),.query_addr=(uintptr_t)a->track_base};
    CHECK(ioctl(a->maps_fd,SEALED_VMA_QUERY,&q)==0,"sealed VMA identity query");
    CHECK(q.vma_start==(uintptr_t)a->track_base&&q.vma_end==q.vma_start+a->sealed_length&&
          q.vma_flags==3&&q.vma_page_size==4096&&q.vma_offset==0&&q.inode==a->sealed_inode&&
          q.dev_major==a->sealed_major&&q.dev_minor==a->sealed_minor,"sealed mapping identity");
}
static size_t sealed_private_scan(arena *a){
    const uintptr_t base=(uintptr_t)a->track_base,end=base+a->sealed_length;
    uint64_t begin=ns();
    size_t limit=a->dirty_capacity<128?a->dirty_capacity:128;
    struct pm_scan_arg q;
    int n;
    for(unsigned attempt=0;;attempt++){
        q=(struct pm_scan_arg){.size=sizeof(q),.start=base,.end=end,
            .vec=(uintptr_t)a->dirty_regions,.vec_len=limit,
            .category_inverted=PAGE_IS_FILE,.category_mask=PAGE_IS_FILE,
            .category_anyof_mask=PAGE_IS_PRESENT|PAGE_IS_SWAPPED,
            .return_mask=PAGE_IS_FILE|PAGE_IS_PRESENT|PAGE_IS_SWAPPED|PAGE_IS_HUGE};
        n=ioctl(a->pagemap,PAGEMAP_SCAN,&q);
        CHECK(n>=0&&(size_t)n<=limit&&q.walk_end>base&&q.walk_end<=end&&!(q.walk_end&4095),
              "sealed private scan progress");
        uintptr_t prior=base;
        for(int i=0;i<n;i++){
            const struct page_region *r=&a->dirty_regions[i];
            CHECK(r->start>=prior&&r->end>r->start&&r->end<=q.walk_end&&
                  !(r->start&4095)&&!(r->end&4095)&& !(r->categories&(PAGE_IS_FILE|PAGE_IS_HUGE))&&
                  (r->categories&(PAGE_IS_PRESENT|PAGE_IS_SWAPPED)),"sealed private scan range");
            prior=r->end;
        }
        if(q.walk_end==end)break;
        CHECK(attempt==0&&(size_t)n==limit&&limit<a->dirty_capacity,"sealed partial scan");
        limit=a->dirty_capacity;
    }
    ++tracked_scans;tracked_scan_ns+=ns()-begin;
    return (size_t)n;
}
static size_t sealed_drop_private(arena *a,bool verify_neutral){
    size_t n=sealed_private_scan(a);
    uint64_t begin=ns();
    for(size_t i=0;i<n;i++){
        const struct page_region *r=&a->dirty_regions[i];
        size_t off=r->start-(uintptr_t)a->track_base,bytes=r->end-r->start;
        if(verify_neutral)CHECK(!memcmp(a->track_base+off,a->resident_image+off,bytes),
                                "sealed post-restore write mismatch");
        CHECK(madvise((void *)(uintptr_t)r->start,bytes,MADV_DONTNEED)==0,"sealed discard private bytes");
        tracked_pages+=bytes/4096;
    }
    tracked_ranges+=n;tracked_copy_ns+=ns()-begin;
    return n;
}
static void sealed_full_bytes(arena *a,size_t len){
    CHECK(len>=a->image_len&&len<=a->sealed_length,"sealed full check bounds");
    CHECK(!memcmp(a->track_base,a->resident_image,len),"sealed independent byte mismatch");
}
/* The sealed arena proves only Zend-owned bytes. Native handles must
 * reach an idle boundary independently. The original buffered framework
 * contract has no native session, uploaded file or suspended Fiber. */
static void sealed_no_native_state(void){
    CHECK(!EG(active_fiber)&&PS(session_status)!=php_session_active&&!PS(id)&&!PS(mod_data)&&
          Z_ISUNDEF(PS(http_session_vars)),"sealed native session/Fiber boundary");
    if(SG(rfc1867_uploaded_files)){
        destroy_uploaded_files_hash();
        CHECK(false,"sealed upload outside buffered contract");
    }
    zend_objects_store *store=&EG(objects_store);
    for(uint32_t i=1;i<store->top;i++){
        zend_object *obj=store->object_buckets[i];
        CHECK(!obj||!IS_OBJ_VALID(obj)||obj->ce!=zend_ce_fiber,"sealed retained Fiber");
    }
}
static bool sealed_plain_context(php_stream_context *ctx){
    return ctx&&ctx->res&&ctx->res->type==php_le_stream_context()&&ctx->res->ptr==ctx&&
        GC_REFCOUNT(ctx->res)==1&&!ctx->notifier&&Z_TYPE(ctx->options)==IS_ARRAY&&
        zend_hash_num_elements(Z_ARRVAL(ctx->options))==0;
}
static void sealed_resource_capture(arena *a){
    sealed_no_native_state();
    a->sealed_default_context=FG(default_context);
    if(a->sealed_default_context){
        CHECK(sealed_plain_context(a->sealed_default_context),"sealed neutral stream context");
        a->sealed_default_resource=a->sealed_default_context->res;
    }
    a->sealed_resource_floor=EG(regular_list).nNextFreeElement;
    zval *value;
    ZEND_HASH_FOREACH_VAL(&EG(regular_list),value){
        if(Z_TYPE_P(value)==IS_RESOURCE&&Z_RES_P(value)->type>=0)
            CHECK(Z_RES_P(value)==a->sealed_default_resource,"sealed unsupported neutral resource");
    }ZEND_HASH_FOREACH_END();
    a->sealed_shutdown=BG(user_shutdown_function_names);
    if(a->sealed_shutdown){
        a->sealed_shutdown_header=*a->sealed_shutdown;
        a->sealed_shutdown_length=HT_USED_SIZE(a->sealed_shutdown);
        a->sealed_shutdown_bytes=malloc(a->sealed_shutdown_length);
        CHECK(a->sealed_shutdown_bytes,"sealed shutdown baseline");
        memcpy(a->sealed_shutdown_bytes,HT_GET_DATA_ADDR(a->sealed_shutdown),a->sealed_shutdown_length);
    }
}
static void sealed_resource_boundary(arena *a){
    sealed_no_native_state();
    CHECK(BG(user_shutdown_function_names)==a->sealed_shutdown,"sealed shutdown registration changed");
    if(a->sealed_shutdown){
        CHECK(!memcmp(a->sealed_shutdown,&a->sealed_shutdown_header,sizeof(HashTable))&&
              !memcmp(HT_GET_DATA_ADDR(a->sealed_shutdown),a->sealed_shutdown_bytes,a->sealed_shutdown_length),
              "sealed shutdown callback state changed");
    }
    php_stream_context *context=FG(default_context);
    zend_resource *current=context?context->res:NULL;
    zval *live;
    ZEND_HASH_FOREACH_VAL(&EG(regular_list),live){
        if(Z_TYPE_P(live)==IS_RESOURCE&&Z_RES_P(live)->type>=0)
            CHECK(Z_RES_P(live)==a->sealed_default_resource||Z_RES_P(live)==current,
                  "sealed retained native resource");
    }ZEND_HASH_FOREACH_END();
    if(context!=a->sealed_default_context){
        CHECK(!a->sealed_default_context&&sealed_plain_context(context)&&
              context->res->handle>=a->sealed_resource_floor,"sealed request context ownership");
        zend_resource *resource=context->res;
        zval *registered=zend_hash_index_find(&EG(regular_list),(zend_ulong)resource->handle);
        CHECK(registered&&Z_TYPE_P(registered)==IS_RESOURCE&&Z_RES_P(registered)==resource,
              "sealed request context registry");
        FG(default_context)=NULL;
        CHECK(zend_list_delete(resource)==SUCCESS,"sealed request context release");
    }else if(context)CHECK(sealed_plain_context(context)&&context->res==a->sealed_default_resource,
                          "sealed neutral context changed");
    zval *value;
    ZEND_HASH_FOREACH_VAL(&EG(regular_list),value){
        if(Z_TYPE_P(value)==IS_RESOURCE&&Z_RES_P(value)->type>=0)
            CHECK(Z_RES_P(value)==a->sealed_default_resource,"sealed retained native resource");
    }ZEND_HASH_FOREACH_END();
}
static void sealed_setup(arena *a){
    const int required=F_SEAL_WRITE|F_SEAL_GROW|F_SEAL_SHRINK|F_SEAL_SEAL;
    struct stat st;
    CHECK(sysconf(_SC_PAGESIZE)==4096&&epoch_k==128&&!mm_census&&!mm_split&&!mm_exact,
          "sealed restore requires K128 and 4K pages");
    int seals=fcntl(a->fd,F_GET_SEALS);
    CHECK(fstat(a->fd,&st)==0&&st.st_size==(off_t)(CAPACITY+a->prefix)&&
          seals>=0&&(seals&required)==required,"sealed baseline immutable");
    a->sealed_length=CAPACITY+a->prefix;
    a->sealed_inode=(uint64_t)st.st_ino;
    a->sealed_major=major(st.st_dev);a->sealed_minor=minor(st.st_dev);
    a->maps_fd=open("/proc/self/maps",O_RDONLY|O_CLOEXEC);
    a->pagemap=open("/proc/self/pagemap",O_RDONLY|O_CLOEXEC);
    CHECK(a->maps_fd>=0&&a->pagemap>=0,"sealed kernel proof descriptors");
    a->dirty_capacity=a->sealed_length/4096;
    a->dirty_regions=calloc(a->dirty_capacity,sizeof(*a->dirty_regions));
    CHECK(a->dirty_regions,"sealed scan storage");
    CHECK(madvise(a->track_base,a->sealed_length,MADV_NOHUGEPAGE)==0,"sealed no hugepage");
    sealed_mapping(a);
    sealed_resource_capture(a);
    size_t baseline=(a->image_len+4095)&~(size_t)4095;
    sealed_full_bytes(a,baseline);
    sealed_drop_private(a,true);
    CHECK(sealed_private_scan(a)==0,"sealed initial private pages");

    // Detect changed and write-then-undo COW pages, including unallocated
    // high addresses, with no reliance on soft-dirty or a sampled bitmap.
    const size_t directed[]={0,baseline/4096-1,a->dirty_capacity-1};
    for(size_t i=0;i<sizeof(directed)/sizeof(directed[0]);i++){
        volatile unsigned char *p=a->track_base+directed[i]*4096;
        unsigned char original=*p;*p=original^0x5a;
        if(i==1)*p=original;
    }
    size_t dirty=sealed_private_scan(a),pages=0;
    for(size_t i=0;i<dirty;i++)pages+=(a->dirty_regions[i].end-a->dirty_regions[i].start)/4096;
    CHECK(pages==3,"sealed COW directed detection");
    sealed_drop_private(a,false);
    CHECK(sealed_private_scan(a)==0,"sealed directed reset");
    sealed_full_bytes(a,baseline);
    CHECK(a->track_base[a->sealed_length-4096]==0,"sealed directed growth zero");
    sealed_drop_private(a,true);
    CHECK(sealed_private_scan(a)==0,"sealed directed clean proof");
    if(getenv("TENSEI_SEALED_NEGATIVE")){
        CHECK(getenv("GITHUB_ACTIONS")&&!strcmp(getenv("GITHUB_ACTIONS"),"true"),"sealed negative CI only");
        volatile unsigned char *p=a->track_base;*p^=0x39;
        sealed_drop_private(a,true);
        CHECK(false,"sealed negative unexpectedly accepted");
    }

    fprintf(stderr,"TENSEI_SEALED_SELFTEST_OK owner=%u world=%d K=128\n",owner_rank,a->marker);
}
static void sealed_restore(arena *a){
    sealed_mapping(a);
    sealed_drop_private(a,false);
}
static void sealed_finish(arena *a,size_t len){
    // TSRM/cache fixups can write a baseline value back into an arena page.
    // Independently compare those bytes before discarding; never hide a
    // post-restore corruption under a second reset.
    size_t private_pages=sealed_drop_private(a,true);
    bool full=a->restore_seq==1||a->restore_seq%128==0;
    if(full){
        sealed_full_bytes(a,len+a->prefix);
        private_pages=sealed_drop_private(a,true);
        ++a->sealed_full_checks;
    }
    sealed_mapping(a);
    // The previous complete scan is already a zero-private-PTE proof if it
    // returned no ranges, and no Zend code has run since. If pages were
    // discarded, obtain a new complete proof.
    if(private_pages)CHECK(sealed_private_scan(a)==0,"sealed complete clean proof");
    ++a->sealed_verified;
    if(++a->epoch_pos==128){a->epoch_pos=0;++a->epoch_generation;++epoch_rearms;}
}
/* Exact independent check of relocated native tables and poisoned retired
 * backing storage. memcmp checks all bytes, including those outside the arena. */
static void sealed_prefix_verify(arena *a){
    static const unsigned char poison[4096]={[0 ... 4095]=0xa5};
    for(unsigned i=0;i<3;i++){
        table_image *im=&a->native_tables[i];
        if(!im->original)continue;
        CHECK(!memcmp(im->address,&im->header,sizeof(im->header))&&
              !memcmp(HT_GET_DATA_ADDR(im->address),im->data,im->span),"sealed native prefix bytes");
        for(size_t off=0;off<im->full_length;off+=sizeof(poison)){
            size_t bytes=im->full_length-off;
            if(bytes>sizeof(poison))bytes=sizeof(poison);
            CHECK(!memcmp((unsigned char *)im->original+off,poison,bytes),"sealed stale native backing write");
        }
    }
    if(a->prefix)++prefix_checked;
}
