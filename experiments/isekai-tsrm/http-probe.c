/* Disposable loopback HTTP/SAPI scheduler gate, not a production HTTP parser.
 * One owning OS thread, up to 32 detached TSRM slots. Readiness via timerfd/poll.
 * No Zend pointer crosses a thread or survives request shutdown. */
#include <stdio.h>
#include <stdlib.h>
#include <stdint.h>
#include <string.h>
#include <errno.h>
#include <unistd.h>
#include <poll.h>
#include <pthread.h>
#include <sys/socket.h>
#include <sys/timerfd.h>
#include <sys/time.h>
#include <netinet/in.h>
#include "php.h"
#include "SAPI.h"
#include "php_variables.h"
#include "sapi/embed/php_embed.h"
#include "zend_alloc.h"
#include "zend_exceptions.h"
#include "zend_fibers.h"
#include "TSRM.h"
extern int tensekai_tsrm_probe_create(int);
extern int tensekai_tsrm_probe_select(int);
extern int tensekai_tsrm_probe_destroy(int);
#define CHECK(c, m) do { if (!(c)) { fprintf(stderr,"ISEKAI_HTTP_FAIL %s (line %d)\n",m,__LINE__); fflush(stderr); _Exit(1); } } while (0)
enum { CAP=32 };
#ifdef ISEKAI_TOKIO
extern int isekai_ready_init(void);
extern uint64_t isekai_ready_submit(uint32_t,uint64_t,int,uint64_t);
extern int isekai_ready_cancel(uint32_t,uint64_t,uint64_t);
extern int isekai_ready_take(uint64_t,uint32_t*,uint64_t*,uint64_t*,int*);
extern int isekai_ready_pending(void);
extern int isekai_ready_shutdown(void);
#endif
typedef struct {
    int fd, timer, token, cancel, status, sent;
    char uri[96], query[96], cookie[96], auth[96], body[256], headers[4096], output[2048];
    size_t body_len, body_pos, header_len, output_len;
    void *cache, *heap, *eg, *sg;
} request;
static request slots[CAP];
#ifdef ISEKAI_ROUTER
static int router_live[CAP],router_created[CAP];
static uint64_t router_gen[CAP],router_ticket[CAP];
static void *router_root_cache,*router_root_heap;
#endif
static pthread_t owner;
static void select_slot(int id) {
    CHECK(pthread_equal(owner,pthread_self()),"owner thread");
    CHECK(tensekai_tsrm_probe_select(id),"TSRM select");
}
static request *current(void) { return (request *)SG(server_context); }
static void append(char *dst,size_t cap,size_t *used,const char *src,size_t n) {
    CHECK(*used<cap && n<cap-*used,"bounded response buffer");
    memcpy(dst+*used,src,n); *used+=n; dst[*used]=0;
}
static size_t write_body(const char *data,size_t n) {
    request *r=current();
    CHECK(r!=NULL,"output outside request");
    append(r->output,sizeof(r->output),&r->output_len,data,n); return n;
}
static void flush_body(void *context) { (void)context; }
static size_t read_body(char *data,size_t n) {
    request *r=current();
    if(!r)return 0;
    size_t available=r->body_len-r->body_pos;
    if(n>available)n=available;
    memcpy(data,r->body+r->body_pos,n); r->body_pos+=n; return n;
}
static char *read_cookies(void) { request *r=current(); return r?r->cookie:NULL; }
static void server_vars(zval *vars) {
    request *r=current();
    if(!r)return;
    char length[32]; snprintf(length,sizeof(length),"%zu",r->body_len);
    php_register_variable("REQUEST_METHOD","POST",vars);
    php_register_variable("REQUEST_URI",r->uri,vars);
    php_register_variable("QUERY_STRING",r->query,vars);
    php_register_variable("CONTENT_TYPE","application/x-www-form-urlencoded",vars);
    php_register_variable("CONTENT_LENGTH",length,vars);
    php_register_variable("HTTP_X_PROBE",r->auth,vars);
    php_register_variable("HTTP_COOKIE",r->cookie,vars);
    php_register_variable("SERVER_PROTOCOL","HTTP/1.1",vars);
}
static int send_headers(sapi_headers_struct *headers) {
    request *r=current();
    CHECK(r && !r->sent,"response header ownership");
    r->sent=1; r->status=headers->http_response_code;
    zend_llist_position pos;
    sapi_header_struct *h=zend_llist_get_first_ex(&headers->headers,&pos);
    while(h) {
        append(r->headers,sizeof(r->headers),&r->header_len,h->header,h->header_len);
        append(r->headers,sizeof(r->headers),&r->header_len,"\r\n",2);
        h=zend_llist_get_next_ex(&headers->headers,&pos);
    }
    return SAPI_HEADER_SENT_SUCCESSFULLY;
}
static void eval_ok(const char *code,const char *label) {
    volatile int ok=0;
    zend_first_try { ok=zend_eval_string((char *)code,NULL,(char *)label)==SUCCESS && !EG(exception); }
    zend_catch { fprintf(stderr,"ISEKAI_HTTP_BAILOUT %s\n",label); _Exit(2); } zend_end_try();
    if(!ok && EG(exception)) {
        zend_object *ex=EG(exception); zval rv;
        zval *msg=zend_read_property(ex->ce,ex,"message",sizeof("message")-1,1,&rv);
        fprintf(stderr,"ISEKAI_HTTP_EXCEPTION %s: %s\n",label,msg&&Z_TYPE_P(msg)==IS_STRING?Z_STRVAL_P(msg):"(unknown)");
    }
    CHECK(ok,label);
}
static void send_all(int fd,const char *data,size_t n) {
    while(n) {
        ssize_t k=send(fd,data,n,MSG_NOSIGNAL);
        if(k<0 && errno==EINTR)continue;
        CHECK(k>0,"send response"); data+=k; n-=(size_t)k;
    }
}
/* Deliberately accept only the fixed, bounded fixture protocol on loopback.
 * Not an Internet-facing parser: no arbitrary headers/chunking/keepalive. */
