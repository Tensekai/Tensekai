/* Native file sessions: independently designed lazy boundary on the
 * checkpoint-derived registered runtime. Ordinary requests never create
 * a native header list or enter a session handler. Classic and stock CLI
 * keep the unmodified session behaviour through weak SDK hooks. */
#include <sys/file.h>
#include <sys/timerfd.h>
#include <sys/stat.h>
#include <limits.h>
#if PHP_VERSION_ID < 80300
#define TENSEKAI_SESSION_USER_OPEN PS(mod_user_names).name.ps_open
#else
#define TENSEKAI_SESSION_USER_OPEN PS(mod_user_names).ps_open
#endif
#if PHP_VERSION_ID < 80500
#define TENSEKAI_SESSION_SAVE_PATH PS(save_path)
#else
#define TENSEKAI_SESSION_SAVE_PATH (PS(save_path)?ZSTR_VAL(PS(save_path)):NULL)
#endif
static char native_session_namespace[65];
static _Thread_local uint64_t native_session_locks,native_session_contended,native_session_lock_waits,native_session_lock_failures;
static bool native_session_files(void){
    return !PS(auto_start)&&PS(mod)&&!strcmp(PS(mod)->s_name,"files")&&
        PS(use_cookies)&&PS(use_only_cookies)&&!PS(use_trans_sid)&&PS(use_strict_mode)&&
        !PS(mod_user_implemented)&&Z_ISUNDEF(TENSEKAI_SESSION_USER_OPEN);
}
static bool native_session_dirty(void){
    return PS(session_status)==php_session_active||PS(id)!=NULL||PS(mod_data)!=NULL||
        !Z_ISUNDEF(PS(http_session_vars))||!Z_ISUNDEF(TENSEKAI_SESSION_USER_OPEN)||
        zend_hash_str_exists(&EG(symbol_table),"_SESSION",sizeof("_SESSION")-1);
}
static arena *native_session_world(void){
    if(!product_snapshot_profile||!SG(server_context))return NULL;
    for(unsigned i=0;i<PROBE_WORLDS;i++)
        if(SG(server_context)==&worlds[i].marker&&zend_mm_get_heap()==worlds[i].heap)return &worlds[i];
    return NULL;
}
/* Create one per-entrypoint store only when the operator has configured a
 * private session base directory. No shared fallback in /tmp. No code,
 * credentials or session identifiers enter the namespace calculation. */
