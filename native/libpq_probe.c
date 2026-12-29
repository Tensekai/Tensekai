/* Experimental opt-in native libpq pool and boundary diagnostics.
 * Rust owns exclusive slots; libpq continues to implement all SQL/protocol I/O.
 * No DSN rewriting, credentials in logs, or query replay.
 * Calls from dynamically loaded extensions or inside libpq itself are not
 * necessarily intercepted. Do not treat counters as a complete process trace.
 */
#include <libpq-fe.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <stdint.h>
#include <pthread.h>
#include <poll.h>
#include <time.h>
#include <errno.h>
#include "isekai_wait.h"

static int enabled,phase_enabled,async_reset_candidate;
static atomic_ullong pg_reset_wall,pg_reset_cpu,pg_reset_count;
static uint64_t phase_clock(clockid_t clock){
    struct timespec ts;
    if(clock_gettime(clock,&ts)!=0)return 0;
    return (uint64_t)ts.tv_sec*1000000000ull+(uint64_t)ts.tv_nsec;
}
static void phase_summary(void){
    fprintf(stderr,"POSTGRES_RESET_PHASE calls=%llu wall_ns=%llu cpu_ns=%llu\n",
        atomic_load(&pg_reset_count),atomic_load(&pg_reset_wall),atomic_load(&pg_reset_cpu));
}
static atomic_ulong sync_calls, params_calls, start_calls, start_params_calls;
static atomic_ulong finish_calls, reset_calls, notice_processor_calls, notice_receiver_calls;
static void summary(void) {
    fprintf(stderr,
        "TENSEKAI_LIBPQ_TRACE sync=%lu params=%lu start=%lu start_params=%lu finish=%lu reset=%lu notice_processor=%lu notice_receiver=%lu\n",
        atomic_load(&sync_calls),atomic_load(&params_calls),atomic_load(&start_calls),
        atomic_load(&start_params_calls),atomic_load(&finish_calls),atomic_load(&reset_calls),
        atomic_load(&notice_processor_calls),atomic_load(&notice_receiver_calls));
}
__attribute__((constructor)) static void init_trace(void) {
    const char *flag=getenv("TENSEKAI_LIBPQ_TRACE");
    enabled=flag && strcmp(flag,"1")==0;
    if(enabled) atexit(summary);
    flag=getenv("TENSEKAI_ISEKAI_PHASE_PROFILE");
    phase_enabled=flag&&strcmp(flag,"1")==0;
    if(phase_enabled) atexit(phase_summary);
    flag=getenv("TENSEKAI_CI_ASYNC_SQL_RESET");
    const char *ci=getenv("GITHUB_ACTIONS");
    async_reset_candidate=flag&&!strcmp(flag,"1")&&ci&&!strcmp(ci,"true")&&PQisthreadsafe();
}
/* Production startup enables the same native-only release queue before
 * creating PHP owners. The constructor's environment gate remains CI-only. */
int pr_pg_enable_product_async_reset(void){
    async_reset_candidate=PQisthreadsafe();
    return async_reset_candidate;
}
#define COUNT(x) do { if(enabled) atomic_fetch_add_explicit(&(x),1,memory_order_relaxed); } while(0)

PGconn *__real_PQconnectdb(const char *);
PGconn *__real_PQconnectdbParams(const char *const *,const char *const *,int);
PGconn *__real_PQconnectStart(const char *);
PGconn *__real_PQconnectStartParams(const char *const *,const char *const *,int);
void __real_PQfinish(PGconn *);
PQnoticeProcessor __real_PQsetNoticeProcessor(PGconn *,PQnoticeProcessor,void *);
extern int pr_pg_configure(size_t,size_t,size_t);
extern int pr_pg_dynamic_enable(size_t);
extern int pr_pg_dynamic_checkout(const char *,const char *,const char *,const char *,const char *,size_t *,uintptr_t *);
extern int pr_pg_dynamic_new_done(size_t,uintptr_t);
extern void pr_pg_dynamic_reused(void);
extern int pr_pg_dynamic_begin_release(uintptr_t);
extern void pr_pg_dynamic_return(size_t,uintptr_t,int);
extern int pr_pg_dynamic_enqueue_reset(size_t,uintptr_t);
extern int pr_pg_dynamic_waiter_register(uint64_t *);
extern void pr_pg_dynamic_waiter_cancel(uint64_t);
extern int pr_pg_checkout(size_t,uintptr_t *);
extern int pr_pg_checkout_cooperative(size_t,uintptr_t *);
extern void pr_pg_note_saturated(size_t);
extern int pr_pg_waiter_register(size_t,uint64_t *);
extern int pr_pg_waiter_checkout(size_t,uint64_t,uintptr_t *);
extern void pr_pg_waiter_cancel(size_t,uint64_t);
extern void pr_pg_new_done(size_t,uintptr_t);
extern void pr_pg_reused(size_t);
extern void pr_pg_taint(uintptr_t);
extern int pr_pg_begin_release(uintptr_t);
extern void pr_pg_return(size_t,uintptr_t);
extern int pr_pg_enqueue_reset(size_t,uintptr_t);
void pr_pg_close_physical(uintptr_t conn){__real_PQfinish((PGconn *)conn);}

