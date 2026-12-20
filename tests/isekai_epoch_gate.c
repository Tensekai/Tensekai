#define _GNU_SOURCE
#include "../native/isekai_epoch.h"
#include <assert.h>
#include <errno.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
enum { P=4096, BASE=260*P, CAP=264*P, WORLDS=32 };
typedef struct {pr_epoch *tracker;unsigned char *base;int id;} world;
static void *foreign(void *p){
    world *w=p;
    assert(pr_epoch_restore(w->tracker,CAP)==-1&&errno==EPERM);
    return NULL;
}
static void *owner(void *arg){
    int rank=*(int*)arg;world w[WORLDS]={0};
    unsigned char *reference=malloc(BASE);assert(reference);
    memset(reference,rank+1,BASE);
    for(int i=0;i<WORLDS;i++){
        w[i].base=mmap(NULL,CAP,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANONYMOUS,-1,0);
        assert(w[i].base!=MAP_FAILED);memcpy(w[i].base,reference,BASE);
        w[i].tracker=pr_epoch_create(w[i].base,BASE,CAP,(unsigned)(rank*WORLDS+i));
        if(!w[i].tracker){perror("pr_epoch_create (kernel must provide UFFD-WP_ASYNC)");exit(2);}
        w[i].id=i;
    }
    pthread_t t;assert(!pthread_create(&t,NULL,foreign,&w[0]));assert(!pthread_join(t,NULL));
    for(int r=0;r<257;r++)for(int i=0;i<WORLDS;i++){
        unsigned char *b=w[i].base;
        if(r%128==0){for(int k=0;k<129;k++)b[k*2*P]^=0x5a;}
        else b[((r+i)%260)*P+9]^=0x7b;
        b[BASE+P]=0xee;
        int due=pr_epoch_next_verification(w[i].tracker);
        assert(due>=0);
        if(r==0||r%128==127)assert(due==1);
        assert(!pr_epoch_restore_checked(w[i].tracker,CAP,i==0));
        assert(!memcmp(b,reference,BASE)&&b[BASE+P]==0);
    }
    for(int i=0;i<WORLDS;i++){
        pr_epoch_stats stats;assert(!pr_epoch_read_stats(w[i].tracker,&stats));
        assert(stats.restores==257&&stats.rearms==2&&stats.verified>=3&&stats.scan_retries>=1);
        if(i==0)assert(stats.verified==257);
        else assert(stats.verified<10);
        assert(!pr_epoch_verify_idle(w[i].tracker));
        pr_epoch_destroy(w[i].tracker);assert(!munmap(w[i].base,CAP));
    }
    free(reference);
    printf("TENSEKAI_EPOCH_ARENAS_OK owner=%d worlds=%d K=128 rounds=257\n",rank,WORLDS);
    return NULL;
}
int main(void){
    int ranks[4]={0,1,2,3};pthread_t owners[4];
    for(int i=0;i<4;i++)assert(!pthread_create(&owners[i],NULL,owner,&ranks[i]));
    for(int i=0;i<4;i++)assert(!pthread_join(owners[i],NULL));
    puts("TENSEKAI_EPOCH_GATE_OK");return 0;
}