static void tensei_native_session_capture(arena *a){
    CHECK(PS(session_status)!=php_session_active&&PS(id)==NULL&&PS(mod_data)==NULL&&Z_ISUNDEF(PS(http_session_vars))&&Z_ISUNDEF(TENSEKAI_SESSION_USER_OPEN),"neutral bootstrap cannot hold a native session");
    // A framework may deliberately use a private _SESSION variable at
    // bootstrap; that is not the native session API and remains separate.
    if(native_session_dirty())return;
    if(!native_session_files()||!TENSEKAI_SESSION_SAVE_PATH||!TENSEKAI_SESSION_SAVE_PATH[0])return;
    const char *base=TENSEKAI_SESSION_SAVE_PATH;
    if(base[0]!='/'||strchr(base,';'))return;
    char canonical[PATH_MAX],path[PATH_MAX],name[80];
    if(!realpath(base,canonical)||strcmp(base,canonical))return;
    int root=open(canonical,O_RDONLY|O_DIRECTORY|O_NOFOLLOW|O_CLOEXEC);
    if(root<0)return;
    struct stat st;
    bool safe=fstat(root,&st)==0&&S_ISDIR(st.st_mode)&&st.st_uid==geteuid()&&!(st.st_mode&0077);
    if(!safe){close(root);return;}
    int n=snprintf(name,sizeof(name),"tensekai-%s",native_session_namespace);
    if(n<=0||(size_t)n>=sizeof(name)){close(root);return;}
    if(mkdirat(root,name,0700)!=0&&errno!=EEXIST){close(root);return;}
    int dir=openat(root,name,O_RDONLY|O_DIRECTORY|O_NOFOLLOW|O_CLOEXEC);
    if(dir<0){close(root);return;}
    safe=fstat(dir,&st)==0&&S_ISDIR(st.st_mode)&&st.st_uid==geteuid()&&!(st.st_mode&0077);
    close(dir);close(root);
    n=snprintf(path,sizeof(path),"%s/%s",canonical,name);
    if(!safe||n<=0||(size_t)n>=sizeof(path))return;
    zend_string *key=zend_string_init("session.save_path",sizeof("session.save_path")-1,0);
    zend_string *value=zend_string_init(path,(size_t)n,0);
    /* The neutral setup historically marks headers sent. Session INI
     * setters require a clean header state; restore it before sealing. */
    bool sent=SG(headers_sent);SG(headers_sent)=0;
    zend_result result=zend_alter_ini_entry(key,value,ZEND_INI_USER,ZEND_INI_STAGE_RUNTIME);
    SG(headers_sent)=sent;
    zend_string_release(value);zend_string_release(key);
    a->native_session_ready=result==SUCCESS&&PS(save_path)&&!strcmp(TENSEKAI_SESSION_SAVE_PATH,path);
}
int pr_tensei_session_mutation_blocked(void){
    arena *a=native_session_world();
    return a&&a->logical_active;
}
int pr_tensei_session_enter(zval *options){
    arena *a=native_session_world();
    if(!a)return 0; /* ordinary stock SAPI or owner root */
    if(!a->logical_active||a->stream_started||!a->native_session_ready||!native_session_files()||
       !pr_isekai_wait_active()||a->native_session_done)return -1;
    if(options){
        zend_string *key;zval *val;
        ZEND_HASH_FOREACH_STR_KEY_VAL(Z_ARRVAL_P(options),key,val){
            if(!key||!zend_string_equals_literal(key,"read_and_close")||
               (Z_TYPE_P(val)!=IS_TRUE&&Z_TYPE_P(val)!=IS_FALSE&&Z_TYPE_P(val)!=IS_LONG))return -1;
        }ZEND_HASH_FOREACH_END();
    }
    if(a->native_session_open)return 1;
    if(!SG(request_info).no_headers||!SG(headers_sent)||tensekai_header_callback_pending()||native_session_dirty())return -1;
    a->native_session_neutral_headers=SG(sapi_headers);
    SG(sapi_headers)=(sapi_headers_struct){0};
    zend_llist_init(&SG(sapi_headers).headers,sizeof(sapi_header_struct),(llist_dtor_func_t)sapi_free_header,0);
    SG(sapi_headers).http_response_code=200;
    SG(sapi_headers).send_default_content_type=0;
    SG(request_info).no_headers=0;SG(headers_sent)=0;
    a->native_session_open=true;
    return 1;
}
/* File locks must never block an owner with a suspended sibling. Use
 * kernel nonblocking flock and the verified cancellable Reactor wait on
 * a one-shot timer only on contention. No additional thread or process. */
