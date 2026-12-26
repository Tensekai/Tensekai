/* Extracted from the Z2 tracked epoch experiment. Independently owned byte
 * arenas only. A failed scan/verification poisons the world permanently. */
#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "isekai_epoch.h"
#include <errno.h>
#include <fcntl.h>
#include <linux/fs.h>
#include <linux/userfaultfd.h>
#include <pthread.h>
#include <stdbool.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <unistd.h>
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
struct pm_scan_arg {uint64_t size,flags,start,end,walk_end,vec,vec_len,max_pages;
    uint64_t category_inverted,category_mask,category_anyof_mask,return_mask;};
#define PAGEMAP_SCAN _IOWR('f',16,struct pm_scan_arg)
#define PAGE_IS_WRITTEN (1U<<1)
#define PM_SCAN_CHECK_WPASYNC (1U<<1)
#endif
enum { PAGE=4096, K=128, SCANVEC=128 };
struct pr_epoch {
    unsigned char *base;
    const unsigned char *image;
    size_t len,capacity,pages,words;
    int uffd,pagemap,registered,poisoned,borrowed,shadow;
    pthread_t owner;
    struct page_region *regions;
    uint64_t *seen,*now,seed;
    pr_epoch_stats stats;
};
static int bad(void){errno=EIO;return -1;}
static int owned(const pr_epoch *e){return e&&pthread_equal(e->owner,pthread_self());}
static int arm(pr_epoch *e){
    struct uffdio_writeprotect wp={.range={.start=(uintptr_t)e->base,.len=e->len},
        .mode=UFFDIO_WRITEPROTECT_MODE_WP};
    return ioctl(e->uffd,UFFDIO_WRITEPROTECT,&wp);
}
static int scan_once(pr_epoch *e,size_t limit,uint64_t *end){
    uintptr_t base=(uintptr_t)e->base;
    struct pm_scan_arg s={.size=sizeof(s),.flags=PM_SCAN_CHECK_WPASYNC,
        .start=base,.end=base+e->len,.vec=(uintptr_t)e->regions,.vec_len=limit,
        .category_mask=PAGE_IS_WRITTEN,.return_mask=PAGE_IS_WRITTEN};
    int n=ioctl(e->pagemap,PAGEMAP_SCAN,&s);
    if(n<0)return -1;
    if((size_t)n>limit||s.walk_end<=s.start||s.walk_end>s.end||(s.walk_end&(PAGE-1)))return bad();
    uint64_t last=s.start;
    for(int i=0;i<n;i++){
        struct page_region r=e->regions[i];
        if(r.start<last||r.end<=r.start||r.end>s.walk_end||
           ((r.start|r.end)&(PAGE-1))||r.categories!=PAGE_IS_WRITTEN)return bad();
        last=r.end;
    }
    *end=s.walk_end;
    return n;
}
static int scan(pr_epoch *e){
    uint64_t end;
    size_t limit=e->pages<SCANVEC?e->pages:SCANVEC;
    int n=scan_once(e,limit,&end);
    if(n<0)return -1;
    if(end!=(uintptr_t)e->base+e->len){
        if((size_t)n!=limit||limit==e->pages)return bad();
        e->stats.scan_retries++;
        n=scan_once(e,e->pages,&end);
    }
    if(n<0||end!=(uintptr_t)e->base+e->len)return bad();
    return n;
}
static int bitmap(pr_epoch *e,int n,bool strict){
    memset(e->now,0,e->words*sizeof(uint64_t));
    for(int i=0;i<n;i++){
        size_t first=(e->regions[i].start-(uintptr_t)e->base)/PAGE;
        size_t last=(e->regions[i].end-(uintptr_t)e->base)/PAGE;
        if(first>=last||last>e->pages)return bad();
        while(first<last){
            size_t count=64-first%64;
            if(count>last-first)count=last-first;
            uint64_t bits=count==64?UINT64_MAX:((UINT64_C(1)<<count)-1)<<(first%64);
            e->now[first/64]|=bits;first+=count;
        }
    }
    for(size_t i=0;i<e->words;i++)if(e->seen[i]&~e->now[i])return bad();
    if(strict&&memcmp(e->seen,e->now,e->words*sizeof(uint64_t)))return bad();
    memcpy(e->seen,e->now,e->words*sizeof(uint64_t));
    return 0;
}
static uint64_t mix(uint64_t x){
    x^=x>>30;x*=UINT64_C(0xbf58476d1ce4e5b9);
    x^=x>>27;x*=UINT64_C(0x94d049bb133111eb);return x^(x>>31);
}
static int verify(pr_epoch *e){
    if(memcmp(e->base,e->image,e->len))return bad();
    ++e->stats.verified;return 0;
}
static int rearm(pr_epoch *e){
    if(arm(e)<0||scan(e)!=0)return bad();
    memset(e->seen,0,e->words*sizeof(uint64_t));
    ++e->stats.rearms;return 0;
}
static const unsigned char *seal(const void *base,size_t n){
    int fd=memfd_create("tensekai-epoch",MFD_CLOEXEC|MFD_ALLOW_SEALING);
    if(fd<0)return MAP_FAILED;
    if(ftruncate(fd,(off_t)n)<0)goto fail;
    for(size_t pos=0;pos<n;){
        ssize_t k=pwrite(fd,(const unsigned char*)base+pos,n-pos,(off_t)pos);
        if(k<0&&errno==EINTR)continue;
        if(k<=0)goto fail;
        pos+=(size_t)k;
    }
    if(fcntl(fd,F_ADD_SEALS,F_SEAL_WRITE|F_SEAL_GROW|F_SEAL_SHRINK|F_SEAL_SEAL)<0)goto fail;
    void *image=mmap(NULL,n,PROT_READ,MAP_SHARED,fd,0);
    close(fd);return image;
fail:
    {int save=errno;close(fd);errno=save;return MAP_FAILED;}
}
static pr_epoch *create_ex(void *base,size_t baseline,size_t capacity,uint64_t seed,const void *source,int shadow){
    if(!base||!baseline||baseline>capacity||capacity>SIZE_MAX-(PAGE-1)||
       ((uintptr_t)base&(PAGE-1))||(capacity&(PAGE-1))||sysconf(_SC_PAGESIZE)!=PAGE||
       (uintptr_t)base>UINTPTR_MAX-capacity){errno=EINVAL;return NULL;}
    pr_epoch *e=calloc(1,sizeof(*e));if(!e)return NULL;
    e->base=base;e->len=(baseline+PAGE-1)&~(size_t)(PAGE-1);e->capacity=capacity;
    e->pages=e->len/PAGE;e->words=(e->pages+63)/64;e->owner=pthread_self();
    e->uffd=e->pagemap=-1;e->image=MAP_FAILED;e->seed=seed;e->shadow=shadow;
    e->regions=calloc(e->pages,sizeof(*e->regions));e->seen=calloc(e->words,sizeof(uint64_t));e->now=calloc(e->words,sizeof(uint64_t));
    if(!e->regions||!e->seen||!e->now)goto fail;
    if(madvise(base,e->len,MADV_NOHUGEPAGE)<0)goto fail;
    /* Fully materialize baseline including zero padding before sealing. */
    for(size_t offset=0;offset<e->len;offset+=PAGE){
        volatile unsigned char *p=e->base+offset;unsigned char v=*p;if(!shadow)*p=v;
    }
    if(source){e->image=source;e->borrowed=1;if(memcmp(base,source,e->len)){errno=EINVAL;goto fail;}}
    else {e->image=seal(base,e->len);if(e->image==MAP_FAILED)goto fail;}
    e->uffd=(int)syscall(SYS_userfaultfd,O_CLOEXEC|O_NONBLOCK|UFFD_USER_MODE_ONLY);
    if(e->uffd<0)goto fail;
    struct uffdio_api api={.api=UFFD_API,.features=UFFD_FEATURE_WP_ASYNC|UFFD_FEATURE_WP_UNPOPULATED};
    if(ioctl(e->uffd,UFFDIO_API,&api)<0)goto fail;
    if((api.features&(UFFD_FEATURE_WP_ASYNC|UFFD_FEATURE_WP_UNPOPULATED))!=(UFFD_FEATURE_WP_ASYNC|UFFD_FEATURE_WP_UNPOPULATED)){errno=ENOTSUP;goto fail;}
    struct uffdio_register reg={.range={.start=(uintptr_t)base,.len=e->len},.mode=UFFDIO_REGISTER_MODE_WP};
    if(ioctl(e->uffd,UFFDIO_REGISTER,&reg)<0)goto fail;
    e->registered=1;e->pagemap=open("/proc/self/pagemap",O_RDONLY|O_CLOEXEC);
    if(e->pagemap<0||arm(e)<0||scan(e)!=0)goto fail;
    /* Verify actual hardware tracking before marking the world qualified. */
    volatile unsigned char *p=e->base;unsigned char v=*p;*p=v^0x5a;
    int directed=scan(e);*p=v;
    if(directed!=1||e->regions[0].start!=(uintptr_t)base||e->regions[0].end!=(uintptr_t)base+PAGE||
       arm(e)<0||scan(e)!=0||memcmp(base,e->image,e->len)){errno=EIO;goto fail;}
    return e;
fail:
    {int save=errno;pr_epoch_destroy(e);errno=save?save:EIO;return NULL;}
}
pr_epoch *pr_epoch_create(void *base,size_t baseline,size_t capacity,uint64_t seed){return create_ex(base,baseline,capacity,seed,NULL,0);}
/* Kage laboratory only: caller owns a sealed source and exact private mapping. */
pr_epoch *pr_epoch_create_kage(void *base,size_t baseline,size_t capacity,uint64_t seed,const void *source,int shadow){
    if(!source||(shadow!=0&&shadow!=1)){errno=EINVAL;return NULL;}
    return create_ex(base,baseline,capacity,seed,source,shadow);
}
int pr_epoch_next_verification(const pr_epoch *e){
    if(!owned(e)||e->poisoned){errno=EPERM;return -1;}
    uint64_t index=e->stats.restores;
    return index==0||index%K==K-1||index%1024==mix(e->seed^(index/1024))%1024;
}
int pr_epoch_restore_checked(pr_epoch *e,size_t used,int exhaustive){
    if(!owned(e)||e->poisoned){errno=EPERM;return -1;}
    int due=pr_epoch_next_verification(e);
    if(due<0||(exhaustive!=0&&exhaustive!=1))return bad();
    e->poisoned=1; /* clear only after complete successful verification */
    if(used>e->capacity)return bad();
    size_t len=(used+PAGE-1)&~(size_t)(PAGE-1);
    int n=scan(e);if(n<0||bitmap(e,n,false)<0)return -1;
    for(int i=0;i<n;i++){
        struct page_region r=e->regions[i];
        size_t offset=r.start-(uintptr_t)e->base,count=r.end-r.start;
        memcpy(e->base+offset,e->image+offset,count);
        e->stats.dirty_pages+=count/PAGE;
    }
    if(len>e->len&&madvise(e->base+e->len,len-e->len,MADV_DONTNEED)<0)return -1;
    e->stats.dirty_ranges+=(uint64_t)n;
    ++e->stats.restores;
    bool boundary=e->stats.restores%K==0;
    /* Independent complete comparison once per 1024-request block plus
     * every K128 boundary and first restore. */
    if((due||exhaustive)&&verify(e)<0)return -1;
    if(boundary){
        if(e->shadow){
            /* Private file-backed pages return to the sealed source. Only at a
             * verified K128 boundary, after preserving monotonic dirty union. */
            for(int i=0;i<n;i++){
                struct page_region r=e->regions[i];
                if(madvise((void *)(uintptr_t)r.start,r.end-r.start,MADV_DONTNEED)<0)return -1;
            }
            if(memcmp(e->base,e->image,e->len))return bad();
        }
        if(rearm(e)<0)return -1;
    }
    e->poisoned=0;return 0;
}
int pr_epoch_restore(pr_epoch *e,size_t used){return pr_epoch_restore_checked(e,used,0);}
int pr_epoch_verify_idle(pr_epoch *e){
    if(!owned(e)||e->poisoned){errno=EPERM;return -1;}
    e->poisoned=1;
    int n=scan(e);
    if(n<0||bitmap(e,n,true)<0||verify(e)<0)return -1;
    e->poisoned=0;return 0;
}
int pr_epoch_read_stats(const pr_epoch *e,pr_epoch_stats *out){
    if(!owned(e)||!out||e->poisoned){errno=EPERM;return -1;}*out=e->stats;return 0;
}
void pr_epoch_destroy(pr_epoch *e){
    if(!e)return;
    if(!owned(e))abort();
    if(e->registered){struct uffdio_range r={.start=(uintptr_t)e->base,.len=e->len};(void)ioctl(e->uffd,UFFDIO_UNREGISTER,&r);}
    if(e->uffd>=0)close(e->uffd);
    if(e->pagemap>=0)close(e->pagemap);
    if(e->image!=MAP_FAILED&&!e->borrowed)munmap((void*)e->image,e->len);
    free(e->regions);free(e->seen);free(e->now);free(e);
}