static int probe_tracking;
static _Thread_local unsigned probe_leases;
/* The synchronous owner stays on scope zero. Only a qualified Fiber owner
 * selects nonzero scopes. Leases stay attached to their original world,
 * even while another world runs on this OS thread. */
enum { PROBE_SCOPE_COUNT=33, PROBE_SCOPE_LEASES=64 };
static _Thread_local unsigned probe_scope;
static _Thread_local PGconn *probe_world_leases[PROBE_SCOPE_COUNT][PROBE_SCOPE_LEASES];
void pr_pg_probe_tracking_enable(void){probe_tracking=1;}
void pr_pg_probe_scope(unsigned scope){
    if(scope>=PROBE_SCOPE_COUNT||(!probe_tracking&&scope))abort();
    probe_scope=scope;
}
unsigned pr_pg_probe_active_leases(void){
    if(!probe_scope)return probe_leases;
    unsigned n=0;
    for(unsigned i=0;i<PROBE_SCOPE_LEASES;i++)n+=probe_world_leases[probe_scope][i]!=NULL;
    return n;
}
static void probe_pg_acquired(PGconn *conn){
    if(!probe_tracking)return;
    if(!probe_scope){++probe_leases;return;}
    for(unsigned i=0;i<PROBE_SCOPE_LEASES;i++){
        if(!probe_world_leases[probe_scope][i]){
            probe_world_leases[probe_scope][i]=conn;return;
        }
    }
    abort();
}
static void probe_pg_released(PGconn *conn){
    if(!probe_tracking)return;
    if(!probe_scope){if(!probe_leases)abort();--probe_leases;return;}
    for(unsigned i=0;i<PROBE_SCOPE_LEASES;i++){
        if(probe_world_leases[probe_scope][i]==conn){
            probe_world_leases[probe_scope][i]=NULL;return;
        }
    }
    abort(); /* cannot release a lease from a sibling or root world */
}
static pthread_once_t pool_once=PTHREAD_ONCE_INIT;
static PQconninfoOption *pool_options[16];
static size_t pool_count;
extern int pr_db_scope_cooperative_mode(void);
static int dynamic_pool,dynamic_isekai;
static char dynamic_host[16],dynamic_port[6];
static int pool_config_ok=1;
static _Atomic(PQnoticeProcessor) original_processor;
static const char *option(PQconninfoOption *opts,const char *key){
    for(;opts && opts->keyword;opts++)if(!strcmp(opts->keyword,key))return opts->val;
    return NULL;
}
static int decimal(const char *s,long low,long high){
    if(!s||!*s)return 0;
    for(const char *p=s;*p;p++)if(*p<'0'||*p>'9')return 0;
    errno=0;long n=strtol(s,NULL,10);
    return !errno&&n>=low&&n<=high;
}
/* Explicit UTF8 only: omitted encoding and other encodings remain distinct. */
static int utf8_option(const char *s){return s&&!strcasecmp(s,"UTF8");}
static int same_option(PQconninfoOption *a,PQconninfoOption *b,const char *key){
    const char *x=option(a,key),*y=option(b,key);
    return (!x&&!y)||(x&&y&&!strcmp(x,y));
}
static int same_identity(PQconninfoOption *a,PQconninfoOption *b){
    return same_option(a,b,"host")&&same_option(a,b,"port")&&same_option(a,b,"user")&&same_option(a,b,"dbname");
}
static int compatible_environment(void){
    const char *overrides[]={"PGHOSTADDR","PGSERVICE","PGSERVICEFILE","PGOPTIONS","PGCLIENTENCODING","PGAPPNAME","PGTARGETSESSIONATTRS","PGGSSENCMODE",NULL};
    for(int i=0;overrides[i];i++)if(getenv(overrides[i]))return 0;
    return 1;
}
static int configure_profile(size_t id,const char *dsn,const char *size,const char *idle){
    if(!dsn||!*dsn||!decimal(size,1,256)||!decimal(idle,1,3600))return 0;
    PQconninfoOption *opts=PQconninfoParse(dsn,NULL);
    if(!opts)return 0;
    const char *host=option(opts,"host"),*port=option(opts,"port"),*ssl=option(opts,"sslmode"),
        *user=option(opts,"user"),*db=option(opts,"dbname"),*pw=option(opts,"password"),*ct=option(opts,"connect_timeout");
    int valid=host&&(!strcmp(host,"127.0.0.1")||!strcmp(host,"::1"))&&decimal(port,1,65535)&&
        ssl&&!strcmp(ssl,"disable")&&user&&*user&&db&&*db&&pw&&*pw&&decimal(ct,2,10);
    const char *encoding=option(opts,"client_encoding");
    if(encoding&&!utf8_option(encoding))valid=0;
    for(PQconninfoOption *p=opts;p->keyword;p++)if(p->val &&
        strcmp(p->keyword,"client_encoding")&&strcmp(p->keyword,"host")&&strcmp(p->keyword,"port")&&strcmp(p->keyword,"sslmode")&&
        strcmp(p->keyword,"user")&&strcmp(p->keyword,"dbname")&&strcmp(p->keyword,"password")&&strcmp(p->keyword,"connect_timeout"))valid=0;
    if(!compatible_environment())valid=0;
    for(size_t i=0;i<pool_count;i++)if(same_identity(opts,pool_options[i]))valid=0;
    if(valid&&pr_pg_configure(id,(size_t)strtol(size,NULL,10),(size_t)strtol(idle,NULL,10))){
        pool_options[pool_count++]=opts;return 1;
    }
    PQconninfoFree(opts);return 0;
}
static void configure_pool(void){
    const char *flag=getenv("TENSEKAI_EXPERIMENTAL_DYNAMIC_PG");
    if(flag){
        const char *host=getenv("TENSEKAI_DYNAMIC_PG_UPSTREAM_HOST"),*port=getenv("TENSEKAI_DYNAMIC_PG_UPSTREAM_PORT"),*max=getenv("TENSEKAI_DYNAMIC_PG_MAX");
        if(!max)max="64";
        if(strcmp(flag,"1")||getenv("TENSEKAI_PG_POOL_COUNT")||getenv("TENSEKAI_PG_POOL_DSN")||getenv("TENSEKAI_PG_POOL_SIZE")
           ||!host||(strcmp(host,"127.0.0.1")&&strcmp(host,"::1"))||!decimal(port,1,65535)||!decimal(max,1,256)
           ||!compatible_environment()||!PQisthreadsafe()||!pr_pg_dynamic_enable((size_t)strtol(max,NULL,10))){
            pool_config_ok=0;return;
        }
        snprintf(dynamic_host,sizeof(dynamic_host),"%s",host);
        snprintf(dynamic_port,sizeof(dynamic_port),"%ld",strtol(port,NULL,10));
        dynamic_isekai=pr_db_scope_cooperative_mode();
        dynamic_pool=1;fprintf(stderr,"PG_DYNAMIC_CLASSIC_READY max=%s\n",max);return;
    }
    const char *count=getenv("TENSEKAI_PG_POOL_COUNT");
    if(count){
        if(!decimal(count,0,16)){pool_config_ok=0;return;}
        for(size_t id=1;id<=(size_t)strtol(count,NULL,10);id++){
            char key[80];snprintf(key,sizeof(key),"TENSEKAI_PG_POOL_%zu_DSN",id);const char *dsn=getenv(key);
            snprintf(key,sizeof(key),"TENSEKAI_PG_POOL_%zu_MAX",id);const char *size=getenv(key);
            snprintf(key,sizeof(key),"TENSEKAI_PG_POOL_%zu_IDLE_SECONDS",id);const char *idle=getenv(key);
            if(!configure_profile(id,dsn,size,idle?idle:"60")){pool_config_ok=0;break;}
        }
    }else{
        const char *dsn=getenv("TENSEKAI_PG_POOL_DSN"),*size=getenv("TENSEKAI_PG_POOL_SIZE");
        if(dsn||size)pool_config_ok=configure_profile(1,dsn,size,"60");
    }
    if(!pool_config_ok)fprintf(stderr,"POSTGRES_LIBPQ_POOL_CONFIG_REJECTED\n");
}
int pr_pg_pool_init(void){pthread_once(&pool_once,configure_pool);return pool_config_ok;}
// Return 0 for an ordinary nonmatching profile, -1 for a matching profile
// with invalid credentials, otherwise the immutable profile ID.
static int matches_pool(const char *info){
    pthread_once(&pool_once,configure_pool);
    if(!pool_count||!info)return 0;
    PQconninfoOption *opts=PQconninfoParse(info,NULL);
    if(!opts)return 0;
    int selected=0;
    for(size_t i=0;i<pool_count;i++){
        PQconninfoOption *q=pool_options[i];
        if(!same_identity(opts,q))continue;
        int equal=1,password_ok=1;
        for(PQconninfoOption *p=opts;p->keyword&&q->keyword;p++,q++){
            if(strcmp(p->keyword,q->keyword)){equal=0;break;}
            int same=(!p->val&&!q->val)||(p->val&&q->val&&!strcmp(p->val,q->val));
            if(!strcmp(p->keyword,"client_encoding")&&utf8_option(p->val)&&utf8_option(q->val))same=1;
            if(!strcmp(p->keyword,"password"))password_ok=same;
            else if(!same){equal=0;break;}
        }
        if(equal){selected=password_ok&&compatible_environment()?(int)i+1:-1;break;}
    }
    PQconninfoFree(opts);return selected;
}
static void quiet_notice(void *arg,const char *msg){(void)arg;(void)msg;}
static int utf8(PGconn *conn){
    const char *s=PQparameterStatus(conn,"client_encoding");return s&&!strcmp(s,"UTF8");
}
static int clear_notifies(PGconn *conn){
    for(int i=0;i<1024;i++){PGnotify *n=PQnotifies(conn);if(!n)return 1;PQfreemem(n);}
    return 0;
}
// An idle backend has no expected wire traffic after acknowledged reset.
// A readable socket may contain a FATAL message followed by EOF; libpq can
// retain CONNECTION_OK until that message is parsed. Do not consume and
// accidentally hide the evidence of a dead idle backend. Quarantine ANY
// unexpected readiness (including benign asynchronous notices).
static int socket_quiet(PGconn *conn){
    int fd=PQsocket(conn);if(fd<0)return 0;
    struct pollfd p={.fd=fd,.events=POLLIN};
    return poll(&p,1,0)==0;
}
static int idle_healthy(PGconn *conn){
    return PQstatus(conn)==CONNECTION_OK&&PQpipelineStatus(conn)==PQ_PIPELINE_OFF&&
        !PQisBusy(conn)&&PQtransactionStatus(conn)==PQTRANS_IDLE&&
        clear_notifies(conn)&&utf8(conn)&&socket_quiet(conn);
}
static int64_t monotonic_ms(void){
    struct timespec ts;if(clock_gettime(CLOCK_MONOTONIC,&ts))return -1;
    return (int64_t)ts.tv_sec*1000+ts.tv_nsec/1000000;
}
static int wait_io(PGconn *conn,short events,int64_t deadline){
    for(;;){
        int64_t now=monotonic_ms();if(now<0||now>=deadline)return 0;
        struct pollfd fd={.fd=PQsocket(conn),.events=events};
        if(fd.fd<0)return 0;
        int ret=poll(&fd,1,(int)(deadline-now));
        if(ret<0&&errno==EINTR)continue;
        return ret>0&&!(fd.revents&(POLLERR|POLLHUP|POLLNVAL))&&(fd.revents&events);
    }
}
// Nonblocking reset I/O with one absolute deadline. Never drain an unknown
// in-progress application query; only consume results of our own commands.
static int reset_command(PGconn *conn,const char *sql,int64_t deadline){
    if(!PQsendQuery(conn,sql))return 0;
    for(;;){int f=PQflush(conn);if(f==0)break;if(f<0||!wait_io(conn,POLLOUT,deadline))return 0;}
    int count=0;
    for(;;){
        int64_t now=monotonic_ms();if(now<0||now>=deadline)return 0;
        if(PQisBusy(conn)){
            if(!PQconsumeInput(conn))return 0;
            if(PQisBusy(conn)){if(!wait_io(conn,POLLIN,deadline))return 0;continue;}
        }
        PGresult *r=PQgetResult(conn);
        if(!r)break;
        int ok=PQresultStatus(r)==PGRES_COMMAND_OK;PQclear(r);
        if(!ok||++count!=1)return 0;
    }
    return count==1&&PQtransactionStatus(conn)==PQTRANS_IDLE;
}
static int reset_session(PGconn *conn){
    __real_PQsetNoticeProcessor(conn,quiet_notice,NULL);
    if(PQstatus(conn)!=CONNECTION_OK||PQpipelineStatus(conn)!=PQ_PIPELINE_OFF||
       !PQconsumeInput(conn)||PQisBusy(conn))return 0;
    PGTransactionStatusType t=PQtransactionStatus(conn);
    if(t!=PQTRANS_IDLE&&t!=PQTRANS_INTRANS&&t!=PQTRANS_INERROR)return 0;
    if(PQsetnonblocking(conn,1))return 0;
    int64_t now=monotonic_ms();if(now<0)return 0;
    int64_t deadline=now+2000;
    if(t!=PQTRANS_IDLE&&!reset_command(conn,"ROLLBACK",deadline))return 0;
    if(!reset_command(conn,"DISCARD ALL",deadline))return 0;
    if(PQsetnonblocking(conn,0))return 0;
    PQsetErrorVerbosity(conn,PQERRORS_DEFAULT);
    PQsetErrorContextVisibility(conn,PQSHOW_CONTEXT_ERRORS);
    return idle_healthy(conn);
}
// Called only for a Rust-reserved idle handle; no PHP-owned callback or
// application query can run on it. Consume exactly our one SELECT 1 result.
int pr_pg_probe_idle(uintptr_t ptr,uint64_t timeout_ms){
    PGconn *conn=(PGconn *)ptr;
    int64_t now=monotonic_ms();if(!conn||now<0||!timeout_ms||timeout_ms>10000||!idle_healthy(conn))return 0;
    int64_t deadline=now+(int64_t)timeout_ms;
    if(PQsetnonblocking(conn,1)||!PQsendQuery(conn,"SELECT 1"))return 0;
    for(;;){int f=PQflush(conn);if(f==0)break;if(f<0||!wait_io(conn,POLLOUT,deadline))return 0;}
    int count=0;
    for(;;){
        int64_t current=monotonic_ms();
        if(current<0||current>=deadline||!PQconsumeInput(conn))return 0;
        if(PQisBusy(conn)){if(!wait_io(conn,POLLIN,deadline))return 0;continue;}
        PGresult *r=PQgetResult(conn);if(!r)break;
        int ok=PQresultStatus(r)==PGRES_TUPLES_OK&&PQntuples(r)==1&&PQnfields(r)==1&&
            !PQgetisnull(r,0,0)&&PQgetlength(r,0,0)==1&&PQgetvalue(r,0,0)[0]=='1';
        PQclear(r);if(!ok||++count!=1)return 0;
    }
    return count==1&&!PQsetnonblocking(conn,0)&&idle_healthy(conn);
}
// Reconnect using only the already validated immutable administrator profile.
// Numeric loopback address; no SQL replay or PHP callback registration.
uintptr_t pr_pg_reconnect_idle(size_t id,uint64_t timeout_ms){
    int64_t now=monotonic_ms();if(!id||id>pool_count||now<0||!timeout_ms||timeout_ms>10000||!compatible_environment())return 0;
    int64_t deadline=now+(int64_t)timeout_ms;
    const char *keys[9],*values[9];size_t n=0;
    for(PQconninfoOption *p=pool_options[id-1];p->keyword;p++)if(p->val){
        if(n>=8)return 0;keys[n]=p->keyword;values[n++]=p->val;
    }
    keys[n]=NULL;values[n]=NULL;
    PGconn *conn=__real_PQconnectStartParams(keys,values,0);if(!conn)return 0;
    PostgresPollingStatusType state=PGRES_POLLING_WRITING;
    for(;;){
        int64_t current=monotonic_ms();if(current<0||current>=deadline)goto fail;
        if(state==PGRES_POLLING_OK)break;
        if(state==PGRES_POLLING_FAILED)goto fail;
        if(state==PGRES_POLLING_READING&&!wait_io(conn,POLLIN,deadline))goto fail;
        if(state==PGRES_POLLING_WRITING&&!wait_io(conn,POLLOUT,deadline))goto fail;
        state=PQconnectPoll(conn);
    }
    const char *addr=PQhostaddr(conn);
    if(!addr||(strcmp(addr,"127.0.0.1")&&strcmp(addr,"::1"))||PQsslInUse(conn)||
       !PQconnectionUsedPassword(conn)||PQsetnonblocking(conn,0))goto fail;
    __real_PQsetNoticeProcessor(conn,quiet_notice,NULL);
    if(!idle_healthy(conn))goto fail;
    return (uintptr_t)conn;
fail:
    __real_PQfinish(conn);return 0;
}
/* The physical connect is also an owner-local operation. Its stock libpq
 * state machine determines read/write interest, and timeout/cancel destroys
 * the unfinished session before releasing the reserved capacity. */