int pr_tensei_session_lock(int fd){
    arena *a=native_session_world();
    if(!a)return 0;
    if(!a->logical_active||!a->native_session_open||!pr_isekai_wait_active()){errno=ECANCELED;return -1;}
    ++native_session_locks;
    uint64_t deadline=ns()+5000000000ull;
    int timer=-1,result=-1;unsigned delay=1;
    for(;;){
        if(a->native_session_cancelled||pr_isekai_direct_cancelled()){errno=ECANCELED;break;}
        if(flock(fd,LOCK_EX|LOCK_NB)==0){result=1;break;}
        if(errno==EINTR)continue;
        if(errno!=EWOULDBLOCK&&errno!=EAGAIN)break;
        if(ns()>=deadline){errno=ETIMEDOUT;break;}
        if(timer<0){
            ++native_session_contended;
            timer=timerfd_create(CLOCK_MONOTONIC,TFD_CLOEXEC|TFD_NONBLOCK);
            if(timer<0)break;
        }
        struct itimerspec it={0};it.it_value.tv_nsec=(long)delay*1000000;
        if(timerfd_settime(timer,0,&it,NULL))break;
        ++native_session_lock_waits;
        if(pr_isekai_wait_fd(timer,1000,PR_WAIT_READ)!=1){errno=ECANCELED;break;}
        uint64_t expirations;if(read(timer,&expirations,sizeof(expirations))!=sizeof(expirations))break;
        if(delay<8)delay*=2;
    }
    int saved=errno;if(timer>=0)close(timer);errno=saved;
    if(result!=1)++native_session_lock_failures;
    return result;
}
static void tensei_native_session_finalize(arena *a){
    if(!a->native_session_open)return;
    CHECK(!a->native_session_done&&native_session_files()&&!EG(exception),"session finalization boundary");
    if(PS(session_status)==php_session_active){
        bool write=!a->native_session_cancelled&&!pr_isekai_direct_cancelled();
        CHECK(php_session_flush(write)==SUCCESS&&!EG(exception),"session save or cancel");
    }
    CHECK(session_module_entry.request_shutdown_func(MODULE_PERSISTENT,session_module_entry.module_number)==SUCCESS&&!EG(exception),"session module cleanup");
    zend_hash_str_del(&EG(symbol_table),"_SESSION",sizeof("_SESSION")-1);
    zval *sid=zend_get_constant_str("SID",sizeof("SID")-1);
    if(sid){zval_ptr_dtor(sid);ZVAL_EMPTY_STRING(sid);}
    CHECK(!native_session_dirty(),"native session must not survive request");
    a->native_session_done=true;
}
static void native_session_append(http_reply *out,const char *key,size_t kl,const char *val,size_t vl){
    CHECK(kl&&kl<=65535&&vl<=65535&&out->header_len<=out->header_cap&&
          kl+vl+4<=out->header_cap-out->header_len&&!memchr(val,'\r',vl)&&!memchr(val,'\n',vl),"native session header bounds");
    unsigned char *p=out->headers+out->header_len;
    p[0]=kl>>8;p[1]=kl;p[2]=vl>>8;p[3]=vl;
    memcpy(p+4,key,kl);memcpy(p+4+kl,val,vl);out->header_len+=4+kl+vl;
}
static void native_session_drop_cache_control(http_reply *out){
    size_t read_at=0,write_at=0;
    while(read_at<out->header_len){
        CHECK(out->header_len-read_at>=4,"session header format");
        const unsigned char *p=out->headers+read_at;
        size_t k=(size_t)p[0]*256+p[1],v=(size_t)p[2]*256+p[3],len=4+k+v;
        CHECK(len<=out->header_len-read_at,"session header format length");
        if(k!=13||strncasecmp((const char*)p+4,"cache-control",13)){
            memmove(out->headers+write_at,p,len);write_at+=len;
        }
        read_at+=len;
    }
    out->header_len=write_at;
}
/* Native cookies must accompany the framework result. A stateful native
 * session response must not be stored by shared caches. Arbitrary native
 * SAPI header semantics are a separate feature, not silently approximated. */
static void tensei_native_session_response(arena *a,http_reply *out,bool publish){
    if(!a->native_session_open)return;
    CHECK(a->native_session_done&&!native_session_dirty()&&!tensekai_header_callback_pending(),"native session finalized before publishing");
    if(publish){
        native_session_drop_cache_control(out);
        native_session_append(out,"cache-control",13,"private, no-store",17);
        zend_llist_position pos;sapi_header_struct *header;
        for(header=zend_llist_get_first_ex(&SG(sapi_headers).headers,&pos);header;header=zend_llist_get_next_ex(&SG(sapi_headers).headers,&pos)){
            const char *colon=memchr(header->header,':',header->header_len);
            CHECK(colon,"native session header separator");size_t kl=(size_t)(colon-header->header);
            const char *val=colon+1,*end=header->header+header->header_len;
            while(val<end&&(*val==' '||*val=='\t'))++val;
            if(kl==13&&!strncasecmp(header->header,"cache-control",13))continue;
            CHECK((kl==10&&!strncasecmp(header->header,"set-cookie",10))||
                  (kl==7&&!strncasecmp(header->header,"expires",7))||
                  (kl==6&&!strncasecmp(header->header,"pragma",6)),"unsupported native session header");
            native_session_append(out,header->header,kl,val,(size_t)(end-val));
        }
    }
    zend_llist_destroy(&SG(sapi_headers).headers);
    if(SG(sapi_headers).mimetype)efree(SG(sapi_headers).mimetype);
    if(SG(sapi_headers).http_status_line)efree(SG(sapi_headers).http_status_line);
    SG(sapi_headers)=a->native_session_neutral_headers;
    SG(headers_sent)=1;SG(request_info).no_headers=1;
    a->native_session_open=false;a->native_session_done=false;a->native_session_cancelled=false;
}