static void receive_request(request *r,int fd) {
    memset(r,0,sizeof(*r)); r->fd=fd; r->timer=-1;
    struct timeval timeout={10,0};
    CHECK(setsockopt(fd,SOL_SOCKET,SO_RCVTIMEO,&timeout,sizeof(timeout))==0,"recv timeout");
    CHECK(setsockopt(fd,SOL_SOCKET,SO_SNDTIMEO,&timeout,sizeof(timeout))==0,"send timeout");
    char wire[2048]; size_t n=0; char *end=NULL;
    while(!end) {
        CHECK(n<sizeof(wire)-1,"header limit");
        ssize_t k=recv(fd,wire+n,sizeof(wire)-1-n,0);
        if(k<0&&errno==EINTR)continue;
        CHECK(k>0,"receive headers"); n+=(size_t)k; wire[n]=0;
        end=strstr(wire,"\r\n\r\n");
    }
    size_t head=(size_t)(end-wire)+4, len=0; int used=0;
    CHECK(sscanf(wire,"POST %95s HTTP/1.1\r\nHost: 127.0.0.1\r\nX-Probe: %95[^\r\n]\r\nCookie: %95[^\r\n]\r\nContent-Type: application/x-www-form-urlencoded\r\nContent-Length: %zu\r\nConnection: close\r\n\r\n%n",
        r->uri,r->auth,r->cookie,&len,&used)==4 && (size_t)used==head,"fixed request format");
    /* scanf whitespace also consumes CRLF, so validate body boundary by
     * requiring the exact fixture length and rejecting extra data. */
    CHECK(len>0&&len<sizeof(r->body)&&head+len<sizeof(wire),"body limit");
    CHECK(n<=head+len,"extra request data");
    while(n<head+len) {
        ssize_t k=recv(fd,wire+n,head+len-n,0);
        if(k<0&&errno==EINTR)continue;
        CHECK(k>0,"receive body"); n+=(size_t)k;
    }
    memcpy(r->body,wire+head,len); r->body[len]=0; r->body_len=len;
    used=0;
    CHECK(sscanf(r->uri,"/isekai?token=%d&cancel=%d%n",&r->token,&r->cancel,&used)==2 &&
        (size_t)used==strlen(r->uri)&&r->token>0&&(r->cancel==0||r->cancel==1),"fixture URI");
    snprintf(r->query,sizeof(r->query),"%s",strchr(r->uri,'?')+1);
}
static void verify(int id) {
    request *r=&slots[id];
    CHECK(current()==r && tsrm_get_ls_cache()==r->cache && zend_mm_get_heap()==r->heap &&
        (void *)&EG(symbol_table)==r->eg && (void *)&SG(request_info)==r->sg,"request resource ownership");
}
static void begin(int id,int create,void *root_cache,void *root_heap) {
    request *r=&slots[id];
    if(create)CHECK(tensekai_tsrm_probe_create(id),"create slot");
    select_slot(id);
    sapi_initialize_empty_request();
    SG(server_context)=r; SG(options)|=SAPI_OPTION_NO_CHDIR;
    SG(request_info).request_method="POST";
    SG(request_info).request_uri=r->uri;
    SG(request_info).query_string=r->query;
    SG(request_info).content_type="application/x-www-form-urlencoded";
    SG(request_info).content_length=(zend_long)r->body_len;
    SG(request_info).argc=0; SG(request_info).argv=NULL;
    CHECK(php_request_startup()==SUCCESS,"request startup");
    CHECK(!SG(headers_sent)&&!SG(request_info).no_headers,"unsent headers");
    CHECK(!zend_fiber_switch_blocked(),"new request fiber guard clear");
    r->cache=tsrm_get_ls_cache(); r->heap=zend_mm_get_heap();
    r->eg=&EG(symbol_table); r->sg=&SG(request_info);
    CHECK(r->cache!=root_cache&&r->heap!=root_heap,"distinct root");
#ifdef ISEKAI_ROUTER
    for(int j=0;j<CAP;j++)if(j!=id&&router_live[j])
#else
    for(int j=0;j<id;j++)
#endif
        CHECK(r->cache!=slots[j].cache&&r->heap!=slots[j].heap&&r->eg!=slots[j].eg&&r->sg!=slots[j].sg,"distinct active slots");
    verify(id);
    eval_ok("if(isset($GLOBALS['http_fiber'])||class_exists('HttpIsekaiState',false))throw new Exception('dirty generation');"
            "require getenv('ISEKAI_HTTP_FIXTURE');"
            "$GLOBALS['http_fiber']=new Fiber('isekai_http_handler');"
            "if($GLOBALS['http_fiber']->start()!=='waiting')throw new Exception('not suspended');","start HTTP Fiber");
    CHECK(!r->sent && !r->output_len,"response not committed before readiness");
    select_slot(-1);
}
static void finish_php(int id,int destroy,int abandoned) {
    request *r=&slots[id]; select_slot(id); verify(id);
    if(zend_fiber_switch_blocked()) {
        fprintf(stderr,"ISEKAI_HTTP_GUARD_LEAK slot=%d token=%d\n",id,r->token);
        CHECK(0,"live request guard contaminated");
    }
    if(abandoned)eval_ok("$GLOBALS['http_fiber']->throw(new RuntimeException('scheduler disconnect'));","disconnect HTTP Fiber");
    else if(r->cancel)eval_ok("$GLOBALS['http_fiber']->throw(new RuntimeException('scheduler cancel'));","cancel HTTP Fiber");
    else eval_ok("$GLOBALS['http_fiber']->resume('ready');","resume HTTP Fiber");
    eval_ok("if(!$GLOBALS['http_fiber']->isTerminated())throw new Exception('not terminated'); unset($GLOBALS['http_fiber']);","HTTP completion");
    CHECK(sapi_send_headers()==SUCCESS,"commit response headers");
    php_request_shutdown(NULL);
    CHECK(zend_fiber_switch_blocked(),"shutdown retains own fiber guard");
    CHECK(r->sent && r->output_len>0,"complete response");
    SG(server_context)=NULL;
    select_slot(-1);
    CHECK(!zend_fiber_switch_blocked(),"root guard unaffected by request shutdown");
    if(destroy)CHECK(tensekai_tsrm_probe_destroy(id),"destroy slot");
    CHECK(!zend_fiber_switch_blocked(),"root guard unaffected by slot destruction");
}