static PGconn *cooperative_connect_poll(PGconn *conn,int64_t deadline){
    if(!conn)return NULL;
    PostgresPollingStatusType state=PGRES_POLLING_WRITING;
    for(;;){
        if(state==PGRES_POLLING_OK){
            if(!PQsetnonblocking(conn,0))return conn;
            break;
        }
        if(state==PGRES_POLLING_FAILED)return conn;
        int64_t now=monotonic_ms();
        if(now<0||now>=deadline)break;
        if(state==PGRES_POLLING_READING||state==PGRES_POLLING_WRITING){
            int interest=state==PGRES_POLLING_READING?PR_WAIT_READ:PR_WAIT_WRITE;
            if(pr_isekai_wait_fd(PQsocket(conn),(uint64_t)(deadline-now),interest)!=1)break;
        }
        state=PQconnectPoll(conn);
    }
    __real_PQfinish(conn);
    /* A deliberately invalid option returns a normal libpq error handle
     * without a network attempt, preserving PDO's synchronous error API. */
    return __real_PQconnectdb("tensekai_pool_connect_cancelled=1");
}
static PGconn *cooperative_connect(const char *info,int64_t deadline){
    return cooperative_connect_poll(__real_PQconnectStart(info),deadline);
}
/* Explicit local authentication only. The experimental registered Isekai
 * path uses the same stock libpq connection state machine with the fixed
 * operator endpoint. Unsupported options fail closed. */
