#define _GNU_SOURCE
#include "isekai_epoch.h"
#include <assert.h>
#include <errno.h>
#include <fcntl.h>
#include <poll.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <unistd.h>
extern pr_epoch *pr_epoch_create_kage(void *,size_t,size_t,uint64_t,const void *,int);
enum { P=4096, BASE=1024*P, CAP=BASE+4*P, WORKERS=4, WORLDS=8 };
static void sync_phase(int ready,int go){
    unsigned char b=1;assert(write(ready,&b,1)==1);
    assert(read(go,&b,1)==1);
}
static long pss(pid_t pid){
    char name[128],line[256];snprintf(name,sizeof name,"/proc/%d/smaps_rollup",(int)pid);
    FILE *f=fopen(name,"r");assert(f);
    long n=-1;while(fgets(line,sizeof line,f))if(sscanf(line,"Pss: %ld kB",&n)==1)break;
    fclose(f);assert(n>=0);return n;
}
static void worker(int imagefd,const unsigned char *ref,int mode,int rank,int ready,int go){
    unsigned char *world[WORLDS];pr_epoch *trk[WORLDS];
    for(int i=0;i<WORLDS;i++){
        world[i]=mmap(NULL,CAP,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_ANONYMOUS,-1,0);
        assert(world[i]!=MAP_FAILED);
        if(mode==2)assert(mmap(world[i],BASE,PROT_READ|PROT_WRITE,MAP_PRIVATE|MAP_FIXED,imagefd,0)==world[i]);
        else memcpy(world[i],ref,BASE);
        trk[i]=mode?pr_epoch_create_kage(world[i],BASE,CAP,rank*WORLDS+i,ref,mode==2):pr_epoch_create(world[i],BASE,CAP,rank*WORLDS+i);
        if(!trk[i]){perror("KAGE epoch creation");_exit(2);}
    }
    sync_phase(ready,go);
    for(int r=0;r<257;r++){
        for(int i=0;i<WORLDS;i++){
            unsigned char *b=world[i];size_t off=((r*7+i*13+rank*17)%129)*P+9;
            assert(b[off]==ref[off]);
            b[off]^=(unsigned char)(1+i+rank);
            assert(b[off]!=ref[off]);
            /* Native growth must remain private and be discarded every request. */
            b[BASE+P]=(unsigned char)(1+i+rank);
            assert(pr_epoch_restore(trk[i],CAP)==0);
            assert(b[off]==ref[off]&&b[BASE+P]==0);
            assert(!memcmp(b,ref,BASE));
        }
        if(r==126||r==127||r==256)sync_phase(ready,go);
    }
    for(int i=0;i<WORLDS;i++){
        pr_epoch_stats st;assert(!pr_epoch_read_stats(trk[i],&st));
        assert(st.restores==257&&st.rearms==2&&st.verified>=3);
        assert(!pr_epoch_verify_idle(trk[i]));
        pr_epoch_destroy(trk[i]);assert(!munmap(world[i],CAP));
    }
    _exit(0);
}
static void run_mode(int fd,const unsigned char *ref,int mode,const char *name){
    int ready[2],go[WORKERS][2];assert(!pipe(ready));pid_t ids[WORKERS];
    for(int i=0;i<WORKERS;i++)assert(!pipe(go[i]));
    for(int i=0;i<WORKERS;i++){
        ids[i]=fork();assert(ids[i]>=0);
        if(!ids[i]){close(ready[0]);for(int j=0;j<WORKERS;j++){close(go[j][1]);if(j!=i)close(go[j][0]);}worker(fd,ref,mode,i,ready[1],go[i][0]);}
    }
    close(ready[1]);for(int i=0;i<WORKERS;i++)close(go[i][0]);
    const char *phases[]={"prewarmed","before_k128","after_k128","after_257"};
    for(int phase=0;phase<4;phase++){
        for(int i=0;i<WORKERS;i++){
            struct pollfd pfd={.fd=ready[0],.events=POLLIN};
            int got=poll(&pfd,1,60000);unsigned char b;
            if(got!=1||read(ready[0],&b,1)!=1){fprintf(stderr,"KAGE %s phase %s did not complete\n",name,phases[phase]);for(int j=0;j<WORKERS;j++)kill(ids[j],SIGKILL);exit(3);}
        }
        long sum=pss(getpid());for(int i=0;i<WORKERS;i++)sum+=pss(ids[i]);
        printf("KAGE_MEMORY mode=%s phase=%s pss_kib=%ld worlds=%d\n",name,phases[phase],sum,WORKERS*WORLDS);fflush(stdout);
        for(int i=0;i<WORKERS;i++){unsigned char b=1;assert(write(go[i][1],&b,1)==1);}
    }
    for(int i=0;i<WORKERS;i++)close(go[i][1]);close(ready[0]);
    for(int i=0;i<WORKERS;i++){int st;assert(waitpid(ids[i],&st,0)==ids[i]&&WIFEXITED(st)&&WEXITSTATUS(st)==0);}
    printf("KAGE_MODE_OK %s\n",name);fflush(stdout);
}
int main(void){
    int fd=memfd_create("kage-application-generation",MFD_CLOEXEC|MFD_ALLOW_SEALING);assert(fd>=0&&!ftruncate(fd,BASE));
    unsigned char *init=mmap(NULL,BASE,PROT_READ|PROT_WRITE,MAP_SHARED,fd,0);assert(init!=MAP_FAILED);
    for(size_t i=0;i<BASE;i++)init[i]=(unsigned char)(i*131u+17u);
    assert(!munmap(init,BASE));
    assert(!fcntl(fd,F_ADD_SEALS,F_SEAL_WRITE|F_SEAL_GROW|F_SEAL_SHRINK|F_SEAL_SEAL));
    const unsigned char *ref=mmap(NULL,BASE,PROT_READ,MAP_SHARED,fd,0);assert(ref!=MAP_FAILED);
    run_mode(fd,ref,0,"private-copy");
    run_mode(fd,ref,1,"shared-source");
    run_mode(fd,ref,2,"shadow-cow");
    for(size_t i=0;i<BASE;i++)assert(ref[i]==(unsigned char)(i*131u+17u));
    assert(!munmap((void *)ref,BASE));close(fd);
    puts("KAGE_CROSS_PROCESS_ISOLATION_OK");return 0;
}
