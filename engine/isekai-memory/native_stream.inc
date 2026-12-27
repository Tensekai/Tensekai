/* Per-declared-route streaming, separate from buffered SAPI and native sessions.
 * Rust accepts a bounded chunk or reports backpressure. C alone suspends
 * the current verified Fiber; never hold a Rust stack or reference over it. */
static bool native_stream_enabled;
static size_t (*native_stream_original_write)(const char *,size_t);
extern int pr_tensei_stream_start(void *ctx,int status,const unsigned char *headers,size_t len);
extern ssize_t pr_tensei_stream_write(void *ctx,const unsigned char *data,size_t len);
extern int pr_tensei_stream_fd(void *ctx);
extern void pr_tensei_stream_end(void *ctx,int success);
static arena *native_stream_world(void){
    if(!native_stream_enabled||!SG(server_context))return NULL;
    for(unsigned i=0;i<PROBE_WORLDS;i++)
        if(SG(server_context)==&worlds[i].marker&&zend_mm_get_heap()==worlds[i].heap)return &worlds[i];
    return NULL;
}
static bool native_stream_send(arena *a,const char *str,size_t length){
    if(!a->stream_active||a->stream_failed)return false;
    while(length){
        size_t count=length>65536?65536:length;
        ssize_t wrote=pr_tensei_stream_write(a->stream_context,(const unsigned char*)str,count);
        if(wrote<0)goto failed;
        if(wrote==0){
            int fd=pr_tensei_stream_fd(a->stream_context);
            if(fd<0||!pr_isekai_wait_active()||pr_isekai_wait_fd(fd,5000,PR_WAIT_READ)!=1)goto failed;
            continue;
        }
        CHECK((size_t)wrote<=count,"stream bounded write");
        str+=wrote;length-=(size_t)wrote;
    }
    return true;
failed:
    a->stream_failed=true;
    return false;
}
static size_t tensei_stream_ub_write(const char *str,size_t length){
    arena *a=native_stream_world();
    if(!a||!a->stream_active)return native_stream_original_write(str,length);
    /* Do not trigger php_handle_aborted_connection/Zend bailout from SAPI:
     * it could skip the original Fiber's restore. Abort the transport,
     * report connection status, and let the execution boundary unwind. */
    if(!native_stream_send(a,str,length))PG(connection_status)=PHP_CONNECTION_ABORTED;
    return length;
}
ZEND_BEGIN_ARG_WITH_RETURN_TYPE_INFO_EX(arginfo_stream_requested,0,0,_IS_BOOL,0)
ZEND_END_ARG_INFO()
ZEND_BEGIN_ARG_WITH_RETURN_TYPE_INFO_EX(arginfo_stream_start,0,2,_IS_BOOL,0)
    ZEND_ARG_TYPE_INFO(0,status,IS_LONG,0)
    ZEND_ARG_TYPE_INFO(0,headers,IS_ARRAY,0)
ZEND_END_ARG_INFO()
ZEND_BEGIN_ARG_WITH_RETURN_TYPE_INFO_EX(arginfo_stream_write,0,1,_IS_BOOL,0)
    ZEND_ARG_TYPE_INFO(0,body,IS_STRING,0)
ZEND_END_ARG_INFO()
ZEND_BEGIN_ARG_WITH_RETURN_TYPE_INFO_EX(arginfo_stream_end,0,1,_IS_BOOL,0)
    ZEND_ARG_TYPE_INFO(0,success,_IS_BOOL,0)
ZEND_END_ARG_INFO()
PHP_FUNCTION(tensekai_snapshot_stream_requested){
    ZEND_PARSE_PARAMETERS_NONE();
    arena *a=native_stream_world();
    RETURN_BOOL(a&&a->logical_active&&a->stream_context);
}
PHP_FUNCTION(tensekai_snapshot_stream_start){
    zend_long status;HashTable *headers;
    ZEND_PARSE_PARAMETERS_START(2,2)
        Z_PARAM_LONG(status)
        Z_PARAM_ARRAY_HT(headers)
    ZEND_PARSE_PARAMETERS_END();
    arena *a=native_stream_world();
    if(!a||!a->logical_active||!a->stream_context||a->stream_started||a->native_session_open||
       !pr_isekai_wait_active()||php_output_get_level()!=0||status<200||status>599)RETURN_FALSE;
    unsigned char packed[65536];size_t n=0;zval *pair;
    ZEND_HASH_FOREACH_VAL(headers,pair){
        if(Z_TYPE_P(pair)!=IS_ARRAY)RETURN_FALSE;
        zval *k=zend_hash_index_find(Z_ARRVAL_P(pair),0),*v=zend_hash_index_find(Z_ARRVAL_P(pair),1);
        if(!k||!v||Z_TYPE_P(k)!=IS_STRING||Z_TYPE_P(v)!=IS_STRING)RETURN_FALSE;
        size_t kl=Z_STRLEN_P(k),vl=Z_STRLEN_P(v);
        if(!kl||kl>65535||vl>65535||4+kl+vl>sizeof(packed)-n)RETURN_FALSE;
        unsigned char *p=packed+n;p[0]=kl>>8;p[1]=kl;p[2]=vl>>8;p[3]=vl;
        memcpy(p+4,Z_STRVAL_P(k),kl);memcpy(p+4+kl,Z_STRVAL_P(v),vl);n+=4+kl+vl;
    }ZEND_HASH_FOREACH_END();
    if(pr_tensei_stream_start(a->stream_context,(int)status,packed,n)!=1)RETURN_FALSE;
    a->stream_started=true;a->stream_active=true;a->stream_failed=false;
    RETURN_TRUE;
}
PHP_FUNCTION(tensekai_snapshot_stream_write){
    zend_string *body;
    ZEND_PARSE_PARAMETERS_START(1,1)Z_PARAM_STR(body)ZEND_PARSE_PARAMETERS_END();
    arena *a=native_stream_world();
    RETURN_BOOL(a&&a->logical_active&&native_stream_send(a,ZSTR_VAL(body),ZSTR_LEN(body)));
}
PHP_FUNCTION(tensekai_snapshot_stream_end){
    bool success;
    ZEND_PARSE_PARAMETERS_START(1,1)Z_PARAM_BOOL(success)ZEND_PARSE_PARAMETERS_END();
    arena *a=native_stream_world();
    if(!a||!a->logical_active||!a->stream_active||!a->stream_started)RETURN_FALSE;
    success=success&&!a->stream_failed;
    pr_tensei_stream_end(a->stream_context,success?1:0);
    a->stream_active=false;
    RETURN_BOOL(success);
}