static PGconn *dynamic_connect(const char *info,int *selected){
    *selected=0;
    if(!dynamic_pool||!info)return NULL;
    PQconninfoOption *opts=PQconninfoParse(info,NULL);
    if(!opts)return NULL;
    /* libpq returns one canonical entry per option. Collect the populated
     * entries and enforce the existing allow-list in one pass, rather than
     * walking the full option table once per field and then again. */
    const char *host=NULL,*port=NULL,*ssl=NULL,*user=NULL,*db=NULL,*pw=NULL,*ct=NULL,*encoding=NULL;
    int allowed=1;
    for(PQconninfoOption *p=opts;p->keyword;p++){
        if(!p->val)continue;
        if(!strcmp(p->keyword,"host"))host=p->val;
        else if(!strcmp(p->keyword,"port"))port=p->val;
        else if(!strcmp(p->keyword,"sslmode"))ssl=p->val;
        else if(!strcmp(p->keyword,"user"))user=p->val;
        else if(!strcmp(p->keyword,"dbname"))db=p->val;
        else if(!strcmp(p->keyword,"password"))pw=p->val;
        else if(!strcmp(p->keyword,"connect_timeout"))ct=p->val;
        else if(!strcmp(p->keyword,"client_encoding"))encoding=p->val;
        else allowed=0;
    }
    if(!host||strcmp(host,"tensekai-db.invalid")){PQconninfoFree(opts);return NULL;}
    *selected=1;
    int valid=allowed&&(!port||!strcmp(port,"5432"))&&ssl&&!strcmp(ssl,"disable")&&
        user&&*user&&strlen(user)<=128&&db&&*db&&strlen(db)<=128&&pw&&*pw&&strlen(pw)<=1024&&
        decimal(ct,2,10)&&(!encoding||utf8_option(encoding))&&compatible_environment()&&
        (!pr_isekai_cooperative_acquire()||dynamic_isekai);
    if(!valid){PQconninfoFree(opts);return __real_PQconnectdb("tensekai_pool_unsupported_connection=1");}
    const char *keys[9]={"host","port","dbname","user","password","sslmode","connect_timeout",NULL,NULL};
    const char *values[9]={dynamic_host,dynamic_port,db,user,pw,"disable",ct,NULL,NULL};
    if(encoding){keys[7]="client_encoding";values[7]="UTF8";}
    int64_t wait_deadline=monotonic_ms()+3000;
    for(int attempt=0;attempt<257;attempt++){
        size_t id=0;uintptr_t ptr=0;
        int kind=pr_pg_dynamic_checkout(user,pw,db,ct,encoding?"UTF8":"",&id,&ptr);
        if(kind==3){
            if(!dynamic_isekai||!pr_isekai_cooperative_acquire()){PQconninfoFree(opts);return __real_PQconnectdb("tensekai_pool_saturated=1");}
            uint64_t ticket=0;int fd=pr_pg_dynamic_waiter_register(&ticket);
            int64_t now=monotonic_ms();
            if(fd<0){PQconninfoFree(opts);return __real_PQconnectdb("tensekai_pool_saturated=1");}
            int woke=now>=0&&now<wait_deadline&&pr_isekai_wait_fd(fd,(uint64_t)(wait_deadline-now),PR_WAIT_READ)==1;
            pr_pg_dynamic_waiter_cancel(ticket);
            if(!woke){PQconninfoFree(opts);return __real_PQconnectdb("tensekai_pool_saturated=1");}
            continue;
        }
        if(!kind){PQconninfoFree(opts);return __real_PQconnectdb("tensekai_pool_saturated=1");}
        if(kind==1){
            int cooperative=dynamic_isekai&&pr_isekai_cooperative_acquire();
            int64_t deadline=monotonic_ms()+(int64_t)strtol(ct,NULL,10)*1000;
            PGconn *conn=cooperative?
                cooperative_connect_poll(__real_PQconnectStartParams(keys,values,0),deadline):
                __real_PQconnectdbParams(keys,values,0);
            const char *addr=conn?PQhostaddr(conn):NULL;
            int authorized=conn&&PQstatus(conn)==CONNECTION_OK&&addr&&!strcmp(addr,dynamic_host)&&
                PQuser(conn)&&!strcmp(PQuser(conn),user)&&PQdb(conn)&&!strcmp(PQdb(conn),db)&&
                !PQsslInUse(conn)&&utf8(conn)&&PQconnectionUsedPassword(conn);
            if(!authorized){
                if(conn)__real_PQfinish(conn);
                pr_pg_dynamic_new_done(id,0);PQconninfoFree(opts);
                return __real_PQconnectdb("tensekai_pool_invalid_credentials=1");
            }
            PQnoticeProcessor previous=__real_PQsetNoticeProcessor(conn,NULL,NULL),empty=NULL;
            atomic_compare_exchange_strong(&original_processor,&empty,previous);
            PQconninfoFree(opts);
            if(!pr_pg_dynamic_new_done(id,(uintptr_t)conn))return __real_PQconnectdb("tensekai_pool_retired_generation=1");
            probe_pg_acquired(conn);return conn;
        }
        PGconn *conn=(PGconn *)ptr;
        if(idle_healthy(conn)&&PQuser(conn)&&!strcmp(PQuser(conn),user)&&PQdb(conn)&&!strcmp(PQdb(conn),db)){
            PQnoticeProcessor original=atomic_load(&original_processor);
            if(original)__real_PQsetNoticeProcessor(conn,original,NULL);
            probe_pg_acquired(conn);pr_pg_dynamic_reused();PQconninfoFree(opts);return conn;
        }
        int owned=pr_pg_dynamic_begin_release(ptr);
        if(!owned)abort();
        pr_pg_dynamic_return(id,ptr,0);
    }
    PQconninfoFree(opts);return __real_PQconnectdb("tensekai_pool_unavailable=1");
}
PGconn *__wrap_PQconnectdb(const char *info) {
    COUNT(sync_calls);
    if(dynamic_pool){
        int selected=0;PGconn *result=dynamic_connect(info,&selected);
        if(selected)return result;
    }
    int selected=matches_pool(info);
    if(!selected)return __real_PQconnectdb(info);
    if(selected<0)return __real_PQconnectdb("tensekai_pool_invalid_credentials=1");
    size_t id=(size_t)selected;
    int cooperative=pr_isekai_cooperative_acquire();
    int64_t deadline=monotonic_ms()+3000;
    for(int attempts=0;attempts<257;attempts++){
        uintptr_t ptr=0;int kind=cooperative?pr_pg_checkout_cooperative(id,&ptr):pr_pg_checkout(id,&ptr);
        if(kind==3){
            uint64_t ticket=0;
            int fd=pr_pg_waiter_register(id,&ticket);
            if(fd<0){pr_pg_note_saturated(id);return __real_PQconnectdb("tensekai_pool_saturated=1");}
            do{
                int64_t now=monotonic_ms();
                if(now<0||now>=deadline||pr_isekai_wait_fd(fd,(uint64_t)(deadline-now),PR_WAIT_READ)!=1){
                    pr_pg_waiter_cancel(id,ticket);
                    pr_pg_note_saturated(id);return __real_PQconnectdb("tensekai_pool_saturated=1");
                }
                kind=pr_pg_waiter_checkout(id,ticket,&ptr);
            }while(kind==3);
            if(!kind)pr_pg_waiter_cancel(id,ticket);
        }
        if(!kind)return __real_PQconnectdb("tensekai_pool_saturated=1");
        if(kind==1){
            PGconn *conn=cooperative?cooperative_connect(info,deadline):__real_PQconnectdb(info);
            if(!conn||PQstatus(conn)!=CONNECTION_OK){pr_pg_new_done(id,0);return conn;}
            // Never retain a session authenticated through trust or another method
            // that did not actually verify the configured password.
            const char *addr=PQhostaddr(conn);
            if(!addr||(strcmp(addr,"127.0.0.1")&&strcmp(addr,"::1"))||PQsslInUse(conn)||!utf8(conn)||!PQconnectionUsedPassword(conn)){
                __real_PQfinish(conn);pr_pg_new_done(id,0);return __real_PQconnectdb("tensekai_pool_unsupported_connection=1");
            }
            PQnoticeProcessor previous=__real_PQsetNoticeProcessor(conn,NULL,NULL),empty=NULL;
            atomic_compare_exchange_strong(&original_processor,&empty,previous);
            probe_pg_acquired(conn);
            pr_pg_new_done(id,(uintptr_t)conn);return conn;
        }
        PGconn *conn=(PGconn *)ptr;
        if(idle_healthy(conn)){
            PQnoticeProcessor original=atomic_load(&original_processor);
            if(original)__real_PQsetNoticeProcessor(conn,original,NULL);
            probe_pg_acquired(conn);
            pr_pg_reused(id);return conn;
        }
        pr_pg_begin_release(ptr);__real_PQfinish(conn);pr_pg_return(id,0);
    }
    return __real_PQconnectdb("tensekai_pool_unavailable=1");
}
PGconn *__real_PQconnectdbParams(const char *const *,const char *const *,int);
PGconn *__wrap_PQconnectdbParams(const char *const *keys,const char *const *values,int expand) {
    COUNT(params_calls); return __real_PQconnectdbParams(keys,values,expand);
}
PGconn *__real_PQconnectStart(const char *);
PGconn *__wrap_PQconnectStart(const char *info) {
    COUNT(start_calls); return __real_PQconnectStart(info);
}
PGconn *__real_PQconnectStartParams(const char *const *,const char *const *,int);
PGconn *__wrap_PQconnectStartParams(const char *const *keys,const char *const *values,int expand) {
    COUNT(start_params_calls); return __real_PQconnectStartParams(keys,values,expand);
}
// Called exclusively by the releasing owner or a native reset worker.
// On error close before releasing capacity. Successful return proves the
// same ACK, baseline and socket-health checks as the synchronous path.
static int reset_physical(uintptr_t ptr,int close_on_error){
    PGconn *conn=(PGconn *)ptr;
    uint64_t wall=phase_enabled?phase_clock(CLOCK_MONOTONIC):0;
    uint64_t cpu=phase_enabled?phase_clock(CLOCK_THREAD_CPUTIME_ID):0;
    int clean=reset_session(conn);
    if(phase_enabled){
        uint64_t wall_end=phase_clock(CLOCK_MONOTONIC),cpu_end=phase_clock(CLOCK_THREAD_CPUTIME_ID);
        if(wall&&wall_end>=wall)atomic_fetch_add_explicit(&pg_reset_wall,wall_end-wall,memory_order_relaxed);
        if(cpu&&cpu_end>=cpu)atomic_fetch_add_explicit(&pg_reset_cpu,cpu_end-cpu,memory_order_relaxed);
        atomic_fetch_add_explicit(&pg_reset_count,1,memory_order_relaxed);
    }
    if(!clean&&close_on_error)__real_PQfinish(conn);
    return clean;
}
int pr_pg_reset_physical(uintptr_t ptr){return reset_physical(ptr,1);}
/* Dynamic registry owns the live handle and closes it only after the
 * releasing record has been removed, including reset failure. */
