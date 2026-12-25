/* Native files sessions and shutdown callbacks belong to the selected Zend
 * world. Copy the neutral shutdown template per request; release the copy
 * before restoring the sealed image. No user callback is run at seal time. */
#include "Zend/zend_smart_str.h"
#include <sys/file.h>
#include <sys/timerfd.h>

static bool snapshot_session_dirty(void){
    return PS(session_status)==php_session_active||PS(id)!=NULL||PS(mod_data)!=NULL||
        !Z_ISUNDEF(PS(http_session_vars))||!Z_ISUNDEF(PS(mod_user_names).ps_open)||
        zend_hash_str_exists(&EG(symbol_table),"_SESSION",sizeof("_SESSION")-1);
}
static bool snapshot_session_files(void){
    return !PS(auto_start)&&PS(mod)&&!strcmp(PS(mod)->s_name,"files")&&
        !PS(use_trans_sid)&&PS(use_only_cookies)&&!PS(mod_user_implemented)&&Z_ISUNDEF(PS(mod_user_names).ps_open);
}
static void snapshot_lifecycle_capture(arena *a){
    CHECK(snapshot_session_files()&&!snapshot_session_dirty()&&Z_ISUNDEF(SG(callback_func)),"neutral files session and header callback");
    zend_ini_entry *entry;
    ZEND_HASH_MAP_FOREACH_PTR(EG(ini_directives),entry){
        if(ZSTR_LEN(entry->name)<8||memcmp(ZSTR_VAL(entry->name),"session.",8))continue;
        size_t n=a->session_ini_count++;
        CHECK(n<sizeof(a->session_ini)/sizeof(a->session_ini[0]),"session INI capture bounds");
        a->session_ini[n].entry=entry;
        a->session_ini[n].value=entry->value?zend_string_copy(entry->value):NULL;
    }ZEND_HASH_FOREACH_END();
}
static bool snapshot_clone_shutdown(HashTable *baseline){
    BG(user_shutdown_function_names)=NULL;
    if(!baseline)return true;
    zend_string *key;php_shutdown_function_entry *source;
    ZEND_HASH_FOREACH_STR_KEY_PTR(baseline,key,source){
        php_shutdown_function_entry copy=*source;
        zend_fcc_addref(&copy.fci_cache);
        copy.params=copy.param_count?safe_emalloc(copy.param_count,sizeof(zval),0):NULL;
        for(uint32_t i=0;i<copy.param_count;i++)ZVAL_COPY(&copy.params[i],&source->params[i]);
        bool ok=key?register_user_shutdown_function(ZSTR_VAL(key),ZSTR_LEN(key),&copy):append_user_shutdown_function(&copy);
        if(!ok){
            zend_fcc_dtor(&copy.fci_cache);
            for(uint32_t i=0;i<copy.param_count;i++)zval_ptr_dtor(&copy.params[i]);
            if(copy.params)efree(copy.params);
            return false;
        }
    }ZEND_HASH_FOREACH_END();
    return !EG(exception);
}
static int snapshot_shutdown_entry(zval *value){
    php_shutdown_function_entry *entry=Z_PTR_P(value);
    zend_call_known_fcc(&entry->fci_cache,NULL,entry->param_count,entry->params,NULL);
    return EG(exception)?ZEND_HASH_APPLY_STOP:ZEND_HASH_APPLY_KEEP;
}
static bool snapshot_session_finish(snapshot_stream *s,bool write){
    bool ok=snapshot_session_files();
    if(snapshot_session_dirty()){
        if(PS(session_status)==php_session_active&&php_session_flush(ok&&write)!=SUCCESS)ok=false;
        if(session_module_entry.request_shutdown_func(MODULE_PERSISTENT,session_module_entry.module_number)!=SUCCESS)ok=false;
        zend_hash_str_del(&EG(symbol_table),"_SESSION",sizeof("_SESSION")-1);
        zval *sid=zend_get_constant_str("SID",sizeof("SID")-1);
        if(sid){zval_ptr_dtor(sid);ZVAL_EMPTY_STRING(sid);}
    }
    // Restore native INI entries using PHP's setters after header publication.
    // The neutral world retains the exact startup strings until destruction.
    SG(headers_sent)=0;
    for(size_t i=0;i<s->world->session_ini_count;i++){
        zend_ini_entry *entry=s->world->session_ini[i].entry;
        zend_string *value=s->world->session_ini[i].value,*current=entry->value;
        if(value==current||(value&&current&&zend_string_equals(value,current)))continue;
        if(!value||zend_alter_ini_entry(entry->name,value,ZEND_INI_USER,ZEND_INI_STAGE_DEACTIVATE)!=SUCCESS)ok=false;
    }
    return ok&&!EG(exception)&&!snapshot_session_dirty()&&snapshot_session_files();
}
static void snapshot_lifecycle_begin(snapshot_stream *s){
    CHECK(snapshot_session_files()&&!snapshot_session_dirty()&&Z_ISUNDEF(SG(callback_func)),"snapshot session admission");
    s->world=&worlds[*(int *)SG(server_context)];
    s->shutdown_table=BG(user_shutdown_function_names);
    CHECK(snapshot_clone_shutdown(s->shutdown_table),"clone snapshot shutdown callbacks");
    s->neutral_headers=SG(sapi_headers);
    s->neutral_headers_sent=SG(headers_sent);
    SG(sapi_headers)=(sapi_headers_struct){0};
    zend_llist_init(&SG(sapi_headers).headers,sizeof(sapi_header_struct),(llist_dtor_func_t)sapi_free_header,0);
    SG(sapi_headers).http_response_code=200;
    SG(headers_sent)=0;
    SG(request_info).no_headers=0;
}
static void snapshot_lifecycle_end(snapshot_stream *s){
    CHECK(s->finished&&Z_ISUNDEF(s->cleanup)&&!snapshot_session_dirty()&&BG(user_shutdown_function_names)==s->shutdown_table,
          "snapshot native lifecycle completed");
    zend_llist_destroy(&SG(sapi_headers).headers);
    if(SG(sapi_headers).mimetype)efree(SG(sapi_headers).mimetype);
    if(SG(sapi_headers).http_status_line)efree(SG(sapi_headers).http_status_line);
    if(!Z_ISUNDEF(SG(callback_func))){zval_ptr_dtor(&SG(callback_func));ZVAL_UNDEF(&SG(callback_func));}
    SG(sapi_headers)=s->neutral_headers;
    SG(headers_sent)=s->neutral_headers_sent;
    smart_str_free(&s->shutdown_output);
}
static bool snapshot_framework_has(zval *headers,const char *name,size_t len){
    zval *pair;
    ZEND_HASH_FOREACH_VAL(Z_ARRVAL_P(headers),pair){
        if(Z_TYPE_P(pair)!=IS_ARRAY)continue;
        zval *k=zend_hash_index_find(Z_ARRVAL_P(pair),0);
        if(k&&Z_TYPE_P(k)==IS_STRING&&Z_STRLEN_P(k)==len&&!strncasecmp(Z_STRVAL_P(k),name,len))return true;
    }ZEND_HASH_FOREACH_END();
    return false;
}
static void snapshot_merge_headers(zval *headers,zval *out){
    array_init_size(out,zend_hash_num_elements(Z_ARRVAL_P(headers))+SG(sapi_headers).headers.count);
    zend_llist_position pos;
    sapi_header_struct *header;
    for(header=zend_llist_get_first_ex(&SG(sapi_headers).headers,&pos);header;header=zend_llist_get_next_ex(&SG(sapi_headers).headers,&pos)){
        char *colon=memchr(header->header,':',header->header_len);
        if(!colon)continue;
        size_t len=(size_t)(colon-header->header);
        if(!len)continue;
        bool cookie=len==sizeof("Set-Cookie")-1&&!strncasecmp(header->header,"Set-Cookie",len);
        if(!cookie&&snapshot_framework_has(headers,header->header,len))continue;
        const char *value=colon+1,*end=header->header+header->header_len;
        while(value<end&&(*value==' '||*value=='\t'))value++;
        zval pair;array_init_size(&pair,2);
        add_next_index_stringl(&pair,header->header,len);
        add_next_index_stringl(&pair,value,(size_t)(end-value));
        add_next_index_zval(out,&pair);
    }
    zval *pair;
    ZEND_HASH_FOREACH_VAL(Z_ARRVAL_P(headers),pair){
        zval copy;ZVAL_COPY(&copy,pair);add_next_index_zval(out,&copy);
    }ZEND_HASH_FOREACH_END();
}
/* A files-session flock can otherwise deadlock the owner while a sibling
 * Fiber holds the same lock. Stock PHP and Classic keep their existing call. */
int pr_snapshot_session_flock(int fd){
    snapshot_stream *s=selected_stream;
    if(!s||!s->input_open)return 0;
    uint64_t start=ns();
    for(;;){
        if(s->cancelled||s->failed||!pr_isekai_wait_active()){errno=ECANCELED;return -1;}
        if(flock(fd,LOCK_EX|LOCK_NB)==0)return 1;
        if(errno==EINTR)continue;
        if(errno!=EWOULDBLOCK&&errno!=EAGAIN)return -1;
        if(ns()-start>=5000000000ull){errno=ETIMEDOUT;return -1;}
        int timer=timerfd_create(CLOCK_MONOTONIC,TFD_CLOEXEC|TFD_NONBLOCK);
        if(timer<0)return -1;
        struct itimerspec interval={0};interval.it_value.tv_nsec=2000000;
        int result=timerfd_settime(timer,0,&interval,NULL)==0?pr_isekai_wait_fd(timer,1000,PR_WAIT_READ):-1;
        close(timer);
        if(result!=1){errno=ECANCELED;return -1;}
    }
}