#ifndef ISEKAI_ROUTER
static void finish(int id,int destroy) {
    finish_php(id,destroy,0);
    request *r=&slots[id];
    char line[256];
    int n=snprintf(line,sizeof(line),"HTTP/1.1 %d %s\r\nContent-Length: %zu\r\nConnection: close\r\n",
        r->status,r->status==201?"Created":"Conflict",r->output_len);
    CHECK(n>0&&(size_t)n<sizeof(line),"response status");
    send_all(r->fd,line,(size_t)n); send_all(r->fd,r->headers,r->header_len);
    send_all(r->fd,"\r\n",2); send_all(r->fd,r->output,r->output_len);
    close(r->fd); close(r->timer);
}
int main(int argc,char **argv) {
    CHECK(argc==4,"usage: server rounds width fresh|reuse");
    int rounds=atoi(argv[1]),width=atoi(argv[2]),reuse=!strcmp(argv[3],"reuse");
    CHECK(rounds>0&&rounds<=256&&width>0&&width<=CAP&&(reuse||!strcmp(argv[3],"fresh")),"arguments");
    CHECK(getenv("ISEKAI_HTTP_FIXTURE")!=NULL,"fixture path");
    owner=pthread_self();
    php_embed_module.php_ini_ignore=1;
    php_embed_module.ub_write=write_body; php_embed_module.flush=flush_body;
    php_embed_module.read_post=read_body; php_embed_module.read_cookies=read_cookies;
    php_embed_module.register_server_variables=server_vars;
    php_embed_module.send_headers=send_headers;
    CHECK(php_embed_init(argc,argv)==SUCCESS,"embed startup");
    void *root_cache=tsrm_get_ls_cache(),*root_heap=zend_mm_get_heap();
    int listener=socket(AF_INET,SOCK_STREAM|SOCK_CLOEXEC,0);
    CHECK(listener>=0,"socket");
    struct sockaddr_in addr={.sin_family=AF_INET,.sin_addr.s_addr=htonl(INADDR_LOOPBACK),.sin_port=0};
    CHECK(bind(listener,(struct sockaddr *)&addr,sizeof(addr))==0 && listen(listener,CAP*2)==0,"loopback listen");
    socklen_t alen=sizeof(addr);
    CHECK(getsockname(listener,(struct sockaddr *)&addr,&alen)==0,"listen port");
    printf("ISEKAI_HTTP_READY %u\n",(unsigned)ntohs(addr.sin_port)); fflush(stdout);
    int cancelled=0;
#ifdef ISEKAI_TOKIO
    CHECK(isekai_ready_init()==1,"Tokio broker init");
    uint64_t previous[CAP]={0};
#endif
    for(int g=0;g<rounds;g++) {
        for(int i=0;i<width;i++) {
            struct pollfd p={.fd=listener,.events=POLLIN};
            CHECK(poll(&p,1,10000)==1,"accept deadline");
            int fd=accept4(listener,NULL,NULL,SOCK_CLOEXEC);
            CHECK(fd>=0,"accept");
            receive_request(&slots[i],fd);
            begin(i,!reuse||g==0,root_cache,root_heap);
        }
        CHECK(!tensekai_tsrm_probe_create(0)&&!tensekai_tsrm_probe_select(CAP),"slot guard");
        /* Native guard semantics: nested block in slot 0 must survive
         * switching to root and a live sibling, but never affect them.
         * No PHP executes under the deliberately blocked guard. */
        CHECK(!zend_fiber_switch_blocked(),"root initially unblocked");
        select_slot(0);
        CHECK(!zend_fiber_switch_blocked(),"slot initially unblocked");
        zend_fiber_switch_block();
        zend_fiber_switch_block();
        select_slot(-1);
        CHECK(!zend_fiber_switch_blocked(),"blocked slot does not block root");
        if(width>1) {
            select_slot(1);
            CHECK(!zend_fiber_switch_blocked(),"blocked slot does not block sibling");
            select_slot(-1);
        }
        select_slot(0);
        CHECK(zend_fiber_switch_blocked(),"slot retains guard");
        zend_fiber_switch_unblock();
        CHECK(zend_fiber_switch_blocked(),"nested guard retained");
        zend_fiber_switch_unblock();
        CHECK(!zend_fiber_switch_blocked(),"balanced guard");
        select_slot(-1);
        struct pollfd ready[CAP];
#ifdef ISEKAI_TOKIO
        uint64_t tickets[CAP]={0},generation=(uint64_t)g*2+2;
        CHECK(isekai_ready_pending()==0,"empty broker before admission");
#endif
        /* All slots suspended before readiness. Vary order across generations. */
        for(int i=0;i<width;i++) {
            int timer=timerfd_create(CLOCK_MONOTONIC,TFD_CLOEXEC|TFD_NONBLOCK);
            CHECK(timer>=0,"timerfd"); slots[i].timer=timer;
            int order=g%2?i:width-1-i;
            struct itimerspec ts={.it_value={0,(long)(order+1)*100000L}};
#ifdef ISEKAI_TOKIO
            /* Cancel an actual pending operation, then reuse the same slot
             * with a new generation. Stale/foreign completions cannot resume it. */
            uint64_t abandoned=isekai_ready_submit((uint32_t)i,generation-1,timer,1000);
            CHECK(abandoned!=0,"submit cancellable watch");
            CHECK(isekai_ready_cancel((uint32_t)((i+1)%CAP),generation-1,abandoned)==0,"foreign cancel rejected");
            CHECK(isekai_ready_cancel((uint32_t)i,generation-1,abandoned)==1,"join cancelled watch");
            CHECK(isekai_ready_cancel((uint32_t)i,generation-1,abandoned)==0,"duplicate cancel rejected");
            CHECK(isekai_ready_submit((uint32_t)i,generation-1,timer,1000)==0,"stale generation rejected");
            /* Cancel fixture requests by actual Tokio deadline, normal
             * requests by readable timerfd. No forced PHP unblock. */
            if(!slots[i].cancel)CHECK(timerfd_settime(timer,0,&ts,NULL)==0,"arm readiness");
            tickets[i]=isekai_ready_submit((uint32_t)i,generation,timer,slots[i].cancel?20:2000);
            CHECK(tickets[i]>previous[i]&&tickets[i]>abandoned,"unique ticket");
            CHECK(isekai_ready_submit((uint32_t)i,generation+1,timer,1000)==0,"duplicate active slot rejected");
            CHECK(isekai_ready_cancel((uint32_t)i,generation-1,abandoned)==0,"stale cancel rejected");
            previous[i]=tickets[i];
#else
            CHECK(timerfd_settime(timer,0,&ts,NULL)==0,"arm readiness");
            ready[i]=(struct pollfd){.fd=timer,.events=POLLIN};
#endif
        }
        int pending=width;
#ifdef ISEKAI_TOKIO
        CHECK(isekai_ready_pending()==width,"bounded pending width");
        while(pending) {
            uint32_t id=0; uint64_t gen=0,ticket=0; int status=-1;
            CHECK(isekai_ready_take(10000,&id,&gen,&ticket,&status)==1,"Tokio completion deadline");
            CHECK(id<(uint32_t)width&&tickets[id]!=0&&gen==generation&&ticket==tickets[id],"completion owner generation ticket");
            CHECK(status==(slots[id].cancel?0:1),"readiness or deadline");
            if(status==1) {
                uint64_t ticks=0;
                CHECK(read(slots[id].timer,&ticks,sizeof(ticks))==sizeof(ticks)&&ticks==1,"consume readiness once");
            }
            tickets[id]=0; --pending;
            cancelled+=slots[id].cancel;
            finish((int)id,!reuse);
            CHECK(tsrm_get_ls_cache()==root_cache&&zend_mm_get_heap()==root_heap,"root restored");
        }
        CHECK(isekai_ready_pending()==0,"drained broker before recycle");
#else
        while(pending) {
            CHECK(poll(ready,(nfds_t)width,10000)>0,"readiness deadline");
            for(int i=0;i<width;i++)if(ready[i].revents) {
                CHECK(ready[i].revents==POLLIN,"readiness event");
                uint64_t ticks=0;
                CHECK(read(ready[i].fd,&ticks,sizeof(ticks))==sizeof(ticks)&&ticks==1,"consume readiness once");
                ready[i].fd=-1; ready[i].revents=0; --pending;
                cancelled+=slots[i].cancel;
                finish(i,!reuse);
                CHECK(tsrm_get_ls_cache()==root_cache&&zend_mm_get_heap()==root_heap,"root restored");
            }
        }
#endif
    }
#ifdef ISEKAI_TOKIO
    CHECK(isekai_ready_shutdown()==1,"Tokio broker shutdown");
    printf("ISEKAI_TOKIO_GATE_OK width=%d rounds=%d mode=%s\n",width,rounds,reuse?"reuse":"fresh");
#endif
    if(reuse)for(int i=0;i<width;i++)CHECK(tensekai_tsrm_probe_destroy(i),"destroy reused slot");
    close(listener);
    php_embed_shutdown();
    printf("ISEKAI_HTTP_GATE_OK width=%d rounds=%d mode=%s completed=%d cancelled=%d\n",width,rounds,reuse?"reuse":"fresh",rounds*width,cancelled);
    return 0;
}