int pr_pg_dynamic_reset_physical(uintptr_t ptr){return reset_physical(ptr,0);}
void __real_PQfinish(PGconn *);
void __wrap_PQfinish(PGconn *conn) {
    COUNT(finish_calls);
    if(dynamic_pool){
        int dynamic_owned=pr_pg_dynamic_begin_release((uintptr_t)conn);
        if(dynamic_owned){
            probe_pg_released(conn);
            size_t id=(size_t)(dynamic_owned<0?-dynamic_owned:dynamic_owned);
            uintptr_t original=(uintptr_t)conn;
            if(dynamic_owned<0){pr_pg_dynamic_return(id,original,0);}
            else{
                if(dynamic_isekai&&async_reset_candidate){
                    __real_PQsetNoticeProcessor(conn,quiet_notice,NULL);
                    if(pr_pg_dynamic_enqueue_reset(id,original))return;
                }
                int clean=reset_physical(original,0);pr_pg_dynamic_return(id,original,clean);
            }
            return;
        }
    }
    int owned=pr_pg_begin_release((uintptr_t)conn);
    if(!owned){__real_PQfinish(conn);return;}
    probe_pg_released(conn);
    size_t id=(size_t)(owned<0?-owned:owned);
    if(owned>0){
        // Remove any PHP-owned notice processor/reference on the calling
        // thread before transferring to a native-only worker. Nondefault
        // notice receivers and tracing already taint the handle.
        if(async_reset_candidate){
            __real_PQsetNoticeProcessor(conn,quiet_notice,NULL);
            if(pr_pg_enqueue_reset(id,(uintptr_t)conn))return;
        }
        int clean=pr_pg_reset_physical((uintptr_t)conn);
        pr_pg_return(id,clean?(uintptr_t)conn:0);return;
    }
    __real_PQfinish(conn);pr_pg_return(id,0);
}
void __real_PQreset(PGconn *);
void __wrap_PQreset(PGconn *conn) {
    COUNT(reset_calls); pr_pg_taint((uintptr_t)conn); __real_PQreset(conn);
}
PQnoticeProcessor __real_PQsetNoticeProcessor(PGconn *,PQnoticeProcessor,void *);
PQnoticeProcessor __wrap_PQsetNoticeProcessor(PGconn *conn,PQnoticeProcessor cb,void *arg) {
    COUNT(notice_processor_calls); return __real_PQsetNoticeProcessor(conn,cb,arg);
}
PQnoticeReceiver __real_PQsetNoticeReceiver(PGconn *,PQnoticeReceiver,void *);
PQnoticeReceiver __wrap_PQsetNoticeReceiver(PGconn *conn,PQnoticeReceiver cb,void *arg) {
    COUNT(notice_receiver_calls); if(cb)pr_pg_taint((uintptr_t)conn); return __real_PQsetNoticeReceiver(conn,cb,arg);
}

// Preserve stock behavior for tracing and explicit reconnect, but do not
// retain a handle that may contain application-owned FILE/callback state.
int __real_PQresetStart(PGconn *);
int __wrap_PQresetStart(PGconn *conn){pr_pg_taint((uintptr_t)conn);return __real_PQresetStart(conn);}
void __real_PQtrace(PGconn *,FILE *);
void __wrap_PQtrace(PGconn *conn,FILE *f){pr_pg_taint((uintptr_t)conn);__real_PQtrace(conn,f);}