#else
/* Router-only direct FFI path: owned C buffers are copied in/out on one
 * owner thread. No PHP pointer, socket or request lifetime crosses FFI.
 * This trusted fixture API is not a general-purpose production SAPI yet. */
typedef struct {
    int status;
    size_t headers_len,body_len;
    char headers[4096],body[2048];
} router_result;
static void router_check_root(void) {
    CHECK(pthread_equal(owner,pthread_self()),"router owner thread");
    CHECK(tsrm_get_ls_cache()==router_root_cache&&zend_mm_get_heap()==router_root_heap,"router root restored");
    CHECK(!zend_fiber_switch_blocked(),"router root guard");
}
int isekai_router_init(void) {
    owner=pthread_self();
    CHECK(getenv("ISEKAI_HTTP_FIXTURE")!=NULL,"router fixture");
    php_embed_module.php_ini_ignore=1;
    php_embed_module.ub_write=write_body; php_embed_module.flush=flush_body;
    php_embed_module.read_post=read_body; php_embed_module.read_cookies=read_cookies;
    php_embed_module.register_server_variables=server_vars;
    php_embed_module.send_headers=send_headers;
    static char arg0[]="isekai-router";
    static char *argv[]={arg0,NULL};
    CHECK(php_embed_init(1,argv)==SUCCESS,"router embed startup");
    router_root_cache=tsrm_get_ls_cache(); router_root_heap=zend_mm_get_heap();
    CHECK(isekai_ready_init()==1,"router broker init");
    return 1;
}
static void copy_field(char *dst,size_t cap,const char *src) {
    CHECK(src&&strnlen(src,cap)<cap,"router field limit");
    memcpy(dst,src,strlen(src)+1);
}
int isekai_router_admit(uint32_t id,uint64_t generation,int token,int cancel,
                        const char *uri,const char *auth,const char *cookie,
                        const char *body,size_t len,uint64_t delay_ms) {
    router_check_root();
    CHECK(id<CAP&&!router_live[id]&&generation>router_gen[id],"router slot admission");
    CHECK(token>0&&(cancel==0||cancel==1)&&len>0&&len<sizeof(slots[id].body)&&delay_ms>0&&delay_ms<=2000,"router request bounds");
    request *r=&slots[id]; memset(r,0,sizeof(*r));
    r->fd=-1; r->timer=-1; r->token=token; r->cancel=cancel;
    copy_field(r->uri,sizeof(r->uri),uri);
    CHECK(strchr(uri,'?')!=NULL,"router query");
    copy_field(r->query,sizeof(r->query),strchr(uri,'?')+1);
    copy_field(r->auth,sizeof(r->auth),auth);
    copy_field(r->cookie,sizeof(r->cookie),cookie);
    memcpy(r->body,body,len); r->body_len=len;
    begin((int)id,!router_created[id],router_root_cache,router_root_heap);
    router_created[id]=1; router_live[id]=1; router_gen[id]=generation;
    r->timer=timerfd_create(CLOCK_MONOTONIC,TFD_CLOEXEC|TFD_NONBLOCK);
    CHECK(r->timer>=0,"router timer");
    if(!cancel) {
        struct itimerspec ts={.it_value={(time_t)(delay_ms/1000),(long)(delay_ms%1000)*1000000L}};
        CHECK(timerfd_settime(r->timer,0,&ts,NULL)==0,"router readiness timer");
    }
    router_ticket[id]=isekai_ready_submit(id,generation,r->timer,cancel?delay_ms:5000);
    CHECK(router_ticket[id]!=0,"router watch");
    router_check_root();
    return 1;
}
static void router_release(uint32_t id,int abandoned,router_result *out) {
    request *r=&slots[id];
    finish_php((int)id,0,abandoned);
    if(out) {
        out->status=r->status; out->headers_len=r->header_len; out->body_len=r->output_len;
        memcpy(out->headers,r->headers,r->header_len);
        memcpy(out->body,r->output,r->output_len);
    }
    close(r->timer);
    memset(r,0,sizeof(*r));
    router_live[id]=0; router_ticket[id]=0;
    router_check_root();
}
int isekai_router_next(uint64_t wait_ms,uint32_t *id,uint64_t *generation,router_result *out) {
    router_check_root();
    uint64_t ticket=0; int status=-1;
    int rc=isekai_ready_take(wait_ms,id,generation,&ticket,&status);
    if(rc!=1)return rc;
    CHECK(*id<CAP&&router_live[*id]&&router_gen[*id]==*generation&&router_ticket[*id]==ticket,"router completion identity");
    request *r=&slots[*id];
    CHECK(status==(r->cancel?0:1),"router readiness status");
    if(status==1) {
        uint64_t ticks=0;
        CHECK(read(r->timer,&ticks,sizeof(ticks))==sizeof(ticks)&&ticks==1,"router readiness consumed");
    }
    router_release(*id,0,out);
    return 1;
}
int isekai_router_abandon(uint32_t id,uint64_t generation) {
    router_check_root();
    if(id>=CAP||!router_live[id]||router_gen[id]!=generation)return 0;
    CHECK(isekai_ready_cancel(id,generation,router_ticket[id])==1,"router cancel and join");
    router_release(id,1,NULL);
    return 1;
}
int isekai_router_shutdown(void) {
    router_check_root();
    CHECK(isekai_ready_pending()==0,"router broker drained");
    for(int i=0;i<CAP;i++) {
        CHECK(!router_live[i],"router slot drained");
        if(router_created[i])CHECK(tensekai_tsrm_probe_destroy(i),"router destroy slot");
    }
    CHECK(isekai_ready_shutdown()==1,"router broker shutdown");
    php_embed_shutdown();
    return 1;
}
#endif
