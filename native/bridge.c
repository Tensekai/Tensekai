#include "bridge.h"
#include <php.h>
#include <SAPI.h>
#include <php_main.h>
#include <php_variables.h>
#include <php_output.h>
#include <php_streams.h>
#include <main/php_network.h>
#include <ext/standard/basic_functions.h>
#include <ext/standard/php_filestat.h>
#include <ext/session/php_session.h>
#include <ext/date/php_date.h>
#include <ext/json/php_json.h>
#include <ext/pcre/php_pcre.h>
#include <ext/standard/file.h>
#include <Zend/zend_objects_API.h>
#include <Zend/zend_lazy_objects.h>
#include <Zend/zend_gc.h>
#include <Zend/zend_closures.h>
#include <Zend/zend_fibers.h>
#include <Zend/zend_enum.h>
#ifdef SAKER_FIXED32
#include <Zend/zend_interfaces.h>
#endif
#include <strings.h>
#include <sapi/embed/php_embed.h>
#include <Zend/zend_signal.h>
#include <Zend/zend_exceptions.h>
#include <Zend/zend_execute.h>
#include <Zend/zend_ini.h>
#include <TSRM/TSRM.h>
#include <stdlib.h>
#include <stdio.h>
#include <string.h>
#include <signal.h>
#include <time.h>
#include <dlfcn.h>
#include <link.h>

#ifndef ZTS
#error PHrunner requires PHP ZTS
#endif

#define MAX_BODY (16u * 1024u * 1024u)
#define MAX_HEADERS (64u * 1024u)
typedef struct {
    const pr_request *request;
    pr_response *response;
    size_t offset;
    int allow_stream, streaming;
    int classic, compact_output;
} pr_context;
extern int pr_stream_start(void *, int, const uint8_t *, size_t);
extern int pr_stream_write(void *, const uint8_t *, size_t);

static pr_context *ctx(void) { return (pr_context *) SG(server_context); }
static int append_sized(uint8_t **data, size_t *len, size_t *cap, const void *src, size_t n, size_t limit,size_t initial) {
    if (n > limit - *len) return 0;
    if (*len + n > *cap) {
        size_t next = *cap ? *cap : initial;
        while (next < *len+n) next *= 2;
        uint8_t *p = realloc(*data, next);
        if (!p) return 0;
        *data=p; *cap=next;
    }
    if (n) memcpy(*data+*len, src, n);
    *len += n;
    return 1;
}
static int append(uint8_t **data,size_t *len,size_t *cap,const void *src,size_t n,size_t limit){
    return append_sized(data,len,cap,src,n,limit,4096);
}
static size_t pr_write(const char *buf, size_t len) {
    pr_context *c=ctx();
    if (!c) return len;
    pr_response *r=c->response;
    if (r->failed) return len;
    if (c->streaming) {
        if (!pr_stream_write(c->request->stream,(const uint8_t *)buf,len)) r->failed=1;
    } else if (!append_sized(&r->body,&r->body_len,&r->body_cap,buf,len,MAX_BODY,c->classic||c->compact_output?256:4096)) r->failed=1;
    return len;
}
static void pr_flush(void *unused) {
    (void)unused;
    pr_context *c=ctx();
    if (!c || !c->allow_stream || c->streaming || c->response->failed || !c->request->stream) return;
    int status=SG(sapi_headers).http_response_code;
    if (!strcmp(c->request->method,"HEAD") || status<200 || status==204 || status==205 || status==304) return;
    /* PHP's normal output buffering is still authoritative; only bytes
       already delivered to ub_write are available here. */
    if (sapi_send_headers()==FAILURE || c->response->failed) {c->response->failed=1;return;}
    pr_response *r=c->response;
    if (!pr_stream_start(c->request->stream,r->status,r->headers,r->headers_len)) {r->failed=1;return;}
    c->streaming=1;
    if (r->body_len && !pr_stream_write(c->request->stream,r->body,r->body_len)) r->failed=1;
    free(r->body);r->body=NULL;r->body_len=0;r->body_cap=0;
}
static size_t pr_read_post(char *buf, size_t max) {
    pr_context *c=ctx();
    if (!c) return 0;
    size_t remain=c->request->body_len-c->offset;
    if (max>remain) max=remain;
    if (max) memcpy(buf,c->request->body+c->offset,max);
    c->offset+=max;
    return max;
}
static char *pr_cookies(void) {
    pr_context *c=ctx();
    return c ? (char *)c->request->cookie : NULL;
}
static void pr_variables(zval *arr) {
    pr_context *c=ctx();
    php_import_environment_variables(arr);
    /* Never inherit HTTP authentication from process environment. */
    zend_hash_str_del(Z_ARRVAL_P(arr),"HTTP_AUTHORIZATION",sizeof("HTTP_AUTHORIZATION")-1);
    zend_hash_str_del(Z_ARRVAL_P(arr),"PHP_AUTH_USER",sizeof("PHP_AUTH_USER")-1);
    zend_hash_str_del(Z_ARRVAL_P(arr),"PHP_AUTH_PW",sizeof("PHP_AUTH_PW")-1);
    zend_hash_str_del(Z_ARRVAL_P(arr),"PHP_AUTH_DIGEST",sizeof("PHP_AUTH_DIGEST")-1);
    if (!c) return;
    /* Classic owns a fresh request-local Zend array. Reserve a bounded
     * number of buckets before inserting CGI variables, rather than growing
     * ZendMM allocations repeatedly. Keep PHP's normal variable importer,
     * input validation, filtering and overwrite semantics. */
    if (c->classic) {
        HashTable *ht=Z_ARRVAL_P(arr);
        size_t count=c->request->vars_len;
        if (count<=256 && HT_IS_INITIALIZED(ht) && !HT_IS_PACKED(ht) &&
            ht->nNumUsed<=256 && ht->nNumUsed+count>ht->nTableSize) {
            zend_hash_extend(ht,(uint32_t)(ht->nNumUsed+count),0);
        }
    }
    for (size_t i=0; i<c->request->vars_len; i++) {
        const pr_var *v=&c->request->vars[i];
        php_register_variable_safe(v->name,v->value,strlen(v->value),arr);
    }
    /* Authentication is parsed by PHP, not by the Rust HTTP layer. */
    if (SG(request_info).auth_user) php_register_variable_safe("PHP_AUTH_USER",SG(request_info).auth_user,strlen(SG(request_info).auth_user),arr);
    if (SG(request_info).auth_password) php_register_variable_safe("PHP_AUTH_PW",SG(request_info).auth_password,strlen(SG(request_info).auth_password),arr);
    if (SG(request_info).auth_digest) php_register_variable_safe("PHP_AUTH_DIGEST",SG(request_info).auth_digest,strlen(SG(request_info).auth_digest),arr);
}
static int pr_headers(sapi_headers_struct *headers) {
    pr_context *c=ctx();
    if (!c) return SAPI_HEADER_SENT_SUCCESSFULLY;
    pr_response *r=c->response;
    r->status=headers->http_response_code;
    zend_llist_position pos;
    sapi_header_struct *h;
    if (c->classic || c->compact_output) {
        size_t total=0;
        for (h=zend_llist_get_first_ex(&headers->headers,&pos); h; h=zend_llist_get_next_ex(&headers->headers,&pos)) {
            if (h->header_len>=MAX_HEADERS-total) {r->failed=1;return SAPI_HEADER_SENT_SUCCESSFULLY;}
            total+=h->header_len+1;
        }
        if (total>MAX_HEADERS-r->headers_len) {r->failed=1;return SAPI_HEADER_SENT_SUCCESSFULLY;}
        size_t end=r->headers_len+total;
        if (end>r->headers_cap) {
            uint8_t *p=realloc(r->headers,end);
            if (!p) {r->failed=1;return SAPI_HEADER_SENT_SUCCESSFULLY;}
            r->headers=p;r->headers_cap=end;
        }
        for (h=zend_llist_get_first_ex(&headers->headers,&pos); h; h=zend_llist_get_next_ex(&headers->headers,&pos)) {
            if(h->header_len)memcpy(r->headers+r->headers_len,h->header,h->header_len);
            r->headers_len+=h->header_len;
            r->headers[r->headers_len++]='\n';
        }
        return SAPI_HEADER_SENT_SUCCESSFULLY;
    }
    for (h=zend_llist_get_first_ex(&headers->headers,&pos); h; h=zend_llist_get_next_ex(&headers->headers,&pos)) {
        if (!append(&r->headers,&r->headers_len,&r->headers_cap,h->header,h->header_len,MAX_HEADERS) ||
            !append(&r->headers,&r->headers_len,&r->headers_cap,"\n",1,MAX_HEADERS)) r->failed=1;
    }
    return SAPI_HEADER_SENT_SUCCESSFULLY;
}
static __thread pr_response *pr_diagnostic_response;
static __thread int pr_diagnostic_mode;
static void pr_log(const char *message, int type) {
    (void)type;
    if (pr_diagnostic_response) {
        if (pr_diagnostic_response->diagnostic_count != UINT64_MAX) ++pr_diagnostic_response->diagnostic_count;
        if (pr_diagnostic_mode==2) return;
    }
    fprintf(stderr,"PHP: %s\n",message);
}
/* Mode 0: classic/legacy, 1: explicit resident bootstrap,
 * 2: experimental real-request registration (no retention yet). */
static int pr_inline_mode;
static __thread int pr_registration_open;
static __thread int pr_auto_registered;
static __thread unsigned pr_auto_once_completed;
static __thread int pr_auto_dispatched;
static __thread int pr_auto_candidate,pr_auto_bootstrap,pr_auto_bootstrap_rejected;
static __thread char *pr_auto_path;
static __thread uint64_t pr_auto_generation,pr_auto_eligible_generation,pr_auto_seen_generation;
static int pr_invalidate_cached_code(void);
/* Only a declaration-only main op_array can use the initial automatic
 * resident path. No guessing from file text, route, framework, or headers.
 * Top-level branches, includes, captures, assignments and calls other
 * than the single registration are deliberately not admitted. */
static int pr_auto_shape(const zend_op_array *a,const char *path) {
    if(!a||a->type!=ZEND_USER_FUNCTION||a->function_name||a->scope||
       !a->filename||strcmp(ZSTR_VAL(a->filename),path)||a->last_var||
       a->num_dynamic_func_defs!=1||a->last>16||
       (PG(auto_prepend_file)&&*PG(auto_prepend_file))||
       (PG(auto_append_file)&&*PG(auto_append_file)))return 0;
    const zend_op *ops[6];unsigned n=0;
    for(uint32_t i=0;i<a->last;i++){
        const zend_op *op=&a->opcodes[i];
        if(op->opcode==ZEND_NOP||op->opcode==ZEND_EXT_STMT)continue;
        if(n==6)return 0;
        ops[n++]=op;
    }
    if(n!=6)return 0;
    const zend_op *init=ops[0],*decl=ops[1],*send=ops[2],*flag=ops[3],*call=ops[4],*ret=ops[5];
    if((init->opcode!=ZEND_INIT_FCALL&&init->opcode!=ZEND_INIT_FCALL_BY_NAME)||
       init->op2_type!=IS_CONST||init->extended_value!=2)return 0;
    zval *name=RT_CONSTANT(init,init->op2);
    if(Z_TYPE_P(name)!=IS_STRING||
       (!zend_string_equals_literal_ci(Z_STR_P(name),"saker_on_request")&&
        !zend_string_equals_literal_ci(Z_STR_P(name),"phrunner_on_request")))return 0;
    if(decl->opcode!=ZEND_DECLARE_LAMBDA_FUNCTION||decl->op2.num!=0||
       (decl->result_type!=IS_TMP_VAR&&decl->result_type!=IS_VAR))return 0;
    const zend_op_array *fn=a->dynamic_func_defs[0];
    if(!fn||!(fn->fn_flags&ZEND_ACC_STATIC)||!(fn->fn_flags&ZEND_ACC_CLOSURE)||
       fn->scope||fn->num_args||fn->static_variables||
       !fn->filename||strcmp(ZSTR_VAL(fn->filename),path))return 0;
    if((send->opcode!=ZEND_SEND_VAL&&send->opcode!=ZEND_SEND_VAL_EX&&
        send->opcode!=ZEND_SEND_VAR&&send->opcode!=ZEND_SEND_VAR_EX)||
       send->op1_type!=decl->result_type||send->op1.var!=decl->result.var||
       send->op2_type==IS_CONST||send->op2.num!=1)return 0;
    if((flag->opcode!=ZEND_SEND_VAL&&flag->opcode!=ZEND_SEND_VAL_EX)||
       flag->op1_type!=IS_CONST||flag->op2_type==IS_CONST||flag->op2.num!=2||
       Z_TYPE_P(RT_CONSTANT(flag,flag->op1))!=IS_TRUE)return 0;
    if(call->opcode!=ZEND_DO_ICALL&&call->opcode!=ZEND_DO_FCALL&&
       call->opcode!=ZEND_DO_FCALL_BY_NAME)return 0;
    return ret->opcode==ZEND_RETURN&&ret->op1_type==IS_CONST&&
        Z_TYPE_P(RT_CONSTANT(ret,ret->op1))==IS_LONG&&Z_LVAL_P(RT_CONSTANT(ret,ret->op1))==1;
}
static void pr_auto_forget(void){
    free(pr_auto_path);pr_auto_path=NULL;pr_auto_eligible_generation=0;
}
#ifdef SAKER_FIXED32
/* Slot zero is the ordinary per-thread Warm path. Slots 1..32 are the
 * independently allocated TSRM worlds. Only the owner thread selects this
 * index, together with TSRM; no resident zval is ever copied between slots. */
static __thread unsigned pr_warm_owner;
#define PR_WARM_WORLD_COUNT 33
#endif
#ifdef SAKER_FIXED32
static __thread struct { zval persistent_handler; } pr_warm_storage_0[PR_WARM_WORLD_COUNT];
#define persistent_handler (pr_warm_storage_0[pr_warm_owner].persistent_handler)
#else
static __thread zval persistent_handler;
#endif
#ifdef SAKER_FIXED32
static __thread struct { int persistent_native_http; } pr_warm_storage_1[PR_WARM_WORLD_COUNT];
#define persistent_native_http (pr_warm_storage_1[pr_warm_owner].persistent_native_http)
#else
static __thread int persistent_native_http;
#endif

ZEND_BEGIN_ARG_INFO_EX(arginfo_phrunner_callback, 0, 0, 1)
    ZEND_ARG_CALLABLE_INFO(0, callback, 0)
ZEND_END_ARG_INFO()

ZEND_BEGIN_ARG_INFO_EX(arginfo_phrunner_on_request, 0, 0, 1)
    ZEND_ARG_CALLABLE_INFO(0, callback, 0)
    ZEND_ARG_TYPE_INFO_WITH_DEFAULT_VALUE(0, native_http, _IS_BOOL, 0, "false")
ZEND_END_ARG_INFO()

/* Available only during the real Classic discovery request. This is
 * not a neutral bootstrap, snapshot proof, or eligibility to use ISEKAI. */
ZEND_BEGIN_ARG_WITH_RETURN_TYPE_INFO_EX(arginfo_tensekai_classic_discovery,0,0,_IS_BOOL,0)
ZEND_END_ARG_INFO()
PHP_FUNCTION(tensekai_classic_discovery) {
    ZEND_PARSE_PARAMETERS_NONE();
    RETURN_BOOL(pr_inline_mode==2&&pr_registration_open&&!pr_auto_bootstrap&&ctx());
}
/* Only the already admitted inline bootstrap may register a native adapter.
 * It is not an admission decision and is false during handler execution. */
PHP_FUNCTION(tensekai_native_registration) {
    ZEND_PARSE_PARAMETERS_NONE();
    RETURN_BOOL(pr_inline_mode==1&&pr_registration_open&&!ctx());
}

PHP_FUNCTION(phrunner_run_once) {
    zval *callback;
    ZEND_PARSE_PARAMETERS_START(1,1)
        Z_PARAM_ZVAL(callback)
    ZEND_PARSE_PARAMETERS_END();
    if (!pr_registration_open) {
        zend_throw_error(NULL,"phrunner_run_once is only valid during index.php bootstrap");
        RETURN_THROWS();
    }
    if (!zend_is_callable(callback,0,NULL)) {
        zend_argument_type_error(1,"must be a valid callable");
        RETURN_THROWS();
    }
    if (call_user_function(EG(function_table),NULL,callback,return_value,0,NULL)!=SUCCESS) {
        if (!EG(exception)) zend_throw_error(NULL,"PHrunner bootstrap callback failed");
        RETURN_THROWS();
    }
    if (EG(exception)) RETURN_THROWS();
    if(pr_inline_mode==2&&!pr_auto_bootstrap&&pr_registration_open&&pr_auto_once_completed<2)
        ++pr_auto_once_completed;
}

/* First-real-request compatibility boundary. Execute once under the
 * current full SAPI request, not a synthetic bootstrap. */
static int pr_auto_dispatch(zval *callback,bool native_http) {
    pr_context *context=ctx();
    if(!context||pr_auto_registered)return 0;
    pr_auto_registered=1;
    pr_registration_open=0;
    zval result,input;ZVAL_UNDEF(&result);ZVAL_UNDEF(&input);
    if(!native_http){
        const pr_request *req=context->request;
        zval server;
        array_init_size(&input,6);
        add_assoc_string(&input,"method",(char *)req->method);
        add_assoc_string(&input,"uri",(char *)req->uri);
        add_assoc_string(&input,"query",(char *)req->query);
        add_assoc_string(&input,"cookie",(char *)req->cookie);
        add_assoc_stringl(&input,"body",req->body_len?(char *)req->body:"",req->body_len);
        array_init_size(&server,req->vars_len);
        for(size_t i=0;i<req->vars_len;i++)
            add_assoc_string(&server,req->vars[i].name,(char *)req->vars[i].value);
        add_assoc_zval(&input,"server",&server);
    }
    int ok=call_user_function(EG(function_table),NULL,callback,&result,native_http?0:1,native_http?NULL:&input)==SUCCESS&&!EG(exception);
    if(!Z_ISUNDEF(input))zval_ptr_dtor(&input);
    if(ok&&!native_http){
        zval *status=NULL,*headers=NULL,*body=NULL;
        if(Z_TYPE(result)==IS_ARRAY){
            status=zend_hash_str_find(Z_ARRVAL(result),"status",6);
            headers=zend_hash_str_find(Z_ARRVAL(result),"headers",7);
            body=zend_hash_str_find(Z_ARRVAL(result),"body",4);
        }
        ok=status&&Z_TYPE_P(status)==IS_LONG&&Z_LVAL_P(status)>=200&&Z_LVAL_P(status)<=599&&
           headers&&Z_TYPE_P(headers)==IS_ARRAY&&body&&Z_TYPE_P(body)==IS_STRING&&
           Z_STRLEN_P(body)<=MAX_BODY&&!SG(headers_sent);
        size_t total=0;
        if(ok){
            zval *line;
            ZEND_HASH_FOREACH_VAL(Z_ARRVAL_P(headers),line){
                if(Z_TYPE_P(line)!=IS_STRING||!Z_STRLEN_P(line)||Z_STRLEN_P(line)>=MAX_HEADERS-total||
                   memchr(Z_STRVAL_P(line),'\r',Z_STRLEN_P(line))||memchr(Z_STRVAL_P(line),'\n',Z_STRLEN_P(line))||
                   memchr(Z_STRVAL_P(line),'\0',Z_STRLEN_P(line))||!memchr(Z_STRVAL_P(line),':',Z_STRLEN_P(line))){
                    ok=0;break;
                }
                total+=Z_STRLEN_P(line)+1;
            }ZEND_HASH_FOREACH_END();
        }
        if(ok){
            zval *line;
            ZEND_HASH_FOREACH_VAL(Z_ARRVAL_P(headers),line){
                sapi_header_line h={.line=Z_STRVAL_P(line),.line_len=Z_STRLEN_P(line),.response_code=0};
                if(sapi_header_op(SAPI_HEADER_ADD,&h)==FAILURE){ok=0;break;}
            }ZEND_HASH_FOREACH_END();
            if(ok){
                SG(sapi_headers).http_response_code=(int)Z_LVAL_P(status);
                if(Z_STRLEN_P(body))PHPWRITE(Z_STRVAL_P(body),Z_STRLEN_P(body));
            }
        }
    }
    if(!Z_ISUNDEF(result))zval_ptr_dtor(&result);
    return ok&&!EG(exception);
}
PHP_FUNCTION(phrunner_on_request) {
    zval *callback;
    bool native_http=false;
    ZEND_PARSE_PARAMETERS_START(1,2)
        Z_PARAM_ZVAL(callback)
        Z_PARAM_OPTIONAL
        Z_PARAM_BOOL(native_http)
    ZEND_PARSE_PARAMETERS_END();
    if (!pr_registration_open || (pr_inline_mode==2&&!pr_auto_bootstrap ? pr_auto_registered : !Z_ISUNDEF(persistent_handler))) {
        zend_throw_error(NULL,"phrunner_on_request requires exactly one registration during index.php bootstrap");
        RETURN_THROWS();
    }
    if (!zend_is_callable(callback,0,NULL)) {
        zend_argument_type_error(1,"must be a valid callable");
        RETURN_THROWS();
    }
    if(pr_inline_mode==2&&!pr_auto_bootstrap){
        const zend_execute_data *parent=execute_data->prev_execute_data;
        int eligible=native_http&&ctx()&&parent&&!parent->prev_execute_data&&
            parent->func&&parent->func->type==ZEND_USER_FUNCTION&&
            pr_auto_shape(&parent->func->op_array,ctx()->request->script);
        if(!pr_auto_dispatch(callback,native_http)){
            if(!EG(exception))zend_throw_error(NULL,"Invalid automatic callback response");
            RETURN_THROWS();
        }
        pr_auto_dispatched=1;
        pr_auto_candidate=eligible;
        RETURN_NULL();
    }
    ZVAL_COPY(&persistent_handler,callback);
    persistent_native_http=native_http;
    RETURN_NULL();
}

extern int pr_cache_clear(void);
extern int pr_cache_purge(const uint8_t *,size_t);
ZEND_BEGIN_ARG_WITH_RETURN_TYPE_INFO_EX(arginfo_saker_cache_clear,0,0,_IS_BOOL,0)
ZEND_END_ARG_INFO()
ZEND_BEGIN_ARG_WITH_RETURN_TYPE_INFO_EX(arginfo_saker_cache_purge,0,1,_IS_BOOL,0)
    ZEND_ARG_TYPE_INFO(0,path,IS_STRING,0)
ZEND_END_ARG_INFO()
PHP_FUNCTION(saker_cache_clear) {
    ZEND_PARSE_PARAMETERS_NONE();
    RETURN_BOOL(ctx() && pr_cache_clear());
}
PHP_FUNCTION(saker_cache_purge) {
    char *path;size_t len;
    ZEND_PARSE_PARAMETERS_START(1,1)
        Z_PARAM_STRING(path,len)
    ZEND_PARSE_PARAMETERS_END();
    RETURN_BOOL(ctx() && pr_cache_purge((const uint8_t *)path,len));
}
extern int pr_download_issue(const uint8_t *,size_t,uint32_t,uint32_t,int,int,const uint8_t *,size_t,uint8_t *);
extern int pr_download_issue_data(const uint8_t *,size_t,const uint8_t *,size_t,uint32_t,uint32_t,int,int,const uint8_t *,size_t,uint8_t *);
extern int pr_download_revoke(const uint8_t *,size_t);
#define DOWNLOAD_PREFIX "/_server/download/"
static const char *pr_request_var(pr_context *c,const char *name) {
    if (!c || !c->request) return NULL;
    for (size_t i=0;i<c->request->vars_len;i++)
        if (!strcmp(c->request->vars[i].name,name)) return c->request->vars[i].value;
    return NULL;
}
ZEND_BEGIN_ARG_WITH_RETURN_TYPE_MASK_EX(arginfo_server_create_download,0,1,MAY_BE_STRING|MAY_BE_FALSE)
    ZEND_ARG_TYPE_INFO(0,path,IS_STRING,0)
    ZEND_ARG_TYPE_INFO(0,options,IS_ARRAY,0)
ZEND_END_ARG_INFO()
ZEND_BEGIN_ARG_WITH_RETURN_TYPE_MASK_EX(arginfo_server_create_download_from_data,0,2,MAY_BE_STRING|MAY_BE_FALSE)
    ZEND_ARG_TYPE_INFO(0,data,IS_STRING,0)
    ZEND_ARG_TYPE_INFO(0,filename,IS_STRING,0)
    ZEND_ARG_TYPE_INFO(0,options,IS_ARRAY,0)
ZEND_END_ARG_INFO()
ZEND_BEGIN_ARG_WITH_RETURN_TYPE_INFO_EX(arginfo_server_revoke_download,0,1,_IS_BOOL,0)
    ZEND_ARG_TYPE_INFO(0,url,IS_STRING,0)
ZEND_END_ARG_INFO()
static void pr_create_download_impl(INTERNAL_FUNCTION_PARAMETERS,char *path,size_t len,char *filename,size_t name_len,HashTable *options) {
    pr_context *c=ctx();
    const char *enabled=pr_request_var(c,"SERVER_GHOST_DOWNLOADS");
    if (!enabled || strcmp(enabled,"1") || SG(headers_sent)) RETURN_FALSE;
    zend_long ttl=300,count=1;
    int resume=1,bind=1,bind_ip=0;
    if (options) {
        zend_string *key; zval *value;
        ZEND_HASH_FOREACH_STR_KEY_VAL(options,key,value) {
            if (!key) RETURN_FALSE;
            if (zend_string_equals_literal(key,"ttl") || zend_string_equals_literal(key,"max_downloads")) {
                if (Z_TYPE_P(value)!=IS_LONG) RETURN_FALSE;
                if (zend_string_equals_literal(key,"ttl")) ttl=Z_LVAL_P(value);else count=Z_LVAL_P(value);
            } else {
                if (Z_TYPE_P(value)!=IS_TRUE && Z_TYPE_P(value)!=IS_FALSE) RETURN_FALSE;
                int b=Z_TYPE_P(value)==IS_TRUE;
                if (zend_string_equals_literal(key,"resume")) resume=b;
                else if (zend_string_equals_literal(key,"bind_session")) bind=b;
                else if (zend_string_equals_literal(key,"bind_ip")) bind_ip=b;
                else RETURN_FALSE;
            }
        } ZEND_HASH_FOREACH_END();
    }
    if (ttl<1 || ttl>86400 || count<1 || count>100 || (resume && count!=1)) RETURN_FALSE;
    const char *ip=bind_ip ? pr_request_var(c,"REMOTE_ADDR") : NULL;
    if (bind_ip && !ip) RETURN_FALSE;
    uint8_t out[86];
    int ok=filename ? pr_download_issue_data((const uint8_t *)path,len,(const uint8_t *)filename,name_len,(uint32_t)ttl,(uint32_t)count,resume,bind,(const uint8_t *)ip,ip?strlen(ip):0,out)
        : pr_download_issue((const uint8_t *)path,len,(uint32_t)ttl,(uint32_t)count,resume,bind,(const uint8_t *)ip,ip?strlen(ip):0,out);
    if (!ok) RETURN_FALSE;
    char url[sizeof(DOWNLOAD_PREFIX)+43];
    int n=snprintf(url,sizeof(url),DOWNLOAD_PREFIX "%.43s",(char *)out);
    if (n<0 || (size_t)n>=sizeof(url)) {pr_download_revoke(out,43);RETURN_FALSE;}
    if (bind) {
        char cookie[512];
        int m=snprintf(cookie,sizeof(cookie),"Set-Cookie: __Secure-server-download=%.43s; Path=%s; Max-Age=%ld; Secure; HttpOnly; SameSite=Lax",
            (char *)out+43,url,(long)ttl);
        if (m<0 || (size_t)m>=sizeof(cookie) || sapi_add_header_ex(cookie,(size_t)m,1,0)==FAILURE) {
            pr_download_revoke(out,43);RETURN_FALSE;
        }
    }
    const char cache[]="Cache-Control: private, no-store";
    if (sapi_add_header_ex((char *)cache,sizeof(cache)-1,1,1)==FAILURE) {pr_download_revoke(out,43);RETURN_FALSE;}
    RETURN_STRINGL(url,(size_t)n);
}
PHP_FUNCTION(server_create_download) {
    char *path;size_t len;HashTable *options=NULL;
    ZEND_PARSE_PARAMETERS_START(1,2)
        Z_PARAM_STRING(path,len)
        Z_PARAM_OPTIONAL
        Z_PARAM_ARRAY_HT(options)
    ZEND_PARSE_PARAMETERS_END();
    pr_create_download_impl(INTERNAL_FUNCTION_PARAM_PASSTHRU,path,len,NULL,0,options);
}
PHP_FUNCTION(server_create_download_from_data) {
    char *data,*filename;size_t len,name_len;HashTable *options=NULL;
    ZEND_PARSE_PARAMETERS_START(2,3)
        Z_PARAM_STRING(data,len)
        Z_PARAM_STRING(filename,name_len)
        Z_PARAM_OPTIONAL
        Z_PARAM_ARRAY_HT(options)
    ZEND_PARSE_PARAMETERS_END();
    pr_create_download_impl(INTERNAL_FUNCTION_PARAM_PASSTHRU,data,len,filename,name_len,options);
}
PHP_FUNCTION(server_revoke_download) {
    char *url;size_t len;
    ZEND_PARSE_PARAMETERS_START(1,1)
        Z_PARAM_STRING(url,len)
    ZEND_PARSE_PARAMETERS_END();
    const char *enabled=pr_request_var(ctx(),"SERVER_GHOST_DOWNLOADS");
    size_t prefix=sizeof(DOWNLOAD_PREFIX)-1;
    if (!enabled || strcmp(enabled,"1") || len!=prefix+43 || memcmp(url,DOWNLOAD_PREFIX,prefix)) RETURN_FALSE;
    RETURN_BOOL(pr_download_revoke((const uint8_t *)url+prefix,43));
}

/* Experimental native readiness only. All Zend and stream I/O remains on
 * the PHP owner thread. Rust sees an owned duplicate fd, IDs and timeout. */
extern int64_t pr_isekai_io_watch(int fd,uint64_t ms);
extern int64_t pr_isekai_io_next(uint64_t ms,int *status,int *has_value,int64_t *value);
extern int pr_isekai_scope_active(void);
extern uint64_t pr_isekai_scope_id(void);
extern void pr_isekai_scope_seal(void);
static int pr_isekai_enabled;
extern int64_t pr_isekai_db_submit(int engine,int64_t key,int count,int canary);
extern int pr_isekai_io_cancel(uint64_t id);
static void pr_isekai_note_readiness(uint64_t ticket,int status);
ZEND_BEGIN_ARG_INFO_EX(arginfo_isekai_watch,0,0,2)
    ZEND_ARG_INFO(0,stream)
    ZEND_ARG_TYPE_INFO(0,timeout_ms,IS_LONG,0)
ZEND_END_ARG_INFO()
ZEND_BEGIN_ARG_INFO_EX(arginfo_isekai_next,0,0,1)
    ZEND_ARG_TYPE_INFO(0,timeout_ms,IS_LONG,0)
ZEND_END_ARG_INFO()
ZEND_BEGIN_ARG_INFO_EX(arginfo_isekai_cancel,0,0,1)
    ZEND_ARG_TYPE_INFO(0,ticket,IS_LONG,0)
ZEND_END_ARG_INFO()
PHP_FUNCTION(saker_experimental_io_watch){
    zval *zstream;zend_long ms;
    ZEND_PARSE_PARAMETERS_START(2,2)
        Z_PARAM_RESOURCE(zstream)
        Z_PARAM_LONG(ms)
    ZEND_PARSE_PARAMETERS_END();
    if(!ctx()||EG(active_fiber)||!pr_isekai_scope_active()||ms<1||ms>10000)RETURN_FALSE;
    php_stream *stream=NULL;php_socket_t fd=-1;
    php_stream_from_zval_no_verify(stream,zstream);
    if(!stream||php_stream_cast(stream,PHP_STREAM_AS_FD_FOR_SELECT|PHP_STREAM_CAST_INTERNAL,(void **)&fd,0)!=SUCCESS||fd<0)RETURN_FALSE;
    int64_t id=pr_isekai_io_watch(fd,(uint64_t)ms);
    if(id<1)RETURN_FALSE;
    RETURN_LONG((zend_long)id);
}
PHP_FUNCTION(saker_experimental_io_next){
    zend_long ms;
    ZEND_PARSE_PARAMETERS_START(1,1)
        Z_PARAM_LONG(ms)
    ZEND_PARSE_PARAMETERS_END();
    if(!ctx()||EG(active_fiber)||ms<1||ms>10000)RETURN_FALSE;
    int status=-1,has_value=0;int64_t value=0,id=pr_isekai_io_next((uint64_t)ms,&status,&has_value,&value);
    if(id<1)RETURN_FALSE;
    pr_isekai_note_readiness((uint64_t)id,status);
    array_init(return_value);add_next_index_long(return_value,(zend_long)id);add_next_index_long(return_value,status);
    if(has_value)add_next_index_long(return_value,(zend_long)value);
}
PHP_FUNCTION(saker_experimental_io_cancel){
    zend_long id;
    ZEND_PARSE_PARAMETERS_START(1,1)
        Z_PARAM_LONG(id)
    ZEND_PARSE_PARAMETERS_END();
    if(!ctx()||EG(active_fiber)||id<1)RETURN_FALSE;
    int cancelled=pr_isekai_io_cancel((uint64_t)id);
    if(cancelled)pr_isekai_note_readiness((uint64_t)id,-2);
    RETURN_BOOL(cancelled);
}

/* Value-only native context, selected by actual Zend Fiber identity.
 * The frame is on the Fiber's own C stack. No zval is sent to Rust.
 * All ordinary PHP globals/objects/SAPI are still shared in this request. */
enum {PR_ISEKAI_FIXED_CAPACITY=32};
typedef struct {zend_fiber *owner;pr_context *request;zval state;uint64_t generation,pending_db,pending_io;int io_ready,io_status;zval io_stream;} pr_isekai_value_frame;
static _Thread_local pr_isekai_value_frame *pr_isekai_frames[PR_ISEKAI_FIXED_CAPACITY];
static int pr_isekai_value_ok(zval *v,unsigned depth,size_t *budget){
    if(depth>24||!*budget)return 0;
    --*budget;
    switch(Z_TYPE_P(v)){
        case IS_NULL:case IS_FALSE:case IS_TRUE:case IS_LONG:case IS_DOUBLE:case IS_STRING:return 1;
        case IS_ARRAY:{
            zval *child;
            ZEND_HASH_FOREACH_VAL(Z_ARRVAL_P(v),child){
                if(!pr_isekai_value_ok(child,depth+1,budget))return 0;
            }ZEND_HASH_FOREACH_END();
            return 1;
        }
        default:return 0; /* references, objects, resources, indirects */
    }
}
static pr_isekai_value_frame *pr_isekai_current(void){
    zend_fiber *owner=EG(active_fiber);
    uint64_t generation=pr_isekai_scope_id();
    if(!owner||!ctx()||!generation)return NULL;
    for(size_t i=0;i<PR_ISEKAI_FIXED_CAPACITY;i++){
        pr_isekai_value_frame *f=pr_isekai_frames[i];
        if(f&&f->owner==owner&&f->request==ctx()&&f->generation==generation)return f;
    }
    return NULL;
}
/* The root scheduler may record only a real broker completion. The owner
 * Fiber must collect the status itself, not trust resume() arguments. */
static void pr_isekai_note_readiness(uint64_t ticket,int status){
    uint64_t generation=pr_isekai_scope_id();
    if(!generation||EG(active_fiber))return;
    for(size_t i=0;i<PR_ISEKAI_FIXED_CAPACITY;i++){
        pr_isekai_value_frame *f=pr_isekai_frames[i];
        if(f&&f->request==ctx()&&f->generation==generation&&f->pending_io==ticket&&!f->io_ready){
            f->io_status=status;f->io_ready=1;return;
        }
    }
}
static int pr_isekai_frames_live(void){
    for(size_t i=0;i<PR_ISEKAI_FIXED_CAPACITY;i++)if(pr_isekai_frames[i])return 1;
    return 0;
}
/* Only the owner root may seal. Native work must finish before Zend
 * destroys its request state; never recycle a suspended native frame. */
static void pr_isekai_before_teardown(void){
    if(!pr_isekai_enabled)return;
    if(pr_isekai_frames_live()||EG(active_fiber)){
        fprintf(stderr,"SAKER_ISEKAI_UNDRAINED_FRAME\n");fflush(stderr);_Exit(70);
    }
    pr_isekai_scope_seal();
}
ZEND_BEGIN_ARG_INFO_EX(arginfo_isekai_context_run,0,0,2)
    ZEND_ARG_TYPE_INFO(0,base,IS_ARRAY,0)
    ZEND_ARG_CALLABLE_INFO(0,callback,0)
ZEND_END_ARG_INFO()
ZEND_BEGIN_ARG_INFO_EX(arginfo_isekai_context_read,0,0,0)
ZEND_END_ARG_INFO()
ZEND_BEGIN_ARG_INFO_EX(arginfo_isekai_context_write,0,0,1)
    ZEND_ARG_TYPE_INFO(0,state,IS_ARRAY,0)
ZEND_END_ARG_INFO()
ZEND_BEGIN_ARG_INFO_EX(arginfo_isekai_db_submit,0,0,2)
    ZEND_ARG_TYPE_INFO(0,engine,IS_LONG,0)
    ZEND_ARG_TYPE_INFO(0,key,IS_LONG,0)
    ZEND_ARG_TYPE_INFO_WITH_DEFAULT_VALUE(0,count,IS_LONG,0,"1")
    ZEND_ARG_TYPE_INFO_WITH_DEFAULT_VALUE(0,canary,_IS_BOOL,0,"false")
ZEND_END_ARG_INFO()
PHP_FUNCTION(saker_experimental_context_run){
    zval *base,*callback;
    ZEND_PARSE_PARAMETERS_START(2,2)
        Z_PARAM_ARRAY(base)
        Z_PARAM_ZVAL(callback)
    ZEND_PARSE_PARAMETERS_END();
    size_t budget=65536,slot=PR_ISEKAI_FIXED_CAPACITY;
    if(!ctx()||!pr_isekai_scope_active()||!EG(active_fiber)||pr_isekai_current()||!pr_isekai_value_ok(base,0,&budget)||!zend_is_callable(callback,0,NULL)){
        zend_throw_error(NULL,"invalid Isekai value context");RETURN_THROWS();
    }
    for(size_t i=0;i<PR_ISEKAI_FIXED_CAPACITY;i++)if(!pr_isekai_frames[i]){slot=i;break;}
    if(slot==PR_ISEKAI_FIXED_CAPACITY){zend_throw_error(NULL,"Isekai context capacity");RETURN_THROWS();}
    pr_isekai_value_frame frame={.owner=EG(active_fiber),.request=ctx(),.generation=pr_isekai_scope_id()};
    ZVAL_COPY(&frame.state,base);
    ZVAL_UNDEF(&frame.io_stream);
    pr_isekai_frames[slot]=&frame;
    int rc=FAILURE;
    zend_try {
        rc=call_user_function(EG(function_table),NULL,callback,return_value,0,NULL);
    } zend_catch {
        /* A bailout could abandon a native Fiber frame; never reuse it. */
        fprintf(stderr,"SAKER_ISEKAI_CONTEXT_BAILOUT\n");fflush(stderr);_Exit(70);
    } zend_end_try();
    /* If the Fiber exits before the root consumes its completion, drain
     * the submitted database operation before recycling its native state.
     * A consumed ticket is no longer pending and cancel returns false. */
    if(frame.pending_db)pr_isekai_io_cancel(frame.pending_db);
    if(frame.pending_io)pr_isekai_io_cancel(frame.pending_io);
    pr_isekai_frames[slot]=NULL;
    if(!Z_ISUNDEF(frame.io_stream))zval_ptr_dtor(&frame.io_stream);
    zval_ptr_dtor(&frame.state);
    if(EG(exception))RETURN_THROWS();
    if(rc!=SUCCESS){zend_throw_error(NULL,"Isekai callback failed");RETURN_THROWS();}
}
PHP_FUNCTION(saker_experimental_context_read){
    ZEND_PARSE_PARAMETERS_NONE();
    pr_isekai_value_frame *f=pr_isekai_current();
    if(!f){zend_throw_error(NULL,"no owning Isekai context");RETURN_THROWS();}
    RETURN_COPY(&f->state);
}
PHP_FUNCTION(saker_experimental_context_write){
    zval *state;
    ZEND_PARSE_PARAMETERS_START(1,1)
        Z_PARAM_ARRAY(state)
    ZEND_PARSE_PARAMETERS_END();
    size_t budget=65536;pr_isekai_value_frame *f=pr_isekai_current();
    if(!f||!pr_isekai_value_ok(state,0,&budget)){zend_throw_error(NULL,"invalid Isekai value state");RETURN_THROWS();}
    zval next;ZVAL_COPY(&next,state);zval_ptr_dtor(&f->state);ZVAL_COPY_VALUE(&f->state,&next);
    RETURN_TRUE;
}
/* Bounded explicit readiness for a native value scope. No PHP stream
 * access from Rust. Keep the resource alive until collect or frame exit.
 * Only raw, nonblocking stream readiness is supported, not TLS/application
 * messages or transparent blocking PHP calls. */
PHP_FUNCTION(saker_experimental_context_watch){
    zval *zstream;zend_long ms;
    ZEND_PARSE_PARAMETERS_START(2,2)
        Z_PARAM_RESOURCE(zstream)
        Z_PARAM_LONG(ms)
    ZEND_PARSE_PARAMETERS_END();
    pr_isekai_value_frame *f=pr_isekai_current();
    if(!f||f->pending_io||f->pending_db||ms<1||ms>10000)RETURN_FALSE;
    php_stream *stream=NULL;php_socket_t fd=-1;
    php_stream_from_zval_no_verify(stream,zstream);
    if(!stream||php_stream_cast(stream,PHP_STREAM_AS_FD_FOR_SELECT|PHP_STREAM_CAST_INTERNAL,(void **)&fd,0)!=SUCCESS||fd<0)RETURN_FALSE;
    int64_t ticket=pr_isekai_io_watch(fd,(uint64_t)ms);
    if(ticket<1)RETURN_FALSE;
    f->pending_io=(uint64_t)ticket;f->io_ready=0;f->io_status=0;
    ZVAL_COPY(&f->io_stream,zstream);
    RETURN_LONG((zend_long)ticket);
}
PHP_FUNCTION(saker_experimental_context_take){
    zend_long ticket;
    ZEND_PARSE_PARAMETERS_START(1,1)
        Z_PARAM_LONG(ticket)
    ZEND_PARSE_PARAMETERS_END();
    pr_isekai_value_frame *f=pr_isekai_current();
    if(!f||ticket<1||f->pending_io!=(uint64_t)ticket||!f->io_ready)RETURN_FALSE;
    int status=f->io_status;
    f->pending_io=0;f->io_ready=0;f->io_status=0;
    zval stream;ZVAL_COPY_VALUE(&stream,&f->io_stream);ZVAL_UNDEF(&f->io_stream);
    zval_ptr_dtor(&stream);
    RETURN_LONG(status);
}
PHP_FUNCTION(saker_experimental_db_submit){
    zend_long engine,key,count=1;bool canary=false;
    ZEND_PARSE_PARAMETERS_START(2,4)
        Z_PARAM_LONG(engine)
        Z_PARAM_LONG(key)
        Z_PARAM_OPTIONAL
        Z_PARAM_LONG(count)
        Z_PARAM_BOOL(canary)
    ZEND_PARSE_PARAMETERS_END();
    pr_isekai_value_frame *f=pr_isekai_current();
    if(!f||f->pending_db||f->pending_io||engine<1||engine>2||key<1||key>8||count<1||count>8||key+count>9)RETURN_FALSE;
    int64_t id=pr_isekai_db_submit((int)engine,(int64_t)key,(int)count,canary);
    if(id<1)RETURN_FALSE;
    f->pending_db=(uint64_t)id;
    RETURN_LONG((zend_long)id);
}

static const zend_function_entry pr_classic_functions[] = {
    PHP_FE(saker_experimental_context_run,arginfo_isekai_context_run)
    PHP_FE(saker_experimental_context_read,arginfo_isekai_context_read)
    PHP_FE(saker_experimental_context_write,arginfo_isekai_context_write)
    PHP_FE(saker_experimental_context_watch,arginfo_isekai_watch)
    PHP_FE(saker_experimental_context_take,arginfo_isekai_cancel)
    PHP_FE(saker_experimental_db_submit,arginfo_isekai_db_submit)
    PHP_FE(saker_experimental_io_watch,arginfo_isekai_watch)
    PHP_FE(saker_experimental_io_next,arginfo_isekai_next)
    PHP_FE(saker_experimental_io_cancel,arginfo_isekai_cancel)
    PHP_FE(saker_cache_clear,arginfo_saker_cache_clear)
    PHP_FE(saker_cache_purge,arginfo_saker_cache_purge)
    PHP_FE(server_create_download,arginfo_server_create_download)
    PHP_FE(server_create_download_from_data,arginfo_server_create_download_from_data)
    PHP_FE(server_revoke_download,arginfo_server_revoke_download)
    PHP_FE_END
};
/* Historical probe's four-argument buffered callback, hosted inside the
 * real SAPI/Fiber request. The normal server still owns admission, body
 * parsing, shutdown callbacks, session/DB/resource cleanup, K128 restore
 * and response publication. Only marshal/dispatch moves into the native
 * path, and no request is replayed. */
PHP_FUNCTION(tensekai_buffered_dispatch){
    zval *handler;
    ZEND_PARSE_PARAMETERS_START(1,1)
        Z_PARAM_ZVAL(handler)
    ZEND_PARSE_PARAMETERS_END();
    pr_context *context=ctx();
    if(!context||!context->request||!context->response){
        zend_throw_error(NULL,"Buffered dispatch requires an active HTTP request");
        RETURN_THROWS();
    }
    zend_is_auto_global_str("_SERVER",sizeof("_SERVER")-1);
    zval *server=zend_hash_str_find(&EG(symbol_table),"_SERVER",sizeof("_SERVER")-1);
    if(server)ZVAL_DEREF(server);
    if(!server||Z_TYPE_P(server)!=IS_ARRAY){
        zend_throw_error(NULL,"Missing request server variables");
        RETURN_THROWS();
    }
    /* Keep PHP's normal php://input semantics, including multipart and
     * request size handling. Never expose an alternate raw-body path. */
    php_stream *stream=php_stream_open_wrapper("php://input","rb",0,NULL);
    if(!stream){zend_throw_error(NULL,"Cannot open request input");RETURN_THROWS();}
    zend_string *body=php_stream_copy_to_mem(stream,PHP_STREAM_COPY_ALL,0);
    php_stream_close(stream);
    zval args[4];
    ZVAL_STRING(&args[0],context->request->method);
    ZVAL_STRING(&args[1],context->request->uri);
    if(body)ZVAL_STR(&args[2],body);else ZVAL_EMPTY_STRING(&args[2]);
    array_init(&args[3]);
    zend_string *key;zval *value;
    ZEND_HASH_FOREACH_STR_KEY_VAL(Z_ARRVAL_P(server),key,value){
        if(!key||Z_TYPE_P(value)!=IS_STRING)continue;
        const char *name=ZSTR_VAL(key);size_t n=ZSTR_LEN(key);
        if(n>=5&&!memcmp(name,"HTTP_",5)){name+=5;n-=5;}
        else if(!zend_string_equals_literal(key,"CONTENT_TYPE")&&
                !zend_string_equals_literal(key,"CONTENT_LENGTH"))continue;
        zend_string *header=zend_string_alloc(n,0);
        for(size_t i=0;i<n;i++)ZSTR_VAL(header)[i]=name[i]=='_'?'-':name[i];
        ZSTR_VAL(header)[n]=0;
        zval pair,k,v;
        array_init_size(&pair,2);
        ZVAL_STR(&k,header);ZVAL_COPY(&v,value);
        add_next_index_zval(&pair,&k);add_next_index_zval(&pair,&v);
        add_next_index_zval(&args[3],&pair);
    }ZEND_HASH_FOREACH_END();
    /* A real dispatch can suspend on a native FD within its existing Fiber.
     * The reply remains a PHP value until the adapter validates and emits it. */
    zend_result ok=call_user_function(EG(function_table),NULL,handler,return_value,4,args);
    for(unsigned i=0;i<4;i++)zval_ptr_dtor(&args[i]);
    if(ok!=SUCCESS&&!EG(exception))zend_throw_error(NULL,"Buffered callback failed");
    if(EG(exception))RETURN_THROWS();
}

static const zend_function_entry pr_inline_functions[] = {
    PHP_FE(saker_experimental_context_run,arginfo_isekai_context_run)
    PHP_FE(saker_experimental_context_read,arginfo_isekai_context_read)
    PHP_FE(saker_experimental_context_write,arginfo_isekai_context_write)
    PHP_FE(saker_experimental_context_watch,arginfo_isekai_watch)
    PHP_FE(saker_experimental_context_take,arginfo_isekai_cancel)
    PHP_FE(saker_experimental_db_submit,arginfo_isekai_db_submit)
    PHP_FE(saker_experimental_io_watch,arginfo_isekai_watch)
    PHP_FE(saker_experimental_io_next,arginfo_isekai_next)
    PHP_FE(saker_experimental_io_cancel,arginfo_isekai_cancel)
    PHP_FE(saker_cache_clear,arginfo_saker_cache_clear)
    PHP_FE(saker_cache_purge,arginfo_saker_cache_purge)
    PHP_FE(server_create_download,arginfo_server_create_download)
    PHP_FE(server_create_download_from_data,arginfo_server_create_download_from_data)
    PHP_FE(server_revoke_download,arginfo_server_revoke_download)
    PHP_FE(tensekai_classic_discovery,arginfo_tensekai_classic_discovery)
    PHP_FE(tensekai_buffered_dispatch,arginfo_phrunner_callback)
    PHP_FE(tensekai_native_registration,arginfo_tensekai_classic_discovery)
    PHP_FE(phrunner_run_once,arginfo_phrunner_callback)
    PHP_FE(phrunner_on_request,arginfo_phrunner_on_request)
    PHP_FALIAS(saker_run_once,phrunner_run_once,arginfo_phrunner_callback)
    PHP_FALIAS(saker_on_request,phrunner_on_request,arginfo_phrunner_on_request)
    PHP_FE_END
};

extern void pr_mysqlnd_install(void);
extern void pr_mysqlnd_uninstall(void);
extern int pr_mysql_native_mysqli_scoped(void);
extern unsigned pr_mysqlnd_active_leases(void);
static int pr_scoped_mysqli_pool;
extern int pr_mysql_handle_init(void);
extern void pr_mysql_handle_thread_shutdown(void);
extern void pr_mysql_handle_summary(void);
const char *pr_php_version(void) { return PHP_VERSION; }
int pr_init(const char *ini, const char *binary, int inline_persistent, const char *extra_ini) {
    pr_inline_mode=inline_persistent;
    const char *isekai=getenv("SAKER_EXPERIMENTAL_ISEKAI_IO");
    pr_isekai_enabled=isekai&&!strcmp(isekai,"1");
    signal(SIGPIPE,SIG_IGN);
    php_tsrm_startup();
    zend_signal_startup();
    php_embed_module.name="phrunner";
    php_embed_module.pretty_name="PHrunner embedded PHP";
    php_embed_module.ub_write=pr_write;
    php_embed_module.flush=pr_flush;
    php_embed_module.read_post=pr_read_post;
    php_embed_module.read_cookies=pr_cookies;
    php_embed_module.register_server_variables=pr_variables;
    php_embed_module.send_headers=pr_headers;
    php_embed_module.log_message=pr_log;
    php_embed_module.php_ini_path_override=(char *)ini;
    php_embed_module.executable_location=(char *)binary;
    php_embed_module.php_ini_ignore_cwd=1;
    php_embed_module.additional_functions=pr_inline_mode?pr_inline_functions:pr_classic_functions;
    sapi_startup(&php_embed_module);
    /* sapi_startup resets ini_entries; populate it after SAPI initialization,
     * as upstream php_embed_init does. Rust owns the buffer through shutdown. */
    if (extra_ini) php_embed_module.ini_entries=(char *)extra_ini;
    if (php_embed_module.startup(&php_embed_module)!=SUCCESS) return -1;
    pr_scoped_mysqli_pool=pr_mysql_native_mysqli_scoped();
    if(pr_scoped_mysqli_pool && (inline_persistent || zend_ini_long("mysqli.allow_persistent",sizeof("mysqli.allow_persistent")-1,0)!=0)){
        fprintf(stderr,"Tensekai: scoped mysqli pool requires Classic and mysqli.allow_persistent=0\n");return -1;
    }
    pr_mysqlnd_install();
    if(pr_mysql_handle_init()!=0)return -1;
    return 0;
}
/* Management-only inventory, after module startup and before request workers.
 * No app/config/environment values: caller forces an empty INI and scan dir.
 * Only known portable scalar defaults are exported; all names are discoverable.
 */
int pr_ini_inventory(int defaults) {
    static const char *portable[]={"memory_limit","max_execution_time","max_input_time",
        "max_input_vars","post_max_size","upload_max_filesize","max_file_uploads",
        "date.timezone","precision","serialize_precision","display_errors","log_errors"};
    zend_string *key;
    if (!EG(ini_directives)) return -1;
    if (!defaults) {
        ZEND_HASH_FOREACH_STR_KEY(EG(ini_directives),key) {
            if (!key) continue;
            const char *s=ZSTR_VAL(key);
            size_t n=ZSTR_LEN(key);
            if (!n || n>128) return -1;
            for(size_t i=0;i<n;i++){
                unsigned char c=(unsigned char)s[i];
                if(!((c>='a'&&c<='z')||(c>='A'&&c<='Z')||(c>='0'&&c<='9')||c=='_'||c=='.'||c=='-')) return -1;
            }
            if(fwrite(s,1,n,stdout)!=n||fputc('\n',stdout)==EOF) return -1;
        } ZEND_HASH_FOREACH_END();
    } else {
        for(size_t i=0;i<sizeof(portable)/sizeof(portable[0]);i++){
            const char *name=portable[i];
            zend_ini_entry *e=zend_hash_str_find_ptr(EG(ini_directives),name,strlen(name));
            if(!e) continue;
            const char *v=e->value?ZSTR_VAL(e->value):"";
            size_t n=e->value?ZSTR_LEN(e->value):0;
            if(n>4096) return -1;
            for(size_t j=0;j<n;j++){
                unsigned char c=(unsigned char)v[j];
                if(!((c>='a'&&c<='z')||(c>='A'&&c<='Z')||(c>='0'&&c<='9')||c==' '||c=='_'||c=='.'||c=='-'||c=='+'||c=='/'||c==':'||c==','||c=='@')) return -1;
            }
            if(fprintf(stdout,"%s=",name)<0||fwrite(v,1,n,stdout)!=n||fputc('\n',stdout)==EOF) return -1;
        }
    }
    return fflush(stdout)==0?0:-1;
}
/* Management-only comparison of the startup registry, not an HTTP hook.
 * Values are restricted to the reviewed portable subset by the Rust caller.
 */
int pr_ini_matches(const char *name,const char *value) {
    if(!EG(ini_directives))return -1;
    zend_ini_entry *e=zend_hash_str_find_ptr(EG(ini_directives),name,strlen(name));
    if(!e||!e->value)return -1;
    const char *actual=ZSTR_VAL(e->value);
    if(!strcmp(name,"display_errors")||!strcmp(name,"log_errors")){
        if(!strcmp(value,"1"))return !strcmp(actual,"1")?0:-1;
        return (!strcmp(actual,"0")||!actual[0])?0:-1;
    }
    return strcmp(actual,value)==0?0:-1;
}
/* PHP startup may succeed despite a failed shared module load.
 * Require the actual registered PHP modules before readiness publication.
 * Ordinary PHP modules only; Zend extension identities need separate handling.
 */
int pr_require_extensions(const char *const *names,size_t count) {
    for (size_t i=0;i<count;i++) {
        if (!zend_hash_str_exists(&module_registry,names[i],strlen(names[i]))) {
            fprintf(stderr,"PHRUNNER_REQUIRED_EXTENSION_MISSING: %s\n",names[i]);
            return -1;
        }
    }
    return 0;
}
int pr_verify_managed_extension(const char *name,const char *version,const char *path) {
    zend_module_entry *m=zend_hash_str_find_ptr(&module_registry,name,strlen(name));
    struct link_map *map=NULL;
    const char *reason=NULL;
    if (!m) reason="module absent";
    else if (!m->module_started) reason="module not started";
    else if (!m->handle) reason="not a shared module";
    else if (!m->version || strcmp(m->version,version)) reason="version mismatch";
    else if (dlinfo(m->handle,RTLD_DI_LINKMAP,&map)!=0 || !map || !map->l_name) reason="loader identity unavailable";
    else if (strcmp(map->l_name,path)) reason="artifact path mismatch";
    if (reason) {
        fprintf(stderr,"PHRUNNER_MANAGED_EXTENSION_MISMATCH: %s (%s)\n",name,reason);
        return -1;
    }
    return 0;
}
void pr_shutdown(void) {
    pr_mysql_handle_thread_shutdown();
    pr_mysql_handle_summary();
    pr_mysqlnd_uninstall();
    php_module_shutdown();
    sapi_shutdown();
    tsrm_shutdown();
}
/* The configured names are retained by the Rust owner until all Zend
 * threads have joined. Restrict the native INI entry, not a userland
 * wrapper around ini_set(). Values come from the trusted startup php.ini.
 */
static const char *const *pr_locked_names=NULL;
static size_t pr_locked_count=0;
static int pr_apply_ini_locks(void) {
    for (size_t i=0;i<pr_locked_count;i++) {
        const char *name=pr_locked_names[i];
        zend_ini_entry *entry=zend_hash_str_find_ptr(EG(ini_directives),name,strlen(name));
        if (!entry) {
            fprintf(stderr,"PHRUNNER_UNKNOWN_LOCKED_INI: %s\n",name);
            return -1;
        }
        entry->modifiable &= ZEND_INI_SYSTEM;
    }
    return 0;
}
int pr_set_ini_locks(const char *const *names,size_t count) {
    pr_locked_names=names;
    pr_locked_count=count;
    return pr_apply_ini_locks();
}
void pr_thread_init(void) {
    (void)ts_resource(0);
    if (pr_apply_ini_locks()!=0) abort();
}
void pr_thread_shutdown(void) { pr_auto_forget();pr_mysql_handle_thread_shutdown(); ts_free_thread(); }
/* CLOCK_MONOTONIC, only on explicitly sampled requests. Never log
   application content, credentials or request identifiers. */
static uint64_t pr_now_ns(void) {
    struct timespec ts;
    if(clock_gettime(CLOCK_MONOTONIC,&ts)!=0) return 0;
    return (uint64_t)ts.tv_sec*1000000000ull+(uint64_t)ts.tv_nsec;
}
static uint64_t pr_elapsed(uint64_t start,uint64_t end) {
    return start && end>=start ? end-start : 0;
}
// Opt-in aggregate native phase diagnostics. Owner-local counters, no Zend
// pointers, no per-request logging, no changes to cleanup or admission.
// Phases can be inclusive; nested subphases must not be summed twice.
typedef enum {
    PR_PHASE_SELECT, PR_PHASE_BOOT, PR_PHASE_PREPARE, PR_PHASE_DISPATCH,
    PR_PHASE_CLEANUP, PR_PHASE_RUNTIME, PR_PHASE_GLOBALS, PR_PHASE_RESTORE,
    PR_PHASE_OBJECT_CHECK, PR_PHASE_STATIC_CHECK, PR_PHASE_FUNCTION_CHECK,
    PR_PHASE_OBJECT_APPLY, PR_PHASE_STATIC_APPLY, PR_PHASE_FUNCTION_APPLY,
    PR_PHASE_SURVIVORS, PR_PHASE_WEAKMAP, PR_PHASE_FINALIZE, PR_PHASE_ROOT, PR_PHASE_EPOCH,
    PR_PHASE_PREPARE_SESSION, PR_PHASE_PREPARE_SAPI, PR_PHASE_PREPARE_ENV,
    PR_PHASE_SHUTDOWN_CALLBACKS, PR_PHASE_SESSION_FINISH, PR_PHASE_OUTPUT_FINISH,
    PR_PHASE_REQUEST_RELEASE, PR_PHASE_RESOURCE_CHECK, PR_PHASE_SAPI_DEACTIVATE, PR_PHASE_SESSION_RESTORE,
    PR_PHASE_FIBER_SETUP, PR_PHASE_FIBER_DISPOSE,
    PR_PHASE_COUNT
} pr_phase;
static __thread int pr_phase_enabled;
#ifdef SAKER_FIXED32
// Read once per owning OS thread, never from request-mutated PHP state.
static __thread bool pr_opt_cache,pr_opt_sync,pr_opt_restore_plan,pr_opt_deferred_cleanup;
#endif
static __thread uint64_t pr_phase_ns[PR_PHASE_COUNT],pr_phase_cpu_ns[PR_PHASE_COUNT],pr_phase_calls[PR_PHASE_COUNT];
typedef struct { uint64_t wall,cpu; } pr_phase_stamp;
static inline uint64_t pr_thread_cpu_ns(void){
    struct timespec ts;
    if(clock_gettime(CLOCK_THREAD_CPUTIME_ID,&ts)!=0) return 0;
    return (uint64_t)ts.tv_sec*1000000000ull+(uint64_t)ts.tv_nsec;
}
static inline pr_phase_stamp pr_phase_begin(void){
    return pr_phase_enabled?(pr_phase_stamp){pr_now_ns(),pr_thread_cpu_ns()}:(pr_phase_stamp){0,0};
}
static inline void pr_phase_end(pr_phase phase,pr_phase_stamp start){
    if(start.wall){
        pr_phase_ns[phase]+=pr_elapsed(start.wall,pr_now_ns());
        pr_phase_cpu_ns[phase]+=pr_elapsed(start.cpu,pr_thread_cpu_ns());
        pr_phase_calls[phase]++;
    }
}
static inline int pr_phase_call(pr_phase phase,int (*fn)(void)){
    pr_phase_stamp start=pr_phase_begin();
    int result=fn();
    pr_phase_end(phase,start);
    return result;
}
#ifdef SAKER_FIXED32
static void pr_phase_dump(void){
    static const char *const names[PR_PHASE_COUNT]={
        "select","bootstrap","prepare","dispatch","cleanup","runtime","globals","restore",
        "object_check","static_check","function_check","object_apply","static_apply",
        "function_apply","survivors","weakmap_recheck","finalize","root","zend_epoch_restore",
        "prepare_session","prepare_sapi","prepare_environment","shutdown_callbacks","session_finish",
        "output_finish","request_release","resource_check","sapi_deactivate","session_ini_restore",
        "fiber_setup","fiber_dispose"
    };
    if(!pr_phase_enabled)return;
    for(unsigned i=0;i<PR_PHASE_COUNT;i++)
        if(pr_phase_calls[i])fprintf(stderr,"ISEKAI_PHASE_PROFILE phase=%s calls=%llu ns=%llu cpu_ns=%llu\n",names[i],
            (unsigned long long)pr_phase_calls[i],(unsigned long long)pr_phase_ns[i],(unsigned long long)pr_phase_cpu_ns[i]);
    pr_phase_enabled=0;
}
#endif
static int pr_execute_classic(const pr_request *req,pr_response *res,int *lifecycle_observed,int deploy_action,int *deploy_ready) {
    if(lifecycle_observed)*lifecycle_observed=0;
    if(deploy_ready)*deploy_ready=0;
    pr_context context={req,res,0,0,0,1};
    pr_auto_once_completed=0;pr_auto_dispatched=0;
    volatile int started=0, failed=0;
    memset(res,0,sizeof(*res)); res->status=200;
    pr_diagnostic_mode=req->diagnostic_mode;
    pr_diagnostic_response=pr_diagnostic_mode?res:NULL;
    SG(server_context)=&context;
    SG(options)|=SAPI_OPTION_NO_CHDIR;
    SG(request_info).request_method=req->method;
    SG(request_info).request_uri=(char *)req->uri;
    SG(request_info).query_string=(char *)req->query;
    SG(request_info).path_translated=(char *)req->script;
    SG(request_info).content_type=req->content_type;
    SG(request_info).content_length=(zend_long)req->body_len;
    SG(request_info).proto_num=req->proto_num;
    SG(request_info).no_headers=0;
    SG(request_info).headers_only=0;
    SG(request_info).argc=0; SG(request_info).argv=NULL;
    SG(sapi_headers).http_response_code=200;
    volatile uint64_t startup_begin=req->profile?pr_now_ns():0, execute_begin=0;
    zend_first_try {
        if (req->authorization && req->authorization[0]) php_handle_auth_data(req->authorization);
        if (php_request_startup()==SUCCESS) {
            started=1;
            if (pr_apply_ini_locks()!=0) abort();
            if(req->profile){execute_begin=pr_now_ns();res->startup_ns=pr_elapsed(startup_begin,execute_begin);}
            if(pr_inline_mode==2&&pr_auto_generation!=pr_auto_seen_generation){
                if(pr_auto_generation>1&&!pr_invalidate_cached_code()){failed=1;goto auto_classic_done;}
                pr_auto_seen_generation=pr_auto_generation;
            }
            if(deploy_action==2&&!pr_invalidate_cached_code()){failed=1;goto auto_classic_done;}
            if(deploy_action==1)php_clear_stat_cache(1,NULL,0);
            if(deploy_ready)*deploy_ready=1;
            zend_file_handle file;
            zend_stream_init_filename(&file,req->script);
            context.allow_stream=1;
            pr_auto_registered=0;pr_auto_candidate=0;
            pr_registration_open=pr_inline_mode==2;
            if (!php_execute_script(&file) && EG(exit_status)!=0) failed=1;
            pr_registration_open=0;
            context.allow_stream=0;
            zend_destroy_file_handle(&file);
auto_classic_done:;
        } else { failed=1; }
    } zend_catch { if (!started || EG(exit_status)!=0) failed=1;pr_auto_candidate=0; } zend_end_try();
    pr_registration_open=0;
    pr_auto_registered=0;
    context.allow_stream=0;
    if (!started) {
        /* A failed startup may leave a partially initialized Zend context.
           Do not reuse it. Supervisor must restart the process. */
        fprintf(stderr,"PHrunner: PHP request startup failed\n");
        abort();
    }
    pr_isekai_before_teardown();
    uint64_t shutdown_begin=req->profile?pr_now_ns():0;
    if(req->profile)res->execute_ns=pr_elapsed(execute_begin,shutdown_begin);
    zend_first_try {
        php_request_shutdown(NULL);
    } zend_catch {
        fprintf(stderr,"PHrunner: PHP request shutdown failed\n");
        abort();
    } zend_end_try();
    if(pr_scoped_mysqli_pool && pr_mysqlnd_active_leases()!=0){
        fprintf(stderr,"Tensekai: scoped mysqli lease survived Classic shutdown; refusing context reuse\n");abort();
    }
    if(req->profile)res->shutdown_ns=pr_elapsed(shutdown_begin,pr_now_ns());
    SG(server_context)=NULL;
    SG(request_info).request_method=NULL;
    SG(request_info).request_uri=NULL;
    SG(request_info).query_string=NULL;
    SG(request_info).path_translated=NULL;
    SG(request_info).content_type=NULL;
    SG(request_info).cookie_data=NULL;
    pr_diagnostic_response=NULL;pr_diagnostic_mode=0;
    res->execution_failed=failed?1:0;
    if (failed && context.streaming) res->failed=1;
    if (failed && res->status<400) res->status=500;
    if(lifecycle_observed&&pr_inline_mode==2&&pr_auto_once_completed==1&&pr_auto_dispatched&&
       !failed&&!res->failed&&!context.streaming&&res->status>=200&&res->status<300)
        *lifecycle_observed=1;
    pr_auto_once_completed=0;pr_auto_dispatched=0;
    /* A redirect or a streamed response does not qualify this entrypoint
     * for resident dispatch. Only a completed buffered 2xx discovery does. */
    if(pr_inline_mode==2&&pr_auto_candidate&&!failed&&!res->failed&&
       !context.streaming&&res->status>=200&&res->status<300){
        pr_auto_forget();
        pr_auto_path=strdup(req->script);
        if(pr_auto_path)pr_auto_eligible_generation=pr_auto_generation;
    }
    pr_auto_candidate=0;
    return res->failed ? -1 : 0;
}
int pr_execute(const pr_request *req,pr_response *res) {
    return pr_execute_classic(req,res,NULL,0,NULL);
}
// Called only by the opt-in standalone worker gate, not by discovery.
int pr_execute_deploy(const pr_request *req,pr_response *res,int action,int *ready){
    return pr_execute_classic(req,res,NULL,action,ready);
}
void pr_free(pr_response *res) {
    free(res->body); free(res->headers);
    memset(res,0,sizeof(*res));
}

#ifdef SAKER_FIXED32
/* Experimental opt-in only, built against the separately patched ZTS SDK.
 * The Rust owner retains stable pr_request/pr_response buffers until teardown.
 * Classic/persistent functions are unchanged. Explicit Fiber::suspend(ms)
 * is the only scheduling contract in this stage, not transparent async PHP.
 */
extern int saker_tsrm_probe_create(int);
extern int saker_tsrm_probe_select(int);
extern int saker_tsrm_probe_destroy(int);
extern int isekai_fiber_stack_arm(unsigned slot,zend_fiber_context *context) __attribute__((weak));
extern int isekai_fiber_stack_prewarm(unsigned slot) __attribute__((weak));
extern int isekai_fiber_stack_disarm(void) __attribute__((weak));
extern int isekai_fiber_stack_idle(unsigned slot) __attribute__((weak));
extern int isekai_fiber_stack_drain(uint64_t *hits) __attribute__((weak));
#include "isekai_zend_epoch.h"
enum { PR_FIXED32_CAP=32 };
typedef struct {
    pr_context context;
    int created,live;
    zval warm_fiber;
    zend_long warm_resource_floor;
    int warm_rc,dirty;
    pr_zend_epoch *epoch;
    int epoch_retired;
} pr_fixed32_slot;
static __thread pr_fixed32_slot pr_fixed32_slots[PR_FIXED32_CAP];
static __thread void *pr_fixed32_root_cache,*pr_fixed32_root_heap;
static __thread bool pr_fixed32_reuse_fiber_stack;
static __thread unsigned pr_fixed32_prewarmed_fiber_stacks;
#define F32_CHECK(c,m) do{if(!(c)){fprintf(stderr,"SAKER_FIXED32_FAIL %s\n",m);fflush(stderr);abort();}}while(0)
static int pr_fixed32_epoch_enabled(void){
    const char *s=getenv("TENSEKAI_HTTP_K128");
    return s&&!strcmp(s,"1");
}
int pr_fixed32_compatible(int warm,int accelerator){
    if(pr_fixed32_epoch_enabled()&&(!warm||!accelerator||!pr_zend_epoch_available()))return 0;
    if(pr_inline_mode!=(warm?1:0)||pr_isekai_enabled||
       INI_INT("max_execution_time")!=0||INI_INT("max_input_time")>0)return 0;
    if(!accelerator)return !INI_BOOL("opcache.enable");
    /* Experimental immutable process generation. No shared-cache reset,
       preloading, disk cache, protected mappings or forced restart. */
    const char *disk=INI_STR("opcache.file_cache"),*preload=INI_STR("opcache.preload"),
               *restrict_api=INI_STR("opcache.restrict_api"),*jit=INI_STR("opcache.jit");
    return warm&&INI_BOOL("opcache.enable")&&
        !INI_BOOL("opcache.validate_timestamps")&&!INI_BOOL("opcache.file_cache_only")&&
        !INI_BOOL("opcache.protect_memory")&&!INI_BOOL("opcache.enable_file_override")&&
        INI_INT("opcache.force_restart_timeout")==0&&
        INI_INT("opcache.file_update_protection")==0&&
        (!disk||!*disk)&&(!preload||!*preload)&&(!restrict_api||!*restrict_api)&&
        jit&&(!strcmp(jit,"disable")||!strcmp(jit,"function")||!strcmp(jit,"tracing"));
}
static void pr_fixed32_root_check(void){
    F32_CHECK(tsrm_get_ls_cache()==pr_fixed32_root_cache&&zend_mm_get_heap()==pr_fixed32_root_heap,"root ownership");
    F32_CHECK(!zend_fiber_switch_blocked(),"root Fiber guard");
}
int pr_fixed32_root_init(void){
    pr_thread_init();
    sapi_initialize_empty_request();
    SG(options)|=SAPI_OPTION_NO_CHDIR;
    F32_CHECK(php_request_startup()==SUCCESS,"root startup");
    pr_fixed32_root_cache=tsrm_get_ls_cache();pr_fixed32_root_heap=zend_mm_get_heap();
    pr_fixed32_root_check();
    const char *ci=getenv("GITHUB_ACTIONS"),*reuse=getenv("TENSEKAI_CI_FIXED32_REUSE_FIBER_STACK");
    const char *sync=getenv("SAKER_ISEKAI_SYNC_ONLY");
    pr_fixed32_reuse_fiber_stack=ci&&!strcmp(ci,"true")&&reuse&&!strcmp(reuse,"1")&&
        pr_fixed32_epoch_enabled()&&(!sync||strcmp(sync,"1"));
    if(pr_fixed32_reuse_fiber_stack){
        F32_CHECK(isekai_fiber_stack_arm&&isekai_fiber_stack_prewarm&&isekai_fiber_stack_disarm&&
                  isekai_fiber_stack_idle&&isekai_fiber_stack_drain,"guarded Fiber stack SDK");
    }
    return 1;
}
static void pr_fixed32_select(int id){
    F32_CHECK(id>=0&&id<PR_FIXED32_CAP&&pr_fixed32_slots[id].live,"live slot");
    F32_CHECK(saker_tsrm_probe_select(id),"select slot");
    pr_context *context=&pr_fixed32_slots[id].context;
    F32_CHECK(SG(server_context)==context&&tsrm_get_ls_cache()!=pr_fixed32_root_cache&&zend_mm_get_heap()!=pr_fixed32_root_heap,"slot ownership");
    pr_diagnostic_mode=context->request->diagnostic_mode;
    pr_diagnostic_response=pr_diagnostic_mode?context->response:NULL;
}
static void pr_fixed32_restore_root(void){
    pr_diagnostic_response=NULL;pr_diagnostic_mode=0;
    F32_CHECK(saker_tsrm_probe_select(-1),"select root");
    pr_fixed32_root_check();
}
/* Return 0 for completed/failed script, or a bounded positive suspension.
 * A bailout cannot safely resume another request: fail closed. */
static int pr_fixed32_eval(pr_response *res,const char *expr,int cancel){
    volatile int ok=0;
    zval result;ZVAL_UNDEF(&result);
    F32_CHECK(!zend_fiber_switch_blocked(),"live Fiber guard");
    zend_first_try {
        ok=zend_eval_string((char *)expr,&result,"Saker Fixed32 owner")==SUCCESS&&!EG(exception);
    } zend_catch {
        F32_CHECK(0,"Zend bailout in experimental slot");
    } zend_end_try();
    if(!ok){
        if(EG(exception))zend_clear_exception();
        if(!Z_ISUNDEF(result))zval_ptr_dtor(&result);
        res->execution_failed=1;
        if(res->status<400)res->status=500;
        return 0;
    }
    F32_CHECK(Z_TYPE(result)==IS_LONG&&Z_LVAL(result)>=0&&Z_LVAL(result)<=2000,"invalid explicit Fiber delay");
    int wait=(int)Z_LVAL(result);zval_ptr_dtor(&result);
    F32_CHECK(!cancel||wait==0,"cancelled request yielded again");
    return wait;
}
int pr_fixed32_begin(int id,const pr_request *req,pr_response *res){
    pr_fixed32_root_check();
    F32_CHECK(id>=0&&id<PR_FIXED32_CAP&&!pr_fixed32_slots[id].live,"admission");
    pr_fixed32_slot *slot=&pr_fixed32_slots[id];
    if(!slot->created){F32_CHECK(saker_tsrm_probe_create(id),"create slot");slot->created=1;}
    F32_CHECK(saker_tsrm_probe_select(id),"select new slot");
    memset(res,0,sizeof(*res));res->status=200;
    slot->context=(pr_context){req,res,0,0,0};slot->live=1;
    sapi_initialize_empty_request();
    SG(server_context)=&slot->context;SG(options)|=SAPI_OPTION_NO_CHDIR;
    SG(request_info).request_method=req->method;SG(request_info).request_uri=(char *)req->uri;
    SG(request_info).query_string=(char *)req->query;SG(request_info).path_translated=(char *)req->script;
    SG(request_info).content_type=req->content_type;SG(request_info).content_length=(zend_long)req->body_len;
    SG(request_info).argc=0;SG(request_info).argv=NULL;SG(sapi_headers).http_response_code=200;
    pr_diagnostic_mode=req->diagnostic_mode;pr_diagnostic_response=pr_diagnostic_mode?res:NULL;
    zend_first_try {
        if(req->authorization&&req->authorization[0])php_handle_auth_data(req->authorization);
        F32_CHECK(php_request_startup()==SUCCESS,"slot startup");
        F32_CHECK(pr_apply_ini_locks()==0,"slot INI locks");
    } zend_catch { F32_CHECK(0,"slot startup bailout"); } zend_end_try();
    SG(request_info).proto_num=req->proto_num;
    F32_CHECK(!SG(headers_sent)&&!SG(request_info).no_headers,"normal SAPI headers");
    F32_CHECK(tsrm_get_ls_cache()!=pr_fixed32_root_cache&&zend_mm_get_heap()!=pr_fixed32_root_heap,"distinct slot");
    /* For this gate require the approved script inside the owning Fiber.
     * Top-level script scope differs from php_execute_script; production
     * compatibility and transparent I/O hooks require later gates. */
    int wait=pr_fixed32_eval(res,
        "(static function(){"
        "if(isset($GLOBALS['__saker_fixed32_fiber']))throw new LogicException('dirty slot');"
        "$f=new Fiber(static function(){require $_SERVER['SCRIPT_FILENAME'];});"
        "$GLOBALS['__saker_fixed32_fiber']=$f;$v=$f->start();"
        "return $f->isTerminated()?0:(is_int($v)&&$v>0?$v:-1);})()",0);
    pr_fixed32_restore_root();return wait;
}
int pr_fixed32_resume(int id,int cancel){
    pr_fixed32_root_check();pr_fixed32_select(id);
    pr_response *res=pr_fixed32_slots[id].context.response;
    int wait=pr_fixed32_eval(res,cancel?
        "(static function(){$f=$GLOBALS['__saker_fixed32_fiber'];$v=$f->throw(new RuntimeException('Isekai request cancelled'));return $f->isTerminated()?0:-1;})()":
        "(static function(){$f=$GLOBALS['__saker_fixed32_fiber'];$v=$f->resume(true);return $f->isTerminated()?0:(is_int($v)&&$v>0?$v:-1);})()",cancel);
    pr_fixed32_restore_root();return wait;
}
int pr_fixed32_end(int id){
    pr_fixed32_root_check();pr_fixed32_select(id);
    pr_fixed32_slot *slot=&pr_fixed32_slots[id];pr_response *res=slot->context.response;
    zend_first_try {
        php_request_shutdown(NULL);
    } zend_catch { F32_CHECK(0,"slot shutdown bailout"); } zend_end_try();
    F32_CHECK(zend_fiber_switch_blocked(),"slot shutdown guard");
    SG(server_context)=NULL;
    SG(request_info).request_method=NULL;SG(request_info).request_uri=NULL;
    SG(request_info).query_string=NULL;SG(request_info).path_translated=NULL;
    SG(request_info).content_type=NULL;SG(request_info).cookie_data=NULL;
    if(res->execution_failed&&res->status<400)res->status=500;
    slot->live=0;memset(&slot->context,0,sizeof(slot->context));
    pr_fixed32_restore_root();
    return res->failed?-1:0;
}
void pr_fixed32_root_shutdown(void){
    pr_fixed32_root_check();
    for(int i=0;i<PR_FIXED32_CAP;i++){
        F32_CHECK(!pr_fixed32_slots[i].live,"undrained slot");
        if(pr_fixed32_slots[i].created){
            F32_CHECK(saker_tsrm_probe_destroy(i),"destroy slot");
            if(pr_fixed32_slots[i].epoch)pr_zend_epoch_destroy(pr_fixed32_slots[i].epoch);
        }
    }
    pr_fixed32_root_check();
    php_request_shutdown(NULL);
    pr_thread_shutdown();
}
#endif


/* Experimental application callback: one Zend request per worker generation.
 * Not a general SAPI request. All request data and response bytes cross an
 * explicit value boundary; no PHP request-allocated zval outlives shutdown.
 * A Zend bailout poisons the process, never continue in an unknown context. */
#ifdef SAKER_FIXED32
static __thread struct { zval persistent_dispatch; } pr_warm_storage_2[PR_WARM_WORLD_COUNT];
#define persistent_dispatch (pr_warm_storage_2[pr_warm_owner].persistent_dispatch)
#else
static __thread zval persistent_dispatch;
#endif
#ifdef SAKER_FIXED32
static __thread struct { zend_fcall_info_cache persistent_dispatch_fcc; } pr_warm_storage_3[PR_WARM_WORLD_COUNT];
#define persistent_dispatch_fcc (pr_warm_storage_3[pr_warm_owner].persistent_dispatch_fcc)
#else
static __thread zend_fcall_info_cache persistent_dispatch_fcc;
#endif
#ifdef SAKER_FIXED32
static __thread struct { int persistent_started; } pr_warm_storage_4[PR_WARM_WORLD_COUNT];
#define persistent_started (pr_warm_storage_4[pr_warm_owner].persistent_started)
#else
static __thread int persistent_started;
#endif
#ifdef SAKER_FIXED32
static __thread struct { uint64_t persistent_generation; } pr_warm_storage_5[PR_WARM_WORLD_COUNT];
#define persistent_generation (pr_warm_storage_5[pr_warm_owner].persistent_generation)
#else
static __thread uint64_t persistent_generation;
#endif
#ifdef SAKER_FIXED32
static __thread struct { unsigned persistent_count; } pr_warm_storage_6[PR_WARM_WORLD_COUNT];
#define persistent_count (pr_warm_storage_6[pr_warm_owner].persistent_count)
#else
static __thread unsigned persistent_count;
#endif
#ifdef SAKER_FIXED32
static __thread struct { zend_long persistent_timeout; } pr_warm_storage_7[PR_WARM_WORLD_COUNT];
#define persistent_timeout (pr_warm_storage_7[pr_warm_owner].persistent_timeout)
#else
static __thread zend_long persistent_timeout;
#endif
#ifdef SAKER_FIXED32
static __thread struct { int persistent_http_idle; } pr_warm_storage_8[PR_WARM_WORLD_COUNT];
#define persistent_http_idle (pr_warm_storage_8[pr_warm_owner].persistent_http_idle)
#else
static __thread int persistent_http_idle;
#endif
#ifdef SAKER_FIXED32
static __thread struct { HashTable *persistent_boot_shutdown; } pr_warm_storage_9[PR_WARM_WORLD_COUNT];
#define persistent_boot_shutdown (pr_warm_storage_9[pr_warm_owner].persistent_boot_shutdown)
#else
static __thread HashTable *persistent_boot_shutdown;
#endif
#ifdef SAKER_FIXED32
static __thread struct { zend_function *persistent_boundary_function; } pr_warm_storage_10[PR_WARM_WORLD_COUNT];
#define persistent_boundary_function (pr_warm_storage_10[pr_warm_owner].persistent_boundary_function)
#else
static __thread zend_function *persistent_boundary_function;
#endif
#ifdef SAKER_FIXED32
static __thread struct { int persistent_error_reporting; } pr_warm_storage_11[PR_WARM_WORLD_COUNT];
#define persistent_error_reporting (pr_warm_storage_11[pr_warm_owner].persistent_error_reporting)
#else
static __thread int persistent_error_reporting;
#endif

// Keep a real internal-function frame below the userland call. Otherwise
// zend_call_function converts the top-level unwind-exit into zend_bailout.
// Never install an application-visible replacement for exit()/die().
static zend_execute_data *pr_http_enter_boundary(void){
    ZEND_ASSERT(!EG(current_execute_data));
    zend_execute_data *frame=zend_vm_stack_push_call_frame(ZEND_CALL_TOP_FUNCTION,persistent_boundary_function,0,NULL);
    frame->prev_execute_data=NULL;
    frame->opline=NULL;
    frame->return_value=NULL;
    frame->symbol_table=NULL;
    EG(current_execute_data)=frame;
    return frame;
}
static void pr_http_leave_boundary(zend_execute_data *frame){
    EG(current_execute_data)=NULL;
    zend_vm_stack_free_call_frame(frame);
}
static int pr_http_consume_exit(void){
    if(!EG(exception)||!zend_is_unwind_exit(EG(exception)))return 0;
    zend_clear_exception();
    EG(exit_status)=0;
    return 1;
}
static void pr_http_clear_last_error(void){
    if(PG(last_error_message)){zend_string_release(PG(last_error_message));PG(last_error_message)=NULL;}
    if(PG(last_error_file)){zend_string_release(PG(last_error_file));PG(last_error_file)=NULL;}
    PG(last_error_type)=0;PG(last_error_lineno)=0;
}
static int pr_http_clone_shutdown(void){
    if(BG(user_shutdown_function_names))return 0;
    if(!persistent_boot_shutdown)return 1;
    zend_string *key;php_shutdown_function_entry *source;
    ZEND_HASH_FOREACH_STR_KEY_PTR(persistent_boot_shutdown,key,source){
        php_shutdown_function_entry copy=*source;
        zend_fcc_addref(&copy.fci_cache);
        copy.params=copy.param_count?safe_emalloc(copy.param_count,sizeof(zval),0):NULL;
        for(uint32_t i=0;i<copy.param_count;i++)ZVAL_COPY(&copy.params[i],&source->params[i]);
        bool ok=key?register_user_shutdown_function(ZSTR_VAL(key),ZSTR_LEN(key),&copy):append_user_shutdown_function(&copy);
        if(!ok){
            zend_fcc_dtor(&copy.fci_cache);
            for(uint32_t i=0;i<copy.param_count;i++)zval_ptr_dtor(&copy.params[i]);
            if(copy.params)efree(copy.params);
            return 0;
        }
    }ZEND_HASH_FOREACH_END();
    return !EG(exception);
}
static int pr_http_shutdown_entry(zval *value){
    php_shutdown_function_entry *entry=Z_PTR_P(value);
    zend_call_known_fcc(&entry->fci_cache,NULL,entry->param_count,entry->params,NULL);
    return EG(exception)?ZEND_HASH_APPLY_STOP:ZEND_HASH_APPLY_KEEP;
}
static int pr_http_run_shutdown(void){
    if(!BG(user_shutdown_function_names))return 1;
    zend_execute_data *frame=pr_http_enter_boundary();
    // Unlike php_call_shutdown_functions(), do not swallow a true bailout.
    zend_hash_apply(BG(user_shutdown_function_names),pr_http_shutdown_entry);
    int ok=!EG(exception)||pr_http_consume_exit();
    pr_http_leave_boundary(frame);
    if(!ok)return 0;
    php_free_shutdown_functions();
    return !EG(exception)&&!BG(user_shutdown_function_names);
}
static void pr_http_free_shutdown_templates(void){
    // A generation teardown is not another logical HTTP request.
    php_free_shutdown_functions();
    if(persistent_boot_shutdown){
        BG(user_shutdown_function_names)=persistent_boot_shutdown;
        persistent_boot_shutdown=NULL;
        php_free_shutdown_functions();
    }
}

// Store only the session module's INI values, not PHP objects or user data.
// The baseline is owned by this Zend generation. No global INI mutations.
#define PR_SESSION_INI_MAX 64
typedef struct {zend_ini_entry *entry;zend_string *value;} pr_session_ini;
#ifdef SAKER_FIXED32
static __thread struct { pr_session_ini persistent_session_ini[PR_SESSION_INI_MAX]; } pr_warm_storage_12[PR_WARM_WORLD_COUNT];
#define persistent_session_ini (pr_warm_storage_12[pr_warm_owner].persistent_session_ini)
#else
static __thread pr_session_ini persistent_session_ini[PR_SESSION_INI_MAX];
#endif
#ifdef SAKER_FIXED32
static __thread struct { size_t persistent_session_ini_count; } pr_warm_storage_13[PR_WARM_WORLD_COUNT];
#define persistent_session_ini_count (pr_warm_storage_13[pr_warm_owner].persistent_session_ini_count)
#else
static __thread size_t persistent_session_ini_count;
#endif
static void pr_session_release_ini(void){
    for(size_t i=0;i<persistent_session_ini_count;i++){
        if(persistent_session_ini[i].value)zend_string_release(persistent_session_ini[i].value);
    }
    persistent_session_ini_count=0;
}
static int pr_session_snapshot_ini(void){
    zend_ini_entry *entry;
    ZEND_HASH_MAP_FOREACH_PTR(EG(ini_directives),entry){
        if(ZSTR_LEN(entry->name)<8||memcmp(ZSTR_VAL(entry->name),"session.",8))continue;
        if(persistent_session_ini_count==PR_SESSION_INI_MAX)return 0;
        persistent_session_ini[persistent_session_ini_count++]=(pr_session_ini){entry,entry->value?zend_string_copy(entry->value):NULL};
    }ZEND_HASH_FOREACH_END();
    return 1;
}
static int pr_session_restore_ini(void){
    // This runs after SAPI deactivation, so header-sensitive session INI
    // setters see a clean header state. The module is no longer active.
    for(size_t i=0;i<persistent_session_ini_count;i++){
        pr_session_ini *p=&persistent_session_ini[i];
        zend_string *current=p->entry->value;
        if(current==p->value||(current&&p->value&&zend_string_equals(current,p->value)))continue;
        if(!p->value||zend_alter_ini_entry(p->entry->name,p->value,ZEND_INI_USER,ZEND_INI_STAGE_DEACTIVATE)!=SUCCESS)return 0;
    }
    return 1;
}
static int pr_session_dirty(void){
    return PS(session_status)==php_session_active||PS(id)!=NULL||
        PS(mod_data)!=NULL||!Z_ISUNDEF(PS(http_session_vars))||
        !Z_ISUNDEF(PS(mod_user_names).ps_open)||
        zend_hash_str_exists(&EG(symbol_table),"_SESSION",sizeof("_SESSION")-1);
}
static int pr_session_files_only(void){
    return !PS(auto_start)&&PS(mod)&&!strcmp(PS(mod)->s_name,"files")&&
        !PS(use_trans_sid)&&PS(use_only_cookies)&&
        !PS(mod_user_implemented)&&Z_ISUNDEF(PS(mod_user_names).ps_open);
}
static int pr_session_finish(void){
    if(!pr_session_dirty())return 1;
    if(!pr_session_files_only())return 0;
    // Match the built-in files handler lifecycle. On failure paths the
    // session is aborted instead; no request is replayed.
    if(PS(session_status)==php_session_active&&php_session_flush(1)!=SUCCESS)return 0;
    if(EG(exception))return 0;
    if(session_module_entry.request_shutdown_func(MODULE_PERSISTENT,session_module_entry.module_number)!=SUCCESS)return 0;
    zend_hash_str_del(&EG(symbol_table),"_SESSION",sizeof("_SESSION")-1);
    // Zend caches constant addresses in compiled opcodes. PHP itself
    // updates SID in place; deleting its hash entry would leave stale
    // pointers. Cookie-only sessions keep the value empty between calls.
    zval *sid=zend_get_constant_str("SID",sizeof("SID")-1);
    if(sid){zval_ptr_dtor(sid);ZVAL_EMPTY_STRING(sid);}
    if(EG(exception)||pr_session_dirty())return 0;
    return 1;
}
static int pr_session_begin(void){
    // RINIT reinitializes the module's request globals; the configured
    // save-handler and serializer are selected from restored INI values.
    if(!pr_session_files_only())return 0;
    return session_module_entry.request_startup_func(MODULE_PERSISTENT,session_module_entry.module_number)==SUCCESS&&
        !EG(exception)&&!pr_session_dirty();
}

// Only the modified INI registry is traversed on the hot path. Bootstrap
// changes are retained; safe request-local changes are restored. Unknown
// extension setters require a full recycle rather than a guessed reset.
typedef struct {zend_ini_entry *entry;zend_string *value;} pr_runtime_ini;
#define PR_RUNTIME_INI_MAX 256
#ifdef SAKER_FIXED32
static __thread struct { pr_runtime_ini persistent_runtime_ini[PR_RUNTIME_INI_MAX]; } pr_warm_storage_14[PR_WARM_WORLD_COUNT];
#define persistent_runtime_ini (pr_warm_storage_14[pr_warm_owner].persistent_runtime_ini)
#else
static __thread pr_runtime_ini persistent_runtime_ini[PR_RUNTIME_INI_MAX];
#endif
#ifdef SAKER_FIXED32
static __thread struct { size_t persistent_runtime_ini_count; } pr_warm_storage_15[PR_WARM_WORLD_COUNT];
#define persistent_runtime_ini_count (pr_warm_storage_15[pr_warm_owner].persistent_runtime_ini_count)
#else
static __thread size_t persistent_runtime_ini_count;
#endif
#ifdef SAKER_FIXED32
static __thread struct { zval persistent_error_handler,persistent_exception_handler; } pr_warm_storage_16[PR_WARM_WORLD_COUNT];
#define persistent_error_handler (pr_warm_storage_16[pr_warm_owner].persistent_error_handler)
#define persistent_exception_handler (pr_warm_storage_16[pr_warm_owner].persistent_exception_handler)
#else
static __thread zval persistent_error_handler,persistent_exception_handler;
#endif
#ifdef SAKER_FIXED32
static __thread struct { int persistent_error_handler_depth,persistent_exception_handler_depth; } pr_warm_storage_17[PR_WARM_WORLD_COUNT];
#define persistent_error_handler_depth (pr_warm_storage_17[pr_warm_owner].persistent_error_handler_depth)
#define persistent_exception_handler_depth (pr_warm_storage_17[pr_warm_owner].persistent_exception_handler_depth)
#else
static __thread int persistent_error_handler_depth,persistent_exception_handler_depth;
#endif
#ifdef SAKER_FIXED32
static __thread struct { int persistent_error_handler_mask,persistent_error_handler_mask_depth; } pr_warm_storage_18[PR_WARM_WORLD_COUNT];
#define persistent_error_handler_mask (pr_warm_storage_18[pr_warm_owner].persistent_error_handler_mask)
#define persistent_error_handler_mask_depth (pr_warm_storage_18[pr_warm_owner].persistent_error_handler_mask_depth)
static __thread int pr_fixed32_error_predecessor_masks[PR_WARM_WORLD_COUNT];
#define persistent_error_predecessor_mask (pr_fixed32_error_predecessor_masks[pr_warm_owner])
#else
static __thread int persistent_error_handler_mask,persistent_error_handler_mask_depth;
#endif
#ifdef SAKER_FIXED32
static __thread struct { char *persistent_timezone; } pr_warm_storage_19[PR_WARM_WORLD_COUNT];
#define persistent_timezone (pr_warm_storage_19[pr_warm_owner].persistent_timezone)
#else
static __thread char *persistent_timezone;
#endif
#ifdef SAKER_FIXED32
static __thread struct { php_json_error_code persistent_json_error; } pr_warm_storage_20[PR_WARM_WORLD_COUNT];
#define persistent_json_error (pr_warm_storage_20[pr_warm_owner].persistent_json_error)
#else
static __thread php_json_error_code persistent_json_error;
#endif
#ifdef SAKER_FIXED32
static __thread struct { int persistent_json_depth,persistent_json_max_depth; } pr_warm_storage_21[PR_WARM_WORLD_COUNT];
#define persistent_json_depth (pr_warm_storage_21[pr_warm_owner].persistent_json_depth)
#define persistent_json_max_depth (pr_warm_storage_21[pr_warm_owner].persistent_json_max_depth)
#else
static __thread int persistent_json_depth,persistent_json_max_depth;
#endif
#ifdef SAKER_FIXED32
static __thread struct { php_pcre_error_code persistent_pcre_error; } pr_warm_storage_22[PR_WARM_WORLD_COUNT];
#define persistent_pcre_error (pr_warm_storage_22[pr_warm_owner].persistent_pcre_error)
#else
static __thread php_pcre_error_code persistent_pcre_error;
#endif
#ifdef SAKER_FIXED32
static __thread struct { zend_date_globals *persistent_date_globals; } pr_warm_storage_23[PR_WARM_WORLD_COUNT];
#define persistent_date_globals (pr_warm_storage_23[pr_warm_owner].persistent_date_globals)
#else
static __thread zend_date_globals *persistent_date_globals;
#endif

// ext/date's private globals ID is not exported through php_date.h.
// Resolve the registered module's public ZTS globals descriptor once on
// this PHP thread. No extern declaration of a private symbol.
static zend_date_globals *pr_date_globals(void){
    zend_module_entry *m=zend_hash_str_find_ptr(&module_registry,"date",sizeof("date")-1);
    if(!m||!m->module_started||!m->globals_id_ptr||m->globals_size!=sizeof(zend_date_globals))return NULL;
    return TSRMG_BULK(*m->globals_id_ptr,zend_date_globals *);
}
#ifdef SAKER_FIXED32
static __thread struct { uint32_t persistent_env_count; } pr_warm_storage_24[PR_WARM_WORLD_COUNT];
#define persistent_env_count (pr_warm_storage_24[pr_warm_owner].persistent_env_count)
#else
static __thread uint32_t persistent_env_count;
#endif
#ifdef SAKER_FIXED32
static __thread struct { zend_llist *persistent_ticks; } pr_warm_storage_25[PR_WARM_WORLD_COUNT];
#define persistent_ticks (pr_warm_storage_25[pr_warm_owner].persistent_ticks)
#else
static __thread zend_llist *persistent_ticks;
#endif
#ifdef SAKER_FIXED32
static __thread struct { php_stream_context *persistent_default_context; } pr_warm_storage_26[PR_WARM_WORLD_COUNT];
#define persistent_default_context (pr_warm_storage_26[pr_warm_owner].persistent_default_context)
#else
static __thread php_stream_context *persistent_default_context;
#endif
#ifdef SAKER_FIXED32
static __thread struct { HashTable *persistent_stream_wrappers; } pr_warm_storage_27[PR_WARM_WORLD_COUNT];
#define persistent_stream_wrappers (pr_warm_storage_27[pr_warm_owner].persistent_stream_wrappers)
#else
static __thread HashTable *persistent_stream_wrappers;
#endif
#ifdef SAKER_FIXED32
static __thread struct { zend_class_entry *persistent_db_classes[10]; } pr_warm_storage_28[PR_WARM_WORLD_COUNT];
#define persistent_db_classes (pr_warm_storage_28[pr_warm_owner].persistent_db_classes)
#else
static __thread zend_class_entry *persistent_db_classes[10];
#endif
static int pr_ini_equal(zend_string *a,zend_string *b){
    return a==b||(a&&b&&zend_string_equals(a,b));
}
static int pr_ini_safe_restore(zend_string *name){
    static const char *safe[]={"precision","serialize_precision","default_charset","default_mimetype","display_errors","log_errors","error_log","error_reporting","memory_limit","date.timezone","intl.default_locale"};
    if(ZSTR_LEN(name)>=8&&!memcmp(ZSTR_VAL(name),"session.",8))return 1;
    for(size_t i=0;i<sizeof(safe)/sizeof(safe[0]);i++)
        if(zend_string_equals_cstr(name,safe[i],strlen(safe[i])))return 1;
    return 0;
}
static int pr_runtime_snapshot(void){
    persistent_runtime_ini_count=0;
    ZVAL_COPY(&persistent_error_handler,&EG(user_error_handler));
    ZVAL_COPY(&persistent_exception_handler,&EG(user_exception_handler));
    persistent_error_handler_depth=zend_stack_count(&EG(user_error_handlers));
    persistent_exception_handler_depth=zend_stack_count(&EG(user_exception_handlers));
    persistent_error_handler_mask=EG(user_error_handler_error_reporting);
    persistent_error_handler_mask_depth=zend_stack_count(&EG(user_error_handlers_error_reporting));
#ifdef SAKER_FIXED32
    persistent_error_predecessor_mask=persistent_error_handler_mask_depth==1?zend_stack_int_top(&EG(user_error_handlers_error_reporting)):0;
#endif
    persistent_date_globals=pr_date_globals();
    if(!persistent_date_globals)return 0;
    persistent_timezone=persistent_date_globals->timezone?estrdup(persistent_date_globals->timezone):NULL;
    // Snapshot scalar fields only, never copy allocator or cache pointers.
    persistent_json_error=JSON_G(error_code);
    persistent_json_depth=JSON_G(encoder_depth);
    persistent_json_max_depth=JSON_G(encode_max_depth);
    persistent_pcre_error=PCRE_G(error_code);
    persistent_env_count=zend_hash_num_elements(&BG(putenv_ht));
    persistent_ticks=BG(user_tick_functions);
    persistent_default_context=FG(default_context);
    persistent_stream_wrappers=FG(stream_wrappers);
    static const char *db[]={"pdo","pdostatement","mysqli","mysqli_stmt","mysqli_result","pgsql\\connection","pgsql\\result","sqlite3","sqlite3stmt","sqlite3result"};
    for(size_t i=0;i<sizeof(db)/sizeof(db[0]);i++)
        persistent_db_classes[i]=zend_hash_str_find_ptr(EG(class_table),db[i],strlen(db[i]));
    if(EG(modified_ini_directives)){
        zend_ini_entry *entry;
        ZEND_HASH_MAP_FOREACH_PTR(EG(modified_ini_directives),entry){
            if(persistent_runtime_ini_count==PR_RUNTIME_INI_MAX)return 0;
            persistent_runtime_ini[persistent_runtime_ini_count++]=(pr_runtime_ini){entry,entry->value?zend_string_copy(entry->value):NULL};
        }ZEND_HASH_FOREACH_END();
    }
    return 1;
}
// A generation may intentionally retain read-only bootstrap globals.
// Keep a bounded shallow baseline, not a copy of the entire object graph.
// PHP arrays are copy-on-write: retaining their original value detects
// top-level array writes without deep-copying a large route catalog.
// Object internals and nested references are NOT frozen by this guard.
#ifdef SAKER_FIXED32
static __thread struct { HashTable *persistent_global_baseline; } pr_warm_storage_29[PR_WARM_WORLD_COUNT];
#define persistent_global_baseline (pr_warm_storage_29[pr_warm_owner].persistent_global_baseline)
#else
static __thread HashTable *persistent_global_baseline;
#endif
static zval *pr_global_value(zval *value){
    if(Z_TYPE_P(value)==IS_INDIRECT)value=Z_INDIRECT_P(value);
    ZVAL_DEREF(value);
    return value;
}
static int pr_global_snapshot(void){
    if(persistent_global_baseline)return 0;
    if(zend_hash_num_elements(&EG(symbol_table))>4096)return 0;
    ALLOC_HASHTABLE(persistent_global_baseline);
    zend_hash_init(persistent_global_baseline,zend_hash_num_elements(&EG(symbol_table)),NULL,ZVAL_PTR_DTOR,0);
    zend_ulong index;zend_string *key;zval *value;
    ZEND_HASH_FOREACH_KEY_VAL(&EG(symbol_table),index,key,value){
        value=pr_global_value(value);
        if(Z_TYPE_P(value)==IS_UNDEF)continue;
        zval copy;ZVAL_COPY(&copy,value);
        zval *added=key?zend_hash_add_new(persistent_global_baseline,key,&copy):
            zend_hash_index_add_new(persistent_global_baseline,index,&copy);
        if(!added){zval_ptr_dtor(&copy);return 0;}
    }ZEND_HASH_FOREACH_END();
    return !EG(exception);
}
static int pr_global_value_same(zval *a,zval *b){
    if(Z_TYPE_P(a)!=Z_TYPE_P(b))return 0;
    switch(Z_TYPE_P(a)){
        case IS_UNDEF:case IS_NULL:case IS_FALSE:case IS_TRUE:return 1;
        case IS_LONG:return Z_LVAL_P(a)==Z_LVAL_P(b);
        case IS_DOUBLE:return Z_DVAL_P(a)==Z_DVAL_P(b);
        case IS_STRING:return zend_string_equals(Z_STR_P(a),Z_STR_P(b));
        case IS_ARRAY:return Z_ARRVAL_P(a)==Z_ARRVAL_P(b);
        case IS_OBJECT:return Z_OBJ_P(a)==Z_OBJ_P(b);
        case IS_RESOURCE:return Z_RES_P(a)==Z_RES_P(b);
        default:return 0;
    }
}
static int pr_global_matches(void){
    if(!persistent_global_baseline)return 0;
    uint32_t seen=0;
    zend_ulong index;zend_string *key;zval *value;
    ZEND_HASH_FOREACH_KEY_VAL(&EG(symbol_table),index,key,value){
        value=pr_global_value(value);
        if(Z_TYPE_P(value)==IS_UNDEF)continue;
        zval *before=key?zend_hash_find(persistent_global_baseline,key):
            zend_hash_index_find(persistent_global_baseline,index);
        if(!before||!pr_global_value_same(before,value))return 0;
        seen++;
    }ZEND_HASH_FOREACH_END();
    return seen==zend_hash_num_elements(persistent_global_baseline);
}
// Observe standard PHP objects alive at the end of bootstrap. The object
// store includes objects held in a container, array or closure capture,
// not just direct global variables. Never call custom property handlers,
// serialize objects, clone application services or invoke magic methods.
// The baseline owns references. Only ordinary direct scalar/plain array
// slots are eligible for the bounded, non-callback restore below.
#define PR_BOOT_OBJECT_MAX 8192
#define PR_BOOT_PROPERTY_MAX 65536
typedef struct {zend_object *obj;uint32_t slots;zval *values;bool *direct;bool lazy;bool dynamic_aliased;bool dirty;HashTable *dynamic;const void *reflection_scope,*reflection_property;HashTable *weakmap_entries;zend_string *enum_case_name;zval enum_case_value;} pr_boot_object;
#ifdef SAKER_FIXED32
extern bool saker_reflection_property_metadata(zend_object *,const void **,const void **);
#endif
static bool pr_reflection_metadata(zend_object *obj,const void **scope,const void **property){
#ifdef SAKER_FIXED32
    if(pr_warm_owner)return saker_reflection_property_metadata(obj,scope,property);
#endif
    return false;
}
static bool pr_reflection_metadata_valid(zend_object *obj){
    const void *scope=NULL,*property=NULL;
    return pr_reflection_metadata(obj,&scope,&property);
}
// Audit only the exact internal WeakMap implementation. Its DEBUG property
// handler returns a fresh array of [key object, value] pairs without user
// callbacks. Bound the number of entries; no arbitrary object introspection.
static bool pr_weakmap_type(zend_object *obj){
#ifdef SAKER_FIXED32
    if(!pr_warm_owner)return false;
    zend_class_entry *ce=zend_hash_str_find_ptr(EG(class_table),"weakmap",sizeof("weakmap")-1);
    return ce&&ce->type==ZEND_INTERNAL_CLASS&&obj->ce==ce&&
       obj->handlers==ce->default_object_handlers&&obj->handlers->count_elements&&
       obj->handlers->get_properties_for&&!obj->properties&&!obj->ce->default_properties_count&&
       !(GC_FLAGS(obj)&IS_OBJ_WEAKLY_REFERENCED);
#else
    return false;
#endif
}
static HashTable *pr_weakmap_view(zend_object *obj){
    if(!pr_weakmap_type(obj))return NULL;
    zend_long count=-1;
    if(obj->handlers->count_elements(obj,&count)!=SUCCESS||count<0||count>256)return NULL;
    return obj->handlers->get_properties_for(obj,ZEND_PROP_PURPOSE_DEBUG);
}
#ifdef SAKER_FIXED32
static __thread struct { pr_boot_object *persistent_objects; } pr_warm_storage_30[PR_WARM_WORLD_COUNT];
#define persistent_objects (pr_warm_storage_30[pr_warm_owner].persistent_objects)
#else
static __thread pr_boot_object *persistent_objects;
#endif
#ifdef SAKER_FIXED32
static __thread struct { uint32_t persistent_objects_count; } pr_warm_storage_31[PR_WARM_WORLD_COUNT];
#define persistent_objects_count (pr_warm_storage_31[pr_warm_owner].persistent_objects_count)
#else
static __thread uint32_t persistent_objects_count;
#endif
#ifdef SAKER_FIXED32
static __thread struct { HashTable *persistent_object_ids; } pr_warm_storage_32[PR_WARM_WORLD_COUNT];
#define persistent_object_ids (pr_warm_storage_32[pr_warm_owner].persistent_object_ids)
#else
static __thread HashTable *persistent_object_ids;
#endif
#ifdef SAKER_FIXED32
static __thread struct { HashTable *persistent_closures; } pr_warm_storage_33[PR_WARM_WORLD_COUNT];
#define persistent_closures (pr_warm_storage_33[pr_warm_owner].persistent_closures)
#else
static __thread HashTable *persistent_closures;
#endif
#ifdef SAKER_FIXED32
static __thread struct { bool persistent_opaque_bootstrap; } pr_warm_storage_34[PR_WARM_WORLD_COUNT];
#define persistent_opaque_bootstrap (pr_warm_storage_34[pr_warm_owner].persistent_opaque_bootstrap)
#else
static __thread bool persistent_opaque_bootstrap;
#endif
static bool pr_tracked_object(zend_object *obj){
    zend_ulong id=(zend_ulong)(uintptr_t)obj;
    return (persistent_object_ids&&zend_hash_index_exists(persistent_object_ids,id))||
           (persistent_closures&&zend_hash_index_exists(persistent_closures,id));
}
static bool pr_plain_object_layout(zend_object *obj){
    return obj->handlers==zend_get_std_object_handlers()&&
        (obj->ce->type==ZEND_USER_CLASS||obj->ce==zend_standard_class_def)&&
        !zend_object_is_lazy(obj);
}
// Only a materialized canonical singleton in its own class constant table
// is eligible. Never resolve constants or invoke user code during validation.
static zend_string *pr_boot_enum_case(zend_object *obj){
    zend_class_entry *ce=obj->ce;
    uint8_t backing=ce->enum_backing_type;
    if(!(ce->ce_flags&ZEND_ACC_ENUM)||
       (backing!=IS_UNDEF&&backing!=IS_LONG&&backing!=IS_STRING)||
       obj->handlers!=&zend_enum_object_handlers||
       ce->default_properties_count!=(backing==IS_UNDEF?1:2)||
       obj->properties||ce->destructor||zend_object_is_lazy(obj)||
       !(GC_FLAGS(obj)&GC_NOT_COLLECTABLE)||(GC_FLAGS(obj)&IS_OBJ_WEAKLY_REFERENCED))return NULL;
    zval *name=zend_enum_fetch_case_name(obj);
    if(Z_TYPE_P(name)!=IS_STRING||Z_PROP_FLAG_P(name)!=0)return NULL;
    if(backing!=IS_UNDEF){
        zval *value=zend_enum_fetch_case_value(obj);
        if(Z_TYPE_P(value)!=backing||Z_PROP_FLAG_P(value)!=0)return NULL;
    }
    zend_class_constant *entry=zend_hash_find_ptr(CE_CONSTANTS_TABLE(ce),Z_STR_P(name));
    if(!entry||entry->ce!=ce||!(ZEND_CLASS_CONST_FLAGS(entry)&ZEND_CLASS_CONST_IS_CASE)||
       Z_TYPE(entry->value)!=IS_OBJECT||Z_OBJ(entry->value)!=obj)return NULL;
    return Z_STR_P(name);
}
static bool pr_boot_enum_value_matches(zend_object *obj,const zval *before){
    if(obj->ce->enum_backing_type!=Z_TYPE_P(before))return false;
    if(Z_TYPE_P(before)==IS_UNDEF)return true;
    zval *value=zend_enum_fetch_case_value(obj);
    if(Z_TYPE_P(before)==IS_LONG)return Z_LVAL_P(before)==Z_LVAL_P(value);
    return zend_string_equals(Z_STR_P(before),Z_STR_P(value));
}
static void pr_object_release(void){
    persistent_opaque_bootstrap=false;
    if(persistent_object_ids){
        zend_hash_destroy(persistent_object_ids);FREE_HASHTABLE(persistent_object_ids);
        persistent_object_ids=NULL;
    }
    for(uint32_t i=0;i<persistent_objects_count;i++){
        pr_boot_object *p=&persistent_objects[i];
        for(uint32_t k=0;k<p->slots;k++)zval_ptr_dtor(&p->values[k]);
        if(p->values)efree(p->values);
        if(p->direct)efree(p->direct);
        if(p->dynamic){zend_hash_destroy(p->dynamic);FREE_HASHTABLE(p->dynamic);}
        if(p->weakmap_entries)zend_release_properties(p->weakmap_entries);
        if(p->enum_case_name){
            zend_string_release(p->enum_case_name);
            zval_ptr_dtor(&p->enum_case_value);
        }
        OBJ_RELEASE(p->obj);
    }
    if(persistent_objects)efree(persistent_objects);
    persistent_objects=NULL;persistent_objects_count=0;
}
static int pr_object_snapshot(void){
    zend_objects_store *store=&EG(objects_store);
    uint32_t count=0,properties=0;
    for(uint32_t i=1;i<store->top;i++){
        zend_object *obj=store->object_buckets[i];
        if(!obj||!IS_OBJ_VALID(obj)||(obj->handlers!=zend_get_std_object_handlers()&&!pr_reflection_metadata_valid(obj)&&!pr_weakmap_type(obj)&&!pr_boot_enum_case(obj)))continue;
        uint32_t slots=obj->ce->default_properties_count;
        uint32_t dynamic=obj->properties?zend_hash_num_elements(obj->properties):0;
        if(++count>PR_BOOT_OBJECT_MAX||slots>PR_BOOT_PROPERTY_MAX-properties)return 0;
        properties+=slots;
        if(dynamic>PR_BOOT_PROPERTY_MAX-properties)return 0;
        properties+=dynamic;
    }
    if(!count)return 1;
    persistent_objects=ecalloc(count,sizeof(pr_boot_object));
    ALLOC_HASHTABLE(persistent_object_ids);
    zend_hash_init(persistent_object_ids,count,NULL,NULL,0);
    for(uint32_t i=1;i<store->top;i++){
        zend_object *obj=store->object_buckets[i];
        if(!obj||!IS_OBJ_VALID(obj)||(obj->handlers!=zend_get_std_object_handlers()&&!pr_reflection_metadata_valid(obj)&&!pr_weakmap_type(obj)&&!pr_boot_enum_case(obj)))continue;
        pr_boot_object *p=&persistent_objects[persistent_objects_count++];
        p->obj=obj;GC_ADDREF(obj);
        zend_hash_index_add_ptr(persistent_object_ids,(zend_ulong)(uintptr_t)obj,obj);
        zend_string *enum_case=pr_boot_enum_case(obj);
        if(enum_case){
            p->enum_case_name=zend_string_copy(enum_case);
            ZVAL_UNDEF(&p->enum_case_value);
            if(obj->ce->enum_backing_type!=IS_UNDEF){
                zval *value=zend_enum_fetch_case_value(obj);
                if(Z_TYPE_P(value)==IS_LONG)ZVAL_LONG(&p->enum_case_value,Z_LVAL_P(value));
                else ZVAL_STR(&p->enum_case_value,zend_string_init(Z_STRVAL_P(value),Z_STRLEN_P(value),0));
            }
            continue;
        }
        if(pr_reflection_metadata(obj,&p->reflection_scope,&p->reflection_property))continue;
        if(pr_weakmap_type(obj)){
            p->weakmap_entries=pr_weakmap_view(obj);
            if(!p->weakmap_entries)return 0;
            continue;
        }
        p->slots=obj->ce->default_properties_count;
        p->lazy=zend_object_is_lazy(obj);
        if(p->slots){
            p->values=safe_emalloc(p->slots,sizeof(zval),0);
            p->direct=safe_emalloc(p->slots,sizeof(bool),0);
        }
        for(uint32_t k=0;k<p->slots;k++){
            zval *raw=OBJ_PROP_NUM(obj,k),*value=pr_global_value(raw);
            p->direct[k]=!p->lazy&&raw==value&&Z_PROP_FLAG_P(raw)==0;
            ZVAL_COPY(&p->values[k],value);
        }
        // Materialized declared properties are IS_INDIRECT entries into
        // the slots above. Only copy actual dynamic properties here.
        if(obj->properties){
            zend_string *key;zend_ulong index;zval *value;
            ZEND_HASH_FOREACH_KEY_VAL(obj->properties,index,key,value){
                if(Z_TYPE_P(value)==IS_INDIRECT)continue;
                if(!p->dynamic){
                    ALLOC_HASHTABLE(p->dynamic);
                    zend_hash_init(p->dynamic,8,NULL,ZVAL_PTR_DTOR,0);
                }
                if(Z_TYPE_P(value)==IS_REFERENCE)p->dynamic_aliased=true;
                value=pr_global_value(value);zval copy;ZVAL_COPY(&copy,value);
                zval *added=key?zend_hash_add_new(p->dynamic,key,&copy):zend_hash_index_add_new(p->dynamic,index,&copy);
                if(!added){zval_ptr_dtor(&copy);return 0;}
            }ZEND_HASH_FOREACH_END();
        }
    }
    return !EG(exception);
}
// Restore only scalars, plain arrays and references to pinned ordinary
// bootstrap objects. Their object identity is retained and their properties
// are separately checked. No new object, resource, PHP reference alias,
// custom handler, userland comparison, hook, clone or serialization.
// A new, unbound static user closure without captures or static locals
// can be destroyed normally while restoring a property or array slot.
// Do not extend this to fake closures, bound objects or captured values.
static bool pr_discardable_closure(zend_object *obj){
    if(obj->ce!=zend_ce_closure||obj->properties||obj->ce->destructor||
       (GC_FLAGS(obj)&IS_OBJ_WEAKLY_REFERENCED))return false;
    const zend_function *fn=zend_get_closure_method_def(obj);
    if(!fn||fn->type!=ZEND_USER_FUNCTION||
       !(fn->common.fn_flags&ZEND_ACC_STATIC)||
       !(fn->common.fn_flags&ZEND_ACC_CLOSURE)||
       (fn->common.fn_flags&ZEND_ACC_FAKE_CLOSURE)||
       fn->op_array.static_variables)return false;
    zval holder;ZVAL_OBJ(&holder,obj);
    return Z_TYPE_P(zend_get_closure_this_ptr(&holder))==IS_UNDEF;
}
static int pr_plain_restore_walk(zval *v,unsigned depth,size_t *budget,zend_object **ancestors,unsigned n){
    if(!*budget||depth>16)return 0;
    --*budget;
    switch(Z_TYPE_P(v)){
        case IS_NULL:case IS_FALSE:case IS_TRUE:
        case IS_LONG:case IS_DOUBLE:case IS_STRING:return 1;
        case IS_OBJECT:{
            zend_object *obj=Z_OBJ_P(v);
            if(pr_tracked_object(obj))return 1;
            if(pr_discardable_closure(obj))return 1;
            // Only ordinary callback-free objects are eligible. A repeated
            // ancestor is a cycle, not permission to manually free it.
            if(!pr_plain_object_layout(obj)||obj->ce->destructor||
               (GC_FLAGS(obj)&IS_OBJ_WEAKLY_REFERENCED))return 0;
            for(unsigned i=0;i<n;i++)if(ancestors[i]==obj)return 1;
            if(n>=17)return 0;
            ancestors[n++]=obj;
            for(uint32_t i=0;i<(uint32_t)obj->ce->default_properties_count;i++){
                zval *slot=OBJ_PROP_NUM(obj,i);
                if(Z_TYPE_P(slot)==IS_UNDEF)continue;
                if(!pr_plain_restore_walk(slot,depth+1,budget,ancestors,n))return 0;
            }
            if(obj->properties){
                zval *child;
                ZEND_HASH_FOREACH_VAL(obj->properties,child){
                    if(Z_TYPE_P(child)==IS_INDIRECT)continue;
                    if(!pr_plain_restore_walk(child,depth+1,budget,ancestors,n))return 0;
                }ZEND_HASH_FOREACH_END();
            }
            return 1;
        }
        case IS_ARRAY:{
            zval *child;
            ZEND_HASH_FOREACH_VAL(Z_ARRVAL_P(v),child){
                if(!pr_plain_restore_walk(child,depth+1,budget,ancestors,n))return 0;
            }ZEND_HASH_FOREACH_END();
            return 1;
        }
        default:return 0;
    }
}
static int pr_plain_restore_value(zval *v,unsigned depth,size_t *budget){
    zend_object *ancestors[17];
    return pr_plain_restore_walk(v,depth,budget,ancestors,0);
}
// Only baseline-tracked keys and values are permitted. Array values must
// have no reference aliases, and must still be the exact COW array.
static bool pr_weakmap_value_supported(zval *v,unsigned depth,size_t *budget){
    if(!v||!*budget||depth>16)return false;
    --*budget;
    switch(Z_TYPE_P(v)){
        case IS_NULL:case IS_FALSE:case IS_TRUE:case IS_LONG:case IS_DOUBLE:case IS_STRING:return true;
        case IS_OBJECT:return pr_tracked_object(Z_OBJ_P(v));
        case IS_ARRAY:{
            zval *child;
            ZEND_HASH_FOREACH_VAL(Z_ARRVAL_P(v),child){
                if(!pr_weakmap_value_supported(child,depth+1,budget))return false;
            }ZEND_HASH_FOREACH_END();
            return true;
        }
        default:return false;
    }
}
static bool pr_weakmap_compare(pr_boot_object *p){
    HashTable *now=pr_weakmap_view(p->obj),*before=p->weakmap_entries;
    if(!now)return false;
    bool ok=zend_hash_num_elements(now)==zend_hash_num_elements(before);
    size_t budget=4096;
    for(uint32_t i=0;ok&&i<zend_hash_num_elements(before);i++){
        zval *a=zend_hash_index_find(before,i),*b=zend_hash_index_find(now,i);
        if(!a||!b||Z_TYPE_P(a)!=IS_ARRAY||Z_TYPE_P(b)!=IS_ARRAY){ok=false;break;}
        zval *ak=zend_hash_str_find(Z_ARRVAL_P(a),"key",3),*bk=zend_hash_str_find(Z_ARRVAL_P(b),"key",3);
        zval *av=zend_hash_str_find(Z_ARRVAL_P(a),"value",5),*bv=zend_hash_str_find(Z_ARRVAL_P(b),"value",5);
        ok=ak&&bk&&Z_TYPE_P(ak)==IS_OBJECT&&Z_TYPE_P(bk)==IS_OBJECT&&
           Z_OBJ_P(ak)==Z_OBJ_P(bk)&&pr_tracked_object(Z_OBJ_P(ak))&&av&&bv&&
           pr_weakmap_value_supported(av,0,&budget)&&pr_weakmap_value_supported(bv,0,&budget)&&
           pr_global_value_same(av,bv);
        if(!ok&&ak&&Z_TYPE_P(ak)==IS_OBJECT)
            fprintf(stderr,"SAKER_NATIVE_WEAKMAP_ENTRY_UNRESTORABLE key_class=%s value_type=%u\n",ZSTR_VAL(Z_OBJCE_P(ak)->name),av?(unsigned)Z_TYPE_P(av):0u);
    }
    if(!ok)fprintf(stderr,"SAKER_NATIVE_WEAKMAP_CHANGED before=%u current=%u\n",zend_hash_num_elements(before),zend_hash_num_elements(now));
    zend_release_properties(now);
    return ok;
}
static int pr_object_preflight(size_t *budget){
    // First preflight every object and property. Do not partly restore
    // an unsupported graph, then run its normal generation shutdown.
    int ok=1;unsigned logged=0;
    for(uint32_t i=0;i<persistent_objects_count;i++){
        pr_boot_object *p=&persistent_objects[i];zend_object *obj=p->obj;
        p->dirty=false;
        if(p->enum_case_name){
            zend_string *name=pr_boot_enum_case(obj);
            if(!name||!zend_string_equals(name,p->enum_case_name)||!pr_boot_enum_value_matches(obj,&p->enum_case_value)){
                fprintf(stderr,"SAKER_NATIVE_ENUM_BASELINE_CHANGED\n");ok=0;
            }
            continue;
        }
        if(p->weakmap_entries){
            if(!pr_weakmap_compare(p)){ok=0;}
            continue;
        }
        if(p->reflection_property){
            const void *scope=NULL,*property=NULL;
            if(!pr_reflection_metadata(obj,&scope,&property)||scope!=p->reflection_scope||property!=p->reflection_property){
                fprintf(stderr,"SAKER_NATIVE_REFLECTION_METADATA_CHANGED\n");ok=0;
            }
            continue;
        }
        if(obj->handlers!=zend_get_std_object_handlers()||
           obj->ce->default_properties_count!=p->slots||
           zend_object_is_lazy(obj)!=p->lazy){
            if(logged++<24)fprintf(stderr,"SAKER_NATIVE_OBJECT_LAYOUT_CHANGED class=%s lazy_before=%d lazy_current=%d\n",ZSTR_VAL(obj->ce->name),(int)p->lazy,(int)zend_object_is_lazy(obj));
            ok=0;continue;
        }
        for(uint32_t k=0;k<p->slots;k++){
            zval *raw=OBJ_PROP_NUM(obj,k),*current=pr_global_value(raw);
            if(p->direct[k]&&(raw!=current||Z_PROP_FLAG_P(raw)!=0)){
                zend_property_info *info=obj->ce->properties_info_table?obj->ce->properties_info_table[k]:NULL;
                const char *declaring=NULL,*property="unknown";size_t property_len=7;
                if(info)zend_unmangle_property_name_ex(info->name,&declaring,&property,&property_len);
                if(logged++<24)fprintf(stderr,"SAKER_NATIVE_OBJECT_SLOT_FLAGS class=%s slot=%u property=%.*s indirect=%d flags=%u\n",ZSTR_VAL(obj->ce->name),k,(int)property_len,property?property:"unknown",raw!=current,(unsigned)Z_PROP_FLAG_P(raw));
                ok=0;continue;
            }
            if(pr_global_value_same(&p->values[k],current))continue;
            p->dirty=true;
            if(!p->direct[k]||raw!=current||Z_PROP_FLAG_P(raw)!=0||
               !pr_plain_restore_value(&p->values[k],0,budget)||
               !pr_plain_restore_value(raw,0,budget)){
                // Type name only; no property values, credentials or IDs.
                zend_property_info *info=obj->ce->properties_info_table?obj->ce->properties_info_table[k]:NULL;
                const char *declaring=NULL,*property="unknown";size_t property_len=7;
                if(info)zend_unmangle_property_name_ex(info->name,&declaring,&property,&property_len);
                if(logged++<24)fprintf(stderr,"SAKER_NATIVE_OBJECT_UNRESTORABLE class=%s slot=%u property=%.*s before=%u current=%u\n",ZSTR_VAL(obj->ce->name),k,(int)property_len,property?property:"unknown",(unsigned)Z_TYPE(p->values[k]),(unsigned)Z_TYPE_P(current));
                ok=0;
                if(!*budget)return 0;
            }
        }
        // Preserve indirect declared-property entries. Only change
        // dynamic entries in an unshared, non-lazy standard object table.
        bool changed=false;
        if(p->dynamic_aliased){fprintf(stderr,"SAKER_NATIVE_OBJECT_DYNAMIC_ALIAS class=%s\n",ZSTR_VAL(obj->ce->name));return 0;}
        if(obj->properties){
            zend_string *key;zend_ulong index;zval *value;
            ZEND_HASH_FOREACH_KEY_VAL(obj->properties,index,key,value){
                if(Z_TYPE_P(value)==IS_INDIRECT)continue;
                if(Z_TYPE_P(value)==IS_REFERENCE)return 0;
                zval *before=p->dynamic?(key?zend_hash_find(p->dynamic,key):
                    zend_hash_index_find(p->dynamic,index)):NULL;
                if(before&&pr_global_value_same(before,value))continue;
                changed=true;
                if(!pr_plain_restore_value(value,0,budget)||
                   (before&&!pr_plain_restore_value(before,0,budget)))return 0;
            }ZEND_HASH_FOREACH_END();
        }
        if(p->dynamic){
            if(!obj->properties)return 0;
            zend_string *key;zend_ulong index;zval *before;
            ZEND_HASH_FOREACH_KEY_VAL(p->dynamic,index,key,before){
                zval *value=key?zend_hash_find(obj->properties,key):
                    zend_hash_index_find(obj->properties,index);
                if(value){
                    if(Z_TYPE_P(value)==IS_INDIRECT||Z_TYPE_P(value)==IS_REFERENCE)return 0;
                    continue;
                }
                changed=true;
                if(!pr_plain_restore_value(before,0,budget))return 0;
            }ZEND_HASH_FOREACH_END();
        }
        p->dirty|=changed;
        if(changed&&(p->lazy||!obj->properties||GC_REFCOUNT(obj->properties)!=1)){
            fprintf(stderr,"SAKER_NATIVE_OBJECT_DYNAMIC_TABLE class=%s\n",ZSTR_VAL(obj->ce->name));return 0;
        }
    }
    return ok;
}
static void pr_object_apply(void){
    // All changed direct slots passed the preflight. Pinned bootstrap
    // objects cannot reach zero references during this operation.
    for(uint32_t i=0;i<persistent_objects_count;i++){
        pr_boot_object *p=&persistent_objects[i];
        if(p->reflection_property||p->weakmap_entries||p->enum_case_name)continue;
#ifdef SAKER_FIXED32
        // Preflight still checks every property. Apply may skip a fully
        // unchanged object; no user callbacks run between the two phases.
        if(pr_warm_owner&&pr_opt_cache&&!p->dirty)continue;
#endif
        for(uint32_t k=0;k<p->slots;k++){
            zval *raw=OBJ_PROP_NUM(p->obj,k);
            if(pr_global_value_same(&p->values[k],pr_global_value(raw)))continue;
            zval_ptr_dtor(raw);
            ZVAL_COPY(raw,&p->values[k]);
            Z_PROP_FLAG_P(raw)=0;
        }
        HashTable *table=p->obj->properties;
        if(!table)continue;
        // Delete newly added dynamic entries first, then restore changed
        // and deleted originals in a separate pass. No magic methods.
        zend_string *key;zend_ulong index;zval *value;
        ZEND_HASH_FOREACH_KEY_VAL(table,index,key,value){
            if(Z_TYPE_P(value)==IS_INDIRECT)continue;
            zval *before=p->dynamic?(key?zend_hash_find(p->dynamic,key):
                zend_hash_index_find(p->dynamic,index)):NULL;
            if(before)continue;
            if(key)zend_hash_del(table,key);else zend_hash_index_del(table,index);
        }ZEND_HASH_FOREACH_END();
        if(p->dynamic){
            zval *before;
            ZEND_HASH_FOREACH_KEY_VAL(p->dynamic,index,key,before){
                value=key?zend_hash_find(table,key):zend_hash_index_find(table,index);
                if(value&&pr_global_value_same(before,value))continue;
                zval copy;ZVAL_COPY(&copy,before);
                if(key)zend_hash_update(table,key,&copy);
                else zend_hash_index_update(table,index,&copy);
            }ZEND_HASH_FOREACH_END();
        }
    }
}
// Track class statics without eagerly initializing classes. A newly
// materialized static table has no baseline; recycle rather than guess
// defaults, especially for inherited statics and dynamic class loading.
typedef struct {zend_class_entry *ce;uint32_t count;zval *table;zval *values;bool *direct;} pr_boot_static;
#ifdef SAKER_FIXED32
static __thread struct { HashTable *persistent_class_statics; } pr_warm_storage_35[PR_WARM_WORLD_COUNT];
#define persistent_class_statics (pr_warm_storage_35[pr_warm_owner].persistent_class_statics)
#else
static __thread HashTable *persistent_class_statics;
#endif
static void pr_static_entry_dtor(zval *entry){
    pr_boot_static *p=Z_PTR_P(entry);
    if(p->values){
        for(uint32_t i=0;i<p->count;i++)zval_ptr_dtor(&p->values[i]);
        efree(p->values);efree(p->direct);
    }
    efree(p);
}
static void pr_static_release(void){
    if(persistent_class_statics){
        zend_hash_destroy(persistent_class_statics);FREE_HASHTABLE(persistent_class_statics);
        persistent_class_statics=NULL;
    }
}
static int pr_static_snapshot(void){
    ALLOC_HASHTABLE(persistent_class_statics);
    zend_hash_init(persistent_class_statics,32,NULL,pr_static_entry_dtor,0);
    size_t budget=65536;
    zend_class_entry *ce;
    ZEND_HASH_FOREACH_PTR(EG(class_table),ce){
        if(ce->type!=ZEND_USER_CLASS||ce->default_static_members_count<=0||!(ce->ce_flags&ZEND_ACC_LINKED))continue;
        zend_ulong key=(zend_ulong)(uintptr_t)ce;
        if(zend_hash_index_exists(persistent_class_statics,key))continue;
        zval *table=CE_STATIC_MEMBERS(ce);
        if(!table)continue;
        uint32_t count=ce->default_static_members_count;
        if(count>budget||zend_hash_num_elements(persistent_class_statics)>=8192)return 0;
        budget-=count;
        pr_boot_static *p=ecalloc(1,sizeof(*p));p->ce=ce;p->count=count;p->table=table;
        p->values=safe_emalloc(count,sizeof(zval),0);
        p->direct=safe_emalloc(count,sizeof(bool),0);
        for(uint32_t i=0;i<count;i++){
            zval *raw=&table[i],*v=pr_global_value(raw);
            p->direct[i]=raw==v;
            ZVAL_COPY(&p->values[i],v);
        }
        zend_hash_index_add_ptr(persistent_class_statics,key,p);
    }ZEND_HASH_FOREACH_END();
    return !EG(exception);
}
// A first-use static table has the same owning world and Zend-defined
// defaults. Restore only direct, non-reference values with safe destruction;
// inherited entries remain indirect and are restored through their owner.
// No table reallocation, arbitrary alias traversal, or extension statics.
static bool pr_late_static_enabled(void){
#ifdef SAKER_FIXED32
    return pr_warm_owner!=0;
#else
    return false;
#endif
}
static bool pr_static_inherited_slot(zend_class_entry *ce,uint32_t i,zval *raw){
    if(!pr_late_static_enabled()||Z_TYPE_P(raw)!=IS_INDIRECT||
       Z_TYPE(ce->default_static_members_table[i])!=IS_INDIRECT)return false;
    zend_class_entry *owner=ce;
    // Match Zend's class_init_statics: every inherited slot points to the
    // same direct slot in an ancestor, which is independently preflighted.
    for(unsigned depth=0;depth<64;depth++){
        owner=owner->parent;
        if(!owner||owner->type!=ZEND_USER_CLASS||!(owner->ce_flags&ZEND_ACC_LINKED)||
           i>=(uint32_t)owner->default_static_members_count||!CE_STATIC_MEMBERS(owner))return false;
        zval *slot=&CE_STATIC_MEMBERS(owner)[i];
        if(Z_TYPE_P(slot)==IS_INDIRECT){
            if(Z_TYPE(owner->default_static_members_table[i])!=IS_INDIRECT||
               Z_INDIRECT_P(slot)!=Z_INDIRECT_P(raw))return false;
            continue;
        }
        return slot==Z_INDIRECT_P(raw)&&Z_TYPE_P(slot)!=IS_REFERENCE&&
               Z_TYPE(owner->default_static_members_table[i])!=IS_INDIRECT;
    }
    return false;
}
static bool pr_static_default_plain(zval *v,unsigned depth,size_t *budget){
    if(!*budget||depth>16)return false;
    --*budget;
    switch(Z_TYPE_P(v)){
        case IS_NULL:case IS_FALSE:case IS_TRUE:case IS_LONG:case IS_DOUBLE:case IS_STRING:return true;
        case IS_ARRAY:{
            zval *child;
            ZEND_HASH_FOREACH_VAL(Z_ARRVAL_P(v),child){
                if(!pr_static_default_plain(child,depth+1,budget))return false;
            }ZEND_HASH_FOREACH_END();
            return true;
        }
        default:return false;
    }
}
typedef struct { zval *target,*before; bool late; } pr_static_write;
typedef struct { pr_static_write *items; uint32_t count,capacity; bool fallback; } pr_static_write_plan;
static bool pr_restore_plan_enabled(void){
#ifdef SAKER_FIXED32
    return pr_warm_owner&&pr_opt_restore_plan;
#else
    return false;
#endif
}
static void pr_static_write_add(pr_static_write_plan *plan,zval *target,zval *before,bool late){
    if(!plan||plan->fallback)return;
    if(plan->count>=8192){plan->fallback=true;return;}
    if(plan->count==plan->capacity){
        uint32_t next=plan->capacity?plan->capacity*2:16;
        plan->items=plan->items?erealloc(plan->items,next*sizeof(pr_static_write)):emalloc(next*sizeof(pr_static_write));
        plan->capacity=next;
    }
    plan->items[plan->count++]=(pr_static_write){target,before,late};
}
static int pr_static_preflight(size_t *budget,pr_static_write_plan *writes){
    if(!persistent_class_statics)return 0;
    int ok=1;unsigned logged=0;
    zend_class_entry *ce;
    ZEND_HASH_FOREACH_PTR(EG(class_table),ce){
        if(ce->type!=ZEND_USER_CLASS||ce->default_static_members_count<=0||!(ce->ce_flags&ZEND_ACC_LINKED))continue;
        zval *table=CE_STATIC_MEMBERS(ce);
        if(!table)continue;
        pr_boot_static *p=zend_hash_index_find_ptr(persistent_class_statics,(zend_ulong)(uintptr_t)ce);
        uint32_t count=ce->default_static_members_count;
        if((p&&(p->table!=table||p->count!=count))||
           (!p&&(!pr_late_static_enabled()||!(ce->ce_flags&ZEND_ACC_CONSTANTS_UPDATED)))){
            if(logged++<40)fprintf(stderr,"SAKER_NATIVE_STATIC_BASELINE_MISSING class=%s\n",ZSTR_VAL(ce->name));
            ok=0;continue;
        }
        for(uint32_t i=0;i<count;i++){
            zval *raw=&table[i];
            if(pr_static_inherited_slot(ce,i,raw)&&(!p||!p->direct[i]))continue;
            zval *v=pr_global_value(raw);
            zval *before=p?&p->values[i]:&ce->default_static_members_table[i];
            bool supported=true;
            if(p){
                if(p->direct[i]&&raw!=v)supported=false;
                else if(!pr_global_value_same(before,v))
                    supported=p->direct[i]&&raw==v&&
                        pr_plain_restore_value(before,0,budget)&&pr_plain_restore_value(raw,0,budget);
            }else{
                // A new table must contain only direct slots or validated
                // inherited aliases. Even unchanged unsupported defaults fail.
                supported=raw==v&&Z_TYPE_P(before)!=IS_INDIRECT&&
                    (Z_TYPE_P(before)==IS_UNDEF||pr_static_default_plain(before,0,budget))&&
                    (pr_global_value_same(before,v)||
                     (Z_TYPE_P(before)!=IS_UNDEF&&pr_plain_restore_value(raw,0,budget)));
            }
            if(supported&&writes){
                // Only direct validated slots. Inherited aliases are audited
                // through their owner; any ambiguous case uses old apply.
                if(raw!=v||Z_TYPE_P(raw)==IS_INDIRECT)writes->fallback=true;
                else if(!pr_global_value_same(before,v))pr_static_write_add(writes,raw,before,!p);
            }
            if(!supported){
                if(logged++<40)fprintf(stderr,"SAKER_NATIVE_STATIC_UNRESTORABLE class=%s slot=%u late=%d before=%u current=%u\n",ZSTR_VAL(ce->name),i,p?0:1,(unsigned)Z_TYPE_P(before),(unsigned)Z_TYPE_P(v));
                ok=0;
            }
            if(!*budget)return 0;
        }
    }ZEND_HASH_FOREACH_END();
    return ok;
}
static void pr_static_apply(pr_static_write_plan *writes){
    if(writes&&!writes->fallback){
        // Preflight audited all slots. Object restore and these writes run
        // with GC disabled and only callback-free value destruction allowed.
        // A duplicate class alias may name the same slot; recheck equality.
        for(uint32_t i=0;i<writes->count;i++){
            pr_static_write *w=&writes->items[i];
            if(pr_global_value_same(w->before,w->target))continue;
            zval_ptr_dtor(w->target);
            if(w->late){ZVAL_COPY_OR_DUP(w->target,w->before);}
            else{ZVAL_COPY(w->target,w->before);}
        }
        return;
    }
    pr_boot_static *p;
    ZEND_HASH_FOREACH_PTR(persistent_class_statics,p){
        for(uint32_t i=0;i<p->count;i++){
            zval *raw=&p->table[i];
            if(pr_static_inherited_slot(p->ce,i,raw))continue;
            if(pr_global_value_same(&p->values[i],pr_global_value(raw)))continue;
            zval_ptr_dtor(raw);ZVAL_COPY(raw,&p->values[i]);
        }
    }ZEND_HASH_FOREACH_END();
    if(!pr_late_static_enabled())return;
    zend_class_entry *ce;
    ZEND_HASH_FOREACH_PTR(EG(class_table),ce){
        if(ce->type!=ZEND_USER_CLASS||ce->default_static_members_count<=0||!(ce->ce_flags&ZEND_ACC_LINKED))continue;
        zval *table=CE_STATIC_MEMBERS(ce);
        if(!table||zend_hash_index_exists(persistent_class_statics,(zend_ulong)(uintptr_t)ce))continue;
        for(uint32_t i=0;i<(uint32_t)ce->default_static_members_count;i++){
            zval *raw=&table[i],*before=&ce->default_static_members_table[i];
            if(Z_TYPE_P(raw)==IS_INDIRECT||pr_global_value_same(before,raw))continue;
            // Match zend_class_init_statics: persistent refcounted defaults
            // must be duplicated into the owning request allocator.
            zval_ptr_dtor(raw);ZVAL_COPY_OR_DUP(raw,before);
        }
    }ZEND_HASH_FOREACH_END();
}
// Function and method statics use Zend's own reference cells. The VM
// normally leaves exactly one owning reference in the runtime table after
// a call returns. An escaped alias or typed reference is not restorable.
// Preserve the runtime hash table and bucket offsets used by compiled
// opcodes, including shared inherited method tables and fake closures.
typedef struct {HashTable *table;HashTable *values;HashTable *refs;} pr_function_static;
typedef struct {zval owner;uint32_t count;} pr_static_ref;
#ifdef SAKER_FIXED32
static __thread struct { HashTable *persistent_static_refs; } pr_warm_storage_36[PR_WARM_WORLD_COUNT];
#define persistent_static_refs (pr_warm_storage_36[pr_warm_owner].persistent_static_refs)
#else
static __thread HashTable *persistent_static_refs;
#endif
#ifdef SAKER_FIXED32
static __thread struct { HashTable *persistent_function_statics; } pr_warm_storage_37[PR_WARM_WORLD_COUNT];
#define persistent_function_statics (pr_warm_storage_37[pr_warm_owner].persistent_function_statics)
#else
static __thread HashTable *persistent_function_statics;
#endif
static void pr_function_static_dtor(zval *entry){
    pr_function_static *p=Z_PTR_P(entry);
    if(p->values){zend_hash_destroy(p->values);FREE_HASHTABLE(p->values);}
    if(p->refs){zend_hash_destroy(p->refs);FREE_HASHTABLE(p->refs);}
    efree(p);
}
static void pr_static_ref_dtor(zval *entry){
    pr_static_ref *p=Z_PTR_P(entry);zval_ptr_dtor(&p->owner);efree(p);
}
static void pr_closure_dtor(zval *entry){OBJ_RELEASE((zend_object *)Z_PTR_P(entry));}
#ifdef SAKER_FIXED32
typedef struct {
    const void *data;
    uint32_t used,count,n;
    zend_function *functions[];
} pr_immutable_method_plan;
static __thread HashTable *pr_immutable_method_plans[PR_WARM_WORLD_COUNT];
#define pr_method_plans (pr_immutable_method_plans[pr_warm_owner])
static void pr_method_plan_dtor(zval *v){pefree(Z_PTR_P(v),1);}
#endif
static void pr_function_static_release(void){
#ifdef SAKER_FIXED32
    if(pr_method_plans){
        zend_hash_destroy(pr_method_plans);pefree(pr_method_plans,1);
        pr_method_plans=NULL;
    }
#endif
    if(persistent_function_statics){
        zend_hash_destroy(persistent_function_statics);FREE_HASHTABLE(persistent_function_statics);
        persistent_function_statics=NULL;
    }
    if(persistent_static_refs){
        zend_hash_destroy(persistent_static_refs);FREE_HASHTABLE(persistent_static_refs);
        persistent_static_refs=NULL;
    }
    if(persistent_closures){
        zend_hash_destroy(persistent_closures);FREE_HASHTABLE(persistent_closures);
        persistent_closures=NULL;
    }
}
static HashTable *pr_function_runtime_table(zend_function *fn){
    if(fn->type!=ZEND_USER_FUNCTION||!fn->op_array.static_variables||
       !ZEND_MAP_PTR(fn->op_array.static_variables_ptr))return NULL;
    return ZEND_MAP_PTR_GET(fn->op_array.static_variables_ptr);
}
static bool pr_static_unique_ref(zval *v){
    return Z_TYPE_P(v)==IS_REFERENCE&&GC_REFCOUNT(Z_REF_P(v))==1&&
        !ZEND_REF_HAS_TYPE_SOURCES(Z_REF_P(v));
}
static int pr_function_snapshot_one(zend_function *fn,size_t *budget){
    HashTable *table=pr_function_runtime_table(fn);
    if(!table)return 1;
    zend_ulong id=(zend_ulong)(uintptr_t)table;
    if(zend_hash_index_exists(persistent_function_statics,id))return 1;
    uint32_t count=zend_hash_num_elements(table);
    if(count>*budget||zend_hash_num_elements(persistent_function_statics)>=8192)return 0;
    *budget-=count;
    pr_function_static *p=ecalloc(1,sizeof(*p));p->table=table;
    ALLOC_HASHTABLE(p->values);zend_hash_init(p->values,count,NULL,ZVAL_PTR_DTOR,0);
    zend_string *key;zval *raw;
    ZEND_HASH_FOREACH_STR_KEY_VAL(table,key,raw){
        if(!key||Z_TYPE_P(raw)==IS_INDIRECT){
            zval entry;ZVAL_PTR(&entry,p);pr_function_static_dtor(&entry);return 0;
        }
        if(Z_TYPE_P(raw)==IS_REFERENCE){
            zend_reference *r=Z_REF_P(raw);
            if(!p->refs){
                ALLOC_HASHTABLE(p->refs);zend_hash_init(p->refs,8,NULL,NULL,0);
            }
            zend_hash_add_ptr(p->refs,key,r);
            zend_ulong refid=(zend_ulong)(uintptr_t)r;
            if(!zend_hash_index_exists(persistent_static_refs,refid)){
                pr_static_ref *record=emalloc(sizeof(*record));
                ZVAL_COPY(&record->owner,raw);
                record->count=GC_REFCOUNT(r);
                zend_hash_index_add_ptr(persistent_static_refs,refid,record);
            }
        }
        zval copy;ZVAL_COPY(&copy,pr_global_value(raw));
        zend_hash_add_new(p->values,key,&copy);
    }ZEND_HASH_FOREACH_END();
    zend_hash_index_add_ptr(persistent_function_statics,id,p);
    return 1;
}
static int pr_function_snapshot(void){
    ALLOC_HASHTABLE(persistent_function_statics);
    zend_hash_init(persistent_function_statics,32,NULL,pr_function_static_dtor,0);
    ALLOC_HASHTABLE(persistent_static_refs);
    zend_hash_init(persistent_static_refs,32,NULL,pr_static_ref_dtor,0);
    ALLOC_HASHTABLE(persistent_closures);
    zend_hash_init(persistent_closures,32,NULL,pr_closure_dtor,0);
    size_t budget=65536;zend_function *fn;zend_class_entry *ce;
    ZEND_HASH_FOREACH_PTR(EG(function_table),fn){
        if(!pr_function_snapshot_one(fn,&budget))return 0;
    }ZEND_HASH_FOREACH_END();
    ZEND_HASH_FOREACH_PTR(EG(class_table),ce){
        if(ce->type!=ZEND_USER_CLASS)continue;
        ZEND_HASH_FOREACH_PTR(&ce->function_table,fn){
            if(!pr_function_snapshot_one(fn,&budget))return 0;
        }ZEND_HASH_FOREACH_END();
    }ZEND_HASH_FOREACH_END();
    zend_objects_store *store=&EG(objects_store);
    for(uint32_t i=1;i<store->top;i++){
        zend_object *obj=store->object_buckets[i];
        if(!obj||!IS_OBJ_VALID(obj)||obj->ce!=zend_ce_closure)continue;
        if(zend_hash_num_elements(persistent_closures)>=8192)return 0;
        GC_ADDREF(obj);
        zend_hash_index_add_ptr(persistent_closures,(zend_ulong)(uintptr_t)obj,obj);
        // Fake closures may share named-function runtime tables; dedupe
        // by table identity, never rewrite the compiled op_array.
        fn=(zend_function *)zend_get_closure_method_def(obj);
        if(!pr_function_snapshot_one(fn,&budget))return 0;
    }
    return !EG(exception);
}
// Build a temporary table of unique runtime tables for this boundary.
// For a named function first used during a request, compiled static
// defaults provide the baseline. Never mutate the compiled table.
static int pr_function_plan_one(zend_function *fn,HashTable *plan,size_t *budget){
    HashTable *table=pr_function_runtime_table(fn);
    if(!table)return 1;
    zend_ulong id=(zend_ulong)(uintptr_t)table;
    if(zend_hash_index_exists(plan,id))return 1;
    pr_function_static *p=zend_hash_index_find_ptr(persistent_function_statics,id);
    HashTable *before=p?p->values:fn->op_array.static_variables;
    if(!before||before==table||zend_hash_num_elements(table)!=zend_hash_num_elements(before))return 0;
    zend_string *key;zval *raw;
    ZEND_HASH_FOREACH_STR_KEY_VAL(table,key,raw){
        zval *old=key?zend_hash_find(before,key):NULL;
        if(!old||Z_TYPE_P(old)==IS_REFERENCE||Z_TYPE_P(old)==IS_INDIRECT||
           Z_TYPE_P(raw)==IS_INDIRECT)return 0;
        zend_reference *original=p&&p->refs?zend_hash_find_ptr(p->refs,key):NULL;
        if(original){
            pr_static_ref *record=zend_hash_index_find_ptr(persistent_static_refs,(zend_ulong)(uintptr_t)original);
            if(!record||Z_TYPE_P(raw)!=IS_REFERENCE||Z_REF_P(raw)!=original||
               GC_REFCOUNT(original)!=record->count)return 0;
            // Shared untyped scalar cells may be restored in place when
            // their identity and owning reference count are unchanged.
            // Other shared/typed reference mutations require recycle.
            if(ZEND_REF_HAS_TYPE_SOURCES(original)||
               record->count>2){
                zval *current=pr_global_value(raw);
                if(!pr_global_value_same(old,current)){
                    if(ZEND_REF_HAS_TYPE_SOURCES(original)||
                       Z_TYPE_P(old)>IS_STRING||Z_TYPE_P(current)>IS_STRING||
                       Z_TYPE_P(old)==IS_UNDEF||Z_TYPE_P(current)==IS_UNDEF)return 0;
                }
            }
        }else if(Z_TYPE_P(raw)==IS_REFERENCE&&!pr_static_unique_ref(raw))return 0;
        zval *current=pr_global_value(raw);
        // First-use dynamic static initializers must return to their
        // original unbound NULL slot even if the resulting value is NULL.
        if(!p||(!original&&Z_TYPE_P(raw)==IS_REFERENCE)||!pr_global_value_same(old,current)){
            if(!pr_plain_restore_value(old,0,budget)||!pr_plain_restore_value(current,0,budget))return 0;
        }
    }ZEND_HASH_FOREACH_END();
    if(zend_hash_num_elements(plan)>=8192)return 0;
    // Store fn rather than a pointer to a transient stack entry.
    zend_hash_index_add_ptr(plan,id,fn);
    return 1;
}
#ifdef SAKER_FIXED32
// Only immutable, linked OPcache classes are eligible. Cache metadata
// candidates, never runtime static tables or their values. New/mutable
// classes still go through the full original scan on every boundary.
// Per-world lifetime; never retain Zend pointers across generations.
static pr_immutable_method_plan *pr_method_candidates(zend_class_entry *ce){
    if(!pr_warm_owner||!pr_opt_cache||
       !(ce->ce_flags&ZEND_ACC_IMMUTABLE)||!(ce->ce_flags&ZEND_ACC_LINKED))return NULL;
    HashTable *table=&ce->function_table;
    if(!pr_method_plans){
        /* TLS survives the differential Zend heap rollback. Allocate the
         * immutable metadata index outside that rollback domain; no request
         * values or mutable class pointers are retained. Generation teardown
         * owns and destroys the entire index. */
        pr_method_plans=pemalloc(sizeof(HashTable),1);
        zend_hash_init(pr_method_plans,32,NULL,pr_method_plan_dtor,1);
    }
    zend_ulong id=(zend_ulong)(uintptr_t)ce;
    pr_immutable_method_plan *p=zend_hash_index_find_ptr(pr_method_plans,id);
    if(p&&p->data==table->arData&&p->used==table->nNumUsed&&p->count==table->nNumOfElements)return p;
    if(p)zend_hash_index_del(pr_method_plans,id);
    if(table->nNumOfElements>8192||zend_hash_num_elements(pr_method_plans)>=8192)return NULL;
    uint32_t n=0;zend_function *fn;
    ZEND_HASH_FOREACH_PTR(table,fn){
        if(fn->type==ZEND_USER_FUNCTION&&fn->op_array.static_variables)n++;
    }ZEND_HASH_FOREACH_END();
    /* n is bounded by the already-checked immutable method table size. */
    p=pemalloc(sizeof(*p)+(size_t)n*sizeof(zend_function *),1);
    p->data=table->arData;p->used=table->nNumUsed;p->count=table->nNumOfElements;p->n=0;
    ZEND_HASH_FOREACH_PTR(table,fn){
        if(fn->type==ZEND_USER_FUNCTION&&fn->op_array.static_variables)p->functions[p->n++]=fn;
    }ZEND_HASH_FOREACH_END();
    zend_hash_index_add_ptr(pr_method_plans,id,p);
    return p;
}
#endif
static int pr_function_preflight(HashTable *plan,size_t *budget){
    zend_function *fn;zend_class_entry *ce;
    ZEND_HASH_FOREACH_PTR(EG(function_table),fn){
        if(!pr_function_plan_one(fn,plan,budget)){
            fprintf(stderr,"SAKER_NATIVE_FUNCTION_UNRESTORABLE name=%s\n",fn->common.function_name?ZSTR_VAL(fn->common.function_name):"unknown");return 0;
        }
    }ZEND_HASH_FOREACH_END();
    ZEND_HASH_FOREACH_PTR(EG(class_table),ce){
        if(ce->type!=ZEND_USER_CLASS)continue;
#ifdef SAKER_FIXED32
        pr_immutable_method_plan *methods=pr_method_candidates(ce);
        if(methods){
            for(uint32_t i=0;i<methods->n;i++){
                fn=methods->functions[i];
                if(!pr_function_plan_one(fn,plan,budget)){
                    fprintf(stderr,"SAKER_NATIVE_METHOD_UNRESTORABLE class=%s name=%s\n",ZSTR_VAL(ce->name),fn->common.function_name?ZSTR_VAL(fn->common.function_name):"unknown");return 0;
                }
            }
            continue;
        }
#endif
        ZEND_HASH_FOREACH_PTR(&ce->function_table,fn){
            if(!pr_function_plan_one(fn,plan,budget)){
                fprintf(stderr,"SAKER_NATIVE_METHOD_UNRESTORABLE class=%s name=%s\n",ZSTR_VAL(ce->name),fn->common.function_name?ZSTR_VAL(fn->common.function_name):"unknown");return 0;
            }
        }ZEND_HASH_FOREACH_END();
    }ZEND_HASH_FOREACH_END();
    zend_object *obj;
    ZEND_HASH_FOREACH_PTR(persistent_closures,obj){
        if(!pr_function_plan_one((zend_function *)zend_get_closure_method_def(obj),plan,budget)){
            fprintf(stderr,"SAKER_NATIVE_CLOSURE_UNRESTORABLE\n");return 0;
        }
    }ZEND_HASH_FOREACH_END();
    return 1;
}
static void pr_function_apply(HashTable *plan){
    zend_function *fn;
    ZEND_HASH_FOREACH_PTR(plan,fn){
        HashTable *table=pr_function_runtime_table(fn);
        pr_function_static *p=zend_hash_index_find_ptr(persistent_function_statics,(zend_ulong)(uintptr_t)table);
        HashTable *before=p?p->values:fn->op_array.static_variables;
        zend_string *key;zval *raw;
        ZEND_HASH_FOREACH_STR_KEY_VAL(table,key,raw){
            zval *old=zend_hash_find(before,key),*current=pr_global_value(raw);
            zend_reference *original=p&&p->refs?zend_hash_find_ptr(p->refs,key):NULL;
            if(p&&(original||Z_TYPE_P(raw)!=IS_REFERENCE)&&pr_global_value_same(old,current))continue;
            // Preserve original reference identity; a first-use static
            // must return to the original unbound slot.
            zval *target=original?current:raw;
            zval_ptr_dtor(target);ZVAL_COPY_OR_DUP(target,old);
        }ZEND_HASH_FOREACH_END();
    }ZEND_HASH_FOREACH_END();
}
// Opaque extension objects may hide mutable state even when their zval
// identity never changes. Treat such bootstrap objects as a recycle
// boundary, not as an immutable object just because its handle is stable.
static void pr_opaque_bootstrap_check(void){
    zend_objects_store *store=&EG(objects_store);
    persistent_opaque_bootstrap=false;
    for(uint32_t i=1;i<store->top;i++){
        zend_object *obj=store->object_buckets[i];
        if(!obj||!IS_OBJ_VALID(obj))continue;
        if(pr_tracked_object(obj)&&(obj->ce==zend_ce_closure||pr_reflection_metadata_valid(obj)||pr_weakmap_type(obj)||pr_boot_enum_case(obj)))continue;
        if(!pr_plain_object_layout(obj)||!pr_tracked_object(obj)){
            persistent_opaque_bootstrap=true;
            // List distinct blockers in one CI run, not just the first.
            bool seen=false;
            for(uint32_t j=1;j<i;j++){
                zend_object *previous=store->object_buckets[j];
                if(previous&&IS_OBJ_VALID(previous)&&previous->ce==obj->ce&&
                   (!pr_tracked_object(previous)||(!pr_plain_object_layout(previous)&&
                   previous->ce!=zend_ce_closure&&!pr_reflection_metadata_valid(previous)&&!pr_weakmap_type(previous)))){
                    seen=true;break;
                }
            }
            if(!seen)fprintf(stderr,"SAKER_NATIVE_OPAQUE_BOOTSTRAP class=%s\n",ZSTR_VAL(obj->ce->name));
        }
    }
}
// Experimental persistent Fiber boundary: never reuse a Zend generation
// with a Fiber object still reachable at the end of a logical request.
// This is not an independent Zend context or a cross-request scheduler.
static int pr_has_retained_fiber(void){
    if(pr_isekai_frames_live())return 1;
    zend_objects_store *store=&EG(objects_store);
    for(uint32_t i=1;i<store->top;i++){
        zend_object *obj=store->object_buckets[i];
        if(obj&&IS_OBJ_VALID(obj)&&obj->ce==zend_ce_fiber)return 1;
    }
    return 0;
}
// The embedded persistent teardown of a suspended Fiber produced
// zend_mm_heap corrupted in CI 49404792697. Never run Zend destructors
// or reuse this process in that case. This is containment, not recovery
// of an independently isolated World. Satellite restart is a supervisor
// responsibility; clients must not be transparently replayed.
static void pr_fiber_fail_closed(void){
    fprintf(stderr,"SAKER_FIBER_PROCESS_QUARANTINE reason=retained-fiber\n");
    fflush(stderr);
    _Exit(70);
}
// After restoration, new objects must actually have died, not merely
// disappeared from one tracked slot. Cycles are collected by Zend only
// in a deliberately narrow environment with no possible user destructors,
// weak refs, unknown GC handlers or live resources.
static int pr_verify_request_objects(void){
    zend_objects_store *store=&EG(objects_store);
    bool survivor=false,gc_safe=true;
    // The original GC-safety scan is only relevant if a survivor exists.
    // Membership must still be verified for every live object; no trust in
    // allocation counts, handles or user-level declarations.
    if(pr_restore_plan_enabled()){
        for(uint32_t i=1;i<store->top;i++){
            zend_object *obj=store->object_buckets[i];
            if(obj&&IS_OBJ_VALID(obj)&&!pr_tracked_object(obj)){survivor=true;break;}
        }
        if(!survivor)return 1;
    }
    for(uint32_t i=1;i<store->top;i++){
        zend_object *obj=store->object_buckets[i];
        if(!obj||!IS_OBJ_VALID(obj))continue;
        if(!pr_tracked_object(obj))survivor=true;
        if((!pr_plain_object_layout(obj)&&
            !(pr_tracked_object(obj)&&(obj->ce==zend_ce_closure||pr_reflection_metadata_valid(obj))))||
           obj->ce->destructor||(GC_FLAGS(obj)&IS_OBJ_WEAKLY_REFERENCED))gc_safe=false;
    }
    if(!survivor)return 1;
    zval *v;
    ZEND_HASH_FOREACH_VAL(&EG(regular_list),v){
        if(Z_TYPE_P(v)==IS_RESOURCE&&Z_RES_P(v)->type>=0){gc_safe=false;break;}
    }ZEND_HASH_FOREACH_END();
    if(!gc_safe||!gc_enabled()||gc_protected()){
        fprintf(stderr,"SAKER_NATIVE_SURVIVOR_GC_BLOCKED safe=%d enabled=%d protected=%d\n",(int)gc_safe,(int)gc_enabled(),(int)gc_protected());
        unsigned logged=0;
        for(uint32_t i=1;i<store->top&&logged<32;i++){
            zend_object *obj=store->object_buckets[i];
            if(!obj||!IS_OBJ_VALID(obj)||pr_tracked_object(obj))continue;
            fprintf(stderr,"SAKER_NATIVE_OBJECT_SURVIVOR class=%s refs=%u weak=%d destructor=%d\n",ZSTR_VAL(obj->ce->name),GC_REFCOUNT(obj),(int)((GC_FLAGS(obj)&IS_OBJ_WEAKLY_REFERENCED)!=0),(int)(obj->ce->destructor!=NULL));
            logged++;
        }
        return 0;
    }
    zend_gc_collect_cycles();
    if(EG(exception))return 0;
    for(uint32_t i=1;i<store->top;i++){
        zend_object *obj=store->object_buckets[i];
        if(!obj||!IS_OBJ_VALID(obj))continue;
        if(!pr_tracked_object(obj)){
            fprintf(stderr,"SAKER_NATIVE_OBJECT_SURVIVOR class=%s\n",ZSTR_VAL(obj->ce->name));
            return 0;
        }
    }
    return 1;
}
static int pr_boot_state_restore(void){
    size_t budget=65536;
    HashTable plan;zend_hash_init(&plan,16,NULL,NULL,0);
    pr_static_write_plan writes={0};
    pr_static_write_plan *selected=pr_restore_plan_enabled()?&writes:NULL;
    // All phases are read-only before apply. Report independent failures
    // even when another phase already requires recycling this world.
    pr_phase_stamp phase=pr_phase_begin();
    int objects_ok=pr_object_preflight(&budget);
    pr_phase_end(PR_PHASE_OBJECT_CHECK,phase);
    phase=pr_phase_begin();
    int statics_ok=budget&&!EG(exception)&&pr_static_preflight(&budget,selected);
    pr_phase_end(PR_PHASE_STATIC_CHECK,phase);
    phase=pr_phase_begin();
    int functions_ok=budget&&!EG(exception)&&pr_function_preflight(&plan,&budget);
    pr_phase_end(PR_PHASE_FUNCTION_CHECK,phase);
    int ok=!persistent_opaque_bootstrap&&objects_ok&&statics_ok&&functions_ok;
    if(!ok)fprintf(stderr,"SAKER_NATIVE_PREFLIGHT_SUMMARY opaque=%d objects=%d statics=%d functions=%d\n",(int)persistent_opaque_bootstrap,objects_ok,statics_ok,functions_ok);
    if(ok){
        bool gc_was_enabled=gc_enabled();
        gc_enable(false);
        phase=pr_phase_begin();pr_object_apply();pr_phase_end(PR_PHASE_OBJECT_APPLY,phase);
        phase=pr_phase_begin();pr_static_apply(selected);pr_phase_end(PR_PHASE_STATIC_APPLY,phase);
        phase=pr_phase_begin();pr_function_apply(&plan);pr_phase_end(PR_PHASE_FUNCTION_APPLY,phase);
        gc_enable(gc_was_enabled);
        if(EG(exception))fprintf(stderr,"SAKER_NATIVE_RESTORE_EXCEPTION\n");
        ok=!EG(exception)&&pr_phase_call(PR_PHASE_SURVIVORS,pr_verify_request_objects);
        phase=pr_phase_begin();
        for(uint32_t i=0;ok&&i<persistent_objects_count;i++)
            if(persistent_objects[i].weakmap_entries&&!pr_weakmap_compare(&persistent_objects[i]))ok=0;
        pr_phase_end(PR_PHASE_WEAKMAP,phase);
    }
    zend_hash_destroy(&plan);
    if(writes.items)efree(writes.items);
    return ok;
}
static void pr_shutdown_trace(const char *phase){
#ifdef SAKER_FIXED32
    if(pr_warm_owner&&getenv("SAKER_TRACE_WARM_SHUTDOWN")){
        fprintf(stderr,"ISEKAI_SHUTDOWN_TRACE owner=%u phase=%s\n",pr_warm_owner,phase);
        fflush(stderr);
    }
#endif
}
static void pr_runtime_release(void){
    pr_shutdown_trace("function-baselines");
    pr_function_static_release();
    pr_shutdown_trace("class-baselines");
    pr_static_release();
    pr_shutdown_trace("object-baselines");
    pr_object_release();
    pr_shutdown_trace("global-baselines");
    if(persistent_global_baseline){
        zend_hash_destroy(persistent_global_baseline);
        FREE_HASHTABLE(persistent_global_baseline);
        persistent_global_baseline=NULL;
    }
    for(size_t i=0;i<persistent_runtime_ini_count;i++)if(persistent_runtime_ini[i].value)zend_string_release(persistent_runtime_ini[i].value);
    persistent_runtime_ini_count=0;
    if(persistent_timezone){efree(persistent_timezone);persistent_timezone=NULL;}
    persistent_date_globals=NULL;
    pr_shutdown_trace("handler-baselines");
    zval_ptr_dtor(&persistent_error_handler);ZVAL_UNDEF(&persistent_error_handler);
    zval_ptr_dtor(&persistent_exception_handler);ZVAL_UNDEF(&persistent_exception_handler);
    memset(persistent_db_classes,0,sizeof(persistent_db_classes));
}
static int pr_runtime_restore_ini(void){
    // Copy names first: zend_restore_ini_entry removes modified entries.
    zend_string *restore[PR_RUNTIME_INI_MAX];size_t count=0;int ok=1;
    if(EG(modified_ini_directives)){
        zend_ini_entry *entry;
        ZEND_HASH_MAP_FOREACH_PTR(EG(modified_ini_directives),entry){
            bool baseline=false;
            for(size_t i=0;i<persistent_runtime_ini_count;i++)
                if(persistent_runtime_ini[i].entry==entry){baseline=true;break;}
            if(baseline)continue;
            if(!pr_ini_equal(entry->value,entry->orig_value)&&!pr_ini_safe_restore(entry->name)){
                fprintf(stderr,"SAKER_NATIVE_INI_UNRESTORABLE reason=unreviewed name=%s\n",ZSTR_VAL(entry->name));ok=0;break;
            }
            if(count==PR_RUNTIME_INI_MAX){ok=0;break;}
            restore[count++]=zend_string_copy(entry->name);
        }ZEND_HASH_FOREACH_END();
    }
    for(size_t i=0;i<count;i++){
        if(ok&&zend_restore_ini_entry(restore[i],ZEND_INI_STAGE_RUNTIME)!=SUCCESS){
            fprintf(stderr,"SAKER_NATIVE_INI_UNRESTORABLE reason=restore-failed name=%s\n",ZSTR_VAL(restore[i]));ok=0;
        }
        zend_string_release(restore[i]);
    }
    if(!ok||EG(exception))return 0;
    for(size_t i=0;i<persistent_runtime_ini_count;i++){
        pr_runtime_ini *p=&persistent_runtime_ini[i];
        if(pr_ini_equal(p->entry->value,p->value))continue;
        if(!p->value||!pr_ini_safe_restore(p->entry->name)||
           zend_alter_ini_entry(p->entry->name,p->value,ZEND_INI_USER,ZEND_INI_STAGE_RUNTIME)!=SUCCESS){
            fprintf(stderr,"SAKER_NATIVE_INI_UNRESTORABLE reason=baseline name=%s\n",ZSTR_VAL(p->entry->name));return 0;
        }
    }
    return !EG(exception);
}
static int pr_runtime_same_handler(zval *a,zval *b){
    if(Z_TYPE_P(a)!=Z_TYPE_P(b))return 0;
    if(Z_REFCOUNTED_P(a)&&Z_COUNTED_P(a)==Z_COUNTED_P(b))return 1;
#ifdef SAKER_FIXED32
    // PHP may rebuild a callable array while retaining exactly the same
    // receiver and method. Never compare arbitrary PHP values or invoke code.
    if(pr_warm_owner&&Z_TYPE_P(a)==IS_ARRAY&&
       zend_hash_num_elements(Z_ARRVAL_P(a))==2&&zend_hash_num_elements(Z_ARRVAL_P(b))==2){
        zval *ar=zend_hash_index_find(Z_ARRVAL_P(a),0),*br=zend_hash_index_find(Z_ARRVAL_P(b),0);
        zval *am=zend_hash_index_find(Z_ARRVAL_P(a),1),*bm=zend_hash_index_find(Z_ARRVAL_P(b),1);
        return ar&&br&&am&&bm&&Z_TYPE_P(ar)==IS_OBJECT&&Z_TYPE_P(br)==IS_OBJECT&&
            Z_OBJ_P(ar)==Z_OBJ_P(br)&&Z_TYPE_P(am)==IS_STRING&&Z_TYPE_P(bm)==IS_STRING&&
            zend_string_equals(Z_STR_P(am),Z_STR_P(bm));
    }
#endif
    return Z_TYPE_P(a)==IS_UNDEF||Z_TYPE_P(a)==IS_NULL||Z_TYPE_P(a)==IS_FALSE||Z_TYPE_P(a)==IS_TRUE;
}
static int pr_runtime_has_db_objects(void){
    // PDO statements and mysqli results can keep a logical lease alive.
    // Never preserve such objects solely because their physical socket is
    // pooled. Full Zend shutdown releases the logical handle/rolls back.
    zend_objects_store *store=&EG(objects_store);
    for(uint32_t i=1;i<store->top;i++){
        zend_object *obj=store->object_buckets[i];
        if(!obj||!IS_OBJ_VALID(obj))continue;
        for(zend_class_entry *ce=obj->ce;ce;ce=ce->parent){
            if(ce->type!=ZEND_INTERNAL_CLASS)continue;
            for(size_t k=0;k<sizeof(persistent_db_classes)/sizeof(persistent_db_classes[0]);k++)
                if(ce==persistent_db_classes[k])return 1;
        }
    }
    return 0;
}
static int pr_http_release_default_context(void){
    // file_get_contents()/fopen() lazily create the extension-owned
    // default stream context. Drop its ownership before the resource
    // floor check; any user-retained reference is still caught there.
    // A bootstrap context is not discarded here.
    if(FG(default_context)&&FG(default_context)!=persistent_default_context){
        php_stream_context *context=FG(default_context);
        FG(default_context)=NULL;
        if(zend_list_delete(context->res)!=SUCCESS)return 0;
    }
    return !EG(exception);
}
// Only undo a single handler registration over an empty bootstrap stack.
// Follow Zend restore_error_handler ownership transfer, but preflight the
// discarded callable graph before releasing it. Never invoke the handler.
static void pr_runtime_try_pop_error_handler(void){
    if(persistent_error_handler_depth!=0||persistent_error_handler_mask_depth!=0||Z_TYPE(persistent_error_handler)!=IS_UNDEF||
       zend_stack_count(&EG(user_error_handlers))!=1||
       zend_stack_count(&EG(user_error_handlers_error_reporting))!=1)return;
    zval *saved=zend_stack_top(&EG(user_error_handlers));
    if(!saved||Z_TYPE_P(saved)!=IS_UNDEF||
       zend_stack_int_top(&EG(user_error_handlers_error_reporting))!=persistent_error_handler_mask)return;
    size_t budget=65536;
    if(Z_TYPE(EG(user_error_handler))!=IS_UNDEF&&
       !pr_plain_restore_value(&EG(user_error_handler),0,&budget))return;
    zval discard;ZVAL_COPY_VALUE(&discard,&EG(user_error_handler));
    ZVAL_UNDEF(&EG(user_error_handler));
    bool gc_was_enabled=gc_enabled();
    gc_enable(false);
    zval_ptr_dtor(&discard);
    gc_enable(gc_was_enabled);
    EG(user_error_handler_error_reporting)=zend_stack_int_top(&EG(user_error_handlers_error_reporting));
    zend_stack_del_top(&EG(user_error_handlers_error_reporting));
    ZVAL_COPY_VALUE(&EG(user_error_handler),saved);
    zend_stack_del_top(&EG(user_error_handlers));
}
// Exception handlers use the same zval ownership transfer as Zend's
// restore_exception_handler, but have no parallel reporting-mask stack.
static void pr_runtime_try_pop_exception_handler(void){
    if(persistent_exception_handler_depth!=0||Z_TYPE(persistent_exception_handler)!=IS_UNDEF||
       zend_stack_count(&EG(user_exception_handlers))!=1)return;
    zval *saved=zend_stack_top(&EG(user_exception_handlers));
    if(!saved||Z_TYPE_P(saved)!=IS_UNDEF)return;
    size_t budget=65536;
    if(Z_TYPE(EG(user_exception_handler))!=IS_UNDEF&&
       !pr_plain_restore_value(&EG(user_exception_handler),0,&budget))return;
    zval discard;ZVAL_COPY_VALUE(&discard,&EG(user_exception_handler));
    ZVAL_UNDEF(&EG(user_exception_handler));
    bool gc_was_enabled=gc_enabled();
    gc_enable(false);
    zval_ptr_dtor(&discard);
    gc_enable(gc_was_enabled);
    ZVAL_COPY_VALUE(&EG(user_exception_handler),saved);
    zend_stack_del_top(&EG(user_exception_handlers));
}
static int pr_runtime_restore(void){
    if(!pr_runtime_restore_ini()){
        fprintf(stderr,"SAKER_NATIVE_RUNTIME_UNRESTORABLE reason=ini\n");return 0;
    }
    pr_runtime_try_pop_error_handler();
    if(!pr_runtime_same_handler(&EG(user_error_handler),&persistent_error_handler)){
        fprintf(stderr,"SAKER_NATIVE_HANDLER_SHAPE baseline=%u current=%u stack=%d mask-stack=%d\n",
            (unsigned)Z_TYPE(persistent_error_handler),(unsigned)Z_TYPE(EG(user_error_handler)),
            zend_stack_count(&EG(user_error_handlers)),zend_stack_count(&EG(user_error_handlers_error_reporting)));
        zval *handler=&EG(user_error_handler);
        if(Z_TYPE_P(handler)==IS_OBJECT)
            fprintf(stderr,"SAKER_NATIVE_HANDLER_OWNER class=%s\n",ZSTR_VAL(Z_OBJCE_P(handler)->name));
        else if(Z_TYPE_P(handler)==IS_ARRAY){
            zval *receiver=zend_hash_index_find(Z_ARRVAL_P(handler),0);
            if(receiver&&Z_TYPE_P(receiver)==IS_OBJECT)
                fprintf(stderr,"SAKER_NATIVE_HANDLER_OWNER class=%s\n",ZSTR_VAL(Z_OBJCE_P(receiver)->name));
        }
        fprintf(stderr,"SAKER_NATIVE_RUNTIME_UNRESTORABLE reason=error-handler\n");return 0;
    }
    pr_runtime_try_pop_exception_handler();
    if(!pr_runtime_same_handler(&EG(user_exception_handler),&persistent_exception_handler)){
        fprintf(stderr,"SAKER_NATIVE_RUNTIME_UNRESTORABLE reason=exception-handler\n");return 0;
    }
    if(zend_stack_count(&EG(user_error_handlers))!=persistent_error_handler_depth||
       zend_stack_count(&EG(user_error_handlers_error_reporting))!=persistent_error_handler_mask_depth){
        fprintf(stderr,"SAKER_NATIVE_RUNTIME_UNRESTORABLE reason=error-handler-stack\n");return 0;
    }
    if(zend_stack_count(&EG(user_exception_handlers))!=persistent_exception_handler_depth){
        fprintf(stderr,"SAKER_NATIVE_RUNTIME_UNRESTORABLE reason=exception-handler-stack\n");return 0;
    }
    if(EG(user_error_handler_error_reporting)!=persistent_error_handler_mask){
#ifdef SAKER_FIXED32
        // Re-registration of the same audited callable can change only its
        // reporting mask. Restore the original scalar, but only for a single
        // root handler with the original empty predecessor and mask.
        zval *saved=zend_stack_top(&EG(user_error_handlers));
        if(pr_warm_owner&&persistent_error_handler_depth==1&&
           persistent_error_handler_mask_depth==1&&saved&&Z_TYPE_P(saved)==IS_UNDEF&&
           zend_stack_int_top(&EG(user_error_handlers_error_reporting))==persistent_error_predecessor_mask&&
           Z_TYPE(persistent_error_handler)==IS_ARRAY){
            EG(user_error_handler_error_reporting)=persistent_error_handler_mask;
        }else
#endif
        {
            fprintf(stderr,"SAKER_NATIVE_RUNTIME_UNRESTORABLE reason=error-handler-mask\n");return 0;
        }
    }
    if(zend_hash_num_elements(&BG(putenv_ht))!=persistent_env_count){
        fprintf(stderr,"SAKER_NATIVE_RUNTIME_UNRESTORABLE reason=environment\n");return 0;
    }
    if(BG(user_tick_functions)!=persistent_ticks){
        fprintf(stderr,"SAKER_NATIVE_RUNTIME_UNRESTORABLE reason=tick-functions\n");return 0;
    }
    if(FG(default_context)!=persistent_default_context){
        fprintf(stderr,"SAKER_NATIVE_RUNTIME_UNRESTORABLE reason=default-stream-context\n");return 0;
    }
    if(FG(stream_wrappers)!=persistent_stream_wrappers){
        fprintf(stderr,"SAKER_NATIVE_RUNTIME_UNRESTORABLE reason=stream-wrappers\n");return 0;
    }
    if(!persistent_date_globals){
        fprintf(stderr,"SAKER_NATIVE_RUNTIME_UNRESTORABLE reason=date-globals\n");return 0;
    }
    char **timezone=&persistent_date_globals->timezone;
    if((*timezone==NULL)!=(persistent_timezone==NULL)||
       (*timezone&&persistent_timezone&&strcmp(*timezone,persistent_timezone))){
        if(*timezone)efree(*timezone);
        *timezone=persistent_timezone?estrdup(persistent_timezone):NULL;
    }
    if(BG(strtok_string)){zend_string_release(BG(strtok_string));BG(strtok_string)=NULL;}
    BG(strtok_last)=NULL;BG(strtok_len)=0;
    JSON_G(error_code)=persistent_json_error;
    JSON_G(encoder_depth)=persistent_json_depth;
    JSON_G(encode_max_depth)=persistent_json_max_depth;
    PCRE_G(error_code)=persistent_pcre_error;
    zval_ptr_dtor(&BG(last_http_headers));ZVAL_UNDEF(&BG(last_http_headers));
    if(EG(exception)){
        fprintf(stderr,"SAKER_NATIVE_RUNTIME_UNRESTORABLE reason=exception\n");return 0;
    }
    if(pr_runtime_has_db_objects()){
        fprintf(stderr,"SAKER_NATIVE_RUNTIME_UNRESTORABLE reason=database-object\n");return 0;
    }
    return 1;
}

static void pr_http_clear_globals(void) {
    static const char *names[]={"_GET","_POST","_COOKIE","_SERVER","_FILES","_ENV","_REQUEST","http_response_header"};
    for(size_t i=0;i<sizeof(names)/sizeof(names[0]);i++)
        zend_hash_str_del(&EG(symbol_table),names[i],strlen(names[i]));
    for(int i=0;i<NUM_TRACK_VARS;i++){
        zval_ptr_dtor(&PG(http_globals)[i]);
        ZVAL_UNDEF(&PG(http_globals)[i]);
    }
}
// php://input wrappers borrow the backing stream. Never free that stream
// while a wrapper is still retained; recycle the full Zend context instead.
static int pr_http_input_retained(void) {
    zval *v;
    ZEND_HASH_FOREACH_VAL(&EG(regular_list),v) {
        if(Z_TYPE_P(v)!=IS_RESOURCE)continue;
        zend_resource *r=Z_RES_P(v);
        if(r->type==php_file_le_stream()||r->type==php_file_le_pstream()){
            php_stream *s=(php_stream *)r->ptr;
            if(s&&s->ops&&s->ops->label&&!strcmp(s->ops->label,"Input"))return 1;
        }
    } ZEND_HASH_FOREACH_END();
    return 0;
}
static int pr_http_unsupported_state(void) {
    return pr_http_input_retained();
}
// Resource IDs in the live Zend regular list are monotonic within the
// generation. Only resources allocated during this logical request are
// checked; bootstrap resources may intentionally persist. The SAPI owns its
// own input stream, which is released by pr_http_end_sapi below.
// 0: clean, 1: unsafe retained resource, 2: output-only residue.
// Output residue requires generation teardown, never warm reuse.
// Diagnostic only. Read ordinary declared property slots, without calling
// get_properties, traversing arbitrary graphs or logging request values.
static void pr_http_log_output_owners(zend_resource *resource){
    zend_objects_store *store=&EG(objects_store);
    unsigned budget=65536,found=0;
    for(uint32_t i=1;i<store->top&&i<=8192&&budget&&found<8;i++){
        zend_object *obj=store->object_buckets[i];
        if(!obj||!IS_OBJ_VALID(obj)||!pr_plain_object_layout(obj))continue;
        for(uint32_t k=0;k<(uint32_t)obj->ce->default_properties_count&&budget&&found<8;k++){
            --budget;
            zval *v=OBJ_PROP_NUM(obj,k);
            if(Z_TYPE_P(v)==IS_RESOURCE&&Z_RES_P(v)==resource){
                fprintf(stderr,"SAKER_NATIVE_OUTPUT_OWNER class=%s slot=%u\n",ZSTR_VAL(obj->ce->name),k);
                found++;
            }
        }
    }
}
static int pr_http_new_resources_retained(zend_long floor) {
    int output_only=0;
    zend_ulong index;zval *v;
    ZEND_HASH_FOREACH_NUM_KEY_VAL(&EG(regular_list),index,v) {
        if(index<(zend_ulong)floor||Z_TYPE_P(v)!=IS_RESOURCE)continue;
        zend_resource *r=Z_RES_P(v);
        if(r->type<0)continue;
        if(r->type==php_file_le_stream()||r->type==php_file_le_pstream()){
            php_stream *s=(php_stream *)r->ptr;
            php_stream *body=SG(request_info).request_body;
            // A php://input backing TEMP stream owns an enclosed MEMORY
            // or STDIO stream with its own Zend resource ID. Both belong
            // to SAPI; neither is an escaped userland resource.
            if(body&&s&&(s==body||s->enclosing_stream==body))continue;
            if(r->type==php_file_le_stream()&&s&&s->ops&&s->ops->label&&
               !strcmp(s->ops->label,"Output")){
                fprintf(stderr,"SAKER_NATIVE_RETAINED_STREAM kind=Output refs=%u\n",GC_REFCOUNT(r));
                pr_http_log_output_owners(r);
                output_only=1;continue;
            }
            if(s&&s->ops&&s->ops->label)
                fprintf(stderr,"SAKER_NATIVE_RETAINED_STREAM kind=%s refs=%u\n",s->ops->label,GC_REFCOUNT(r));
        }
        const char *type=zend_rsrc_list_get_rsrc_type(r);
        fprintf(stderr,"SAKER_NATIVE_RESOURCE_RETAINED type=%d kind=%s\n",r->type,type?type:"unknown");
        return 1;
    } ZEND_HASH_FOREACH_END();
    return output_only?2:0;
}
static void pr_http_end_sapi(void) {
    if(SG(request_info).request_body){
        php_stream *body=SG(request_info).request_body;
        SG(request_info).request_body=NULL;
        php_stream_close(body);
    }
    if(!Z_ISUNDEF(SG(callback_func))){
        zval_ptr_dtor(&SG(callback_func));ZVAL_UNDEF(&SG(callback_func));
    }
    // sapi_deactivate_destroy also unlinks every remaining registered
    // RFC1867 temporary file. move_uploaded_file removes moved files from
    // that registry; their explicitly chosen destination is preserved.
    sapi_deactivate();
    memset(&SG(request_info),0,sizeof(SG(request_info)));
    SG(server_context)=NULL;
    persistent_http_idle=1;
}
static void pr_http_neutral_sapi(void) {
    if(!persistent_http_idle)return;
    SG(server_context)=NULL;
    memset(&SG(request_info),0,sizeof(SG(request_info)));
    SG(request_info).request_method="GET";
    SG(request_info).request_uri="/";
    SG(request_info).query_string="";
    php_output_activate();
    sapi_activate();
    SG(sapi_started)=1;
    persistent_http_idle=0;
}

void pr_persistent_shutdown(void) {
#ifdef SAKER_FIXED32
    if(pr_warm_owner){
        pr_fixed32_slot *slot=&pr_fixed32_slots[pr_warm_owner-1];
        if(slot->epoch&&!slot->epoch_retired){
            pr_zend_epoch_unseal(slot->epoch);slot->epoch_retired=1;
        }
    }
#endif
    if (!persistent_started) return;
    zend_unset_timeout();
    SG(server_context)=NULL;
    zend_first_try {
        pr_http_neutral_sapi();
        pr_session_release_ini();
        if(persistent_native_http){
            pr_runtime_release();
            pr_shutdown_trace("shutdown-templates");
            pr_http_free_shutdown_templates();
        }
        pr_shutdown_trace("dispatch-and-handler");
        persistent_boundary_function=NULL;
        memset(&persistent_dispatch_fcc,0,sizeof(persistent_dispatch_fcc));
        if (!Z_ISUNDEF(persistent_dispatch)) zval_ptr_dtor(&persistent_dispatch);
        ZVAL_UNDEF(&persistent_dispatch);
        if (!Z_ISUNDEF(persistent_handler)) zval_ptr_dtor(&persistent_handler);
        ZVAL_UNDEF(&persistent_handler);
        pr_shutdown_trace("php-request-shutdown");
        php_request_shutdown(NULL);
        pr_shutdown_trace("php-request-shutdown-done");
    } zend_catch {
        fprintf(stderr,"PHrunner: persistent shutdown failed\n");
        abort();
    } zend_end_try();
    persistent_started=0;
    persistent_count=0;
    persistent_native_http=0;
    persistent_http_idle=0;
}
static int pr_invalidate_cached_code(void) {
    php_clear_stat_cache(1,NULL,0);
    if(!zend_hash_str_exists(EG(function_table),"opcache_get_status",sizeof("opcache_get_status")-1))return 1;
    const char *disk=INI_STR("opcache.file_cache"),*restrict_api=INI_STR("opcache.restrict_api");
    if((disk&&*disk)||(restrict_api&&*restrict_api))return 0;
    if(!INI_BOOL("opcache.enable"))return 1;
    zval fn,arg,result;ZVAL_STRING(&fn,"opcache_get_status");ZVAL_TRUE(&arg);ZVAL_UNDEF(&result);
    int ok=call_user_function(EG(function_table),NULL,&fn,&result,1,&arg)==SUCCESS&&!EG(exception);
    zval_ptr_dtor(&fn);
    if(!ok){if(!Z_ISUNDEF(result))zval_ptr_dtor(&result);return 0;}
    // FALSE means no accelerator startup; no shared opcode cache to flush.
    if(Z_TYPE(result)==IS_FALSE){zval_ptr_dtor(&result);return 1;}
    if(Z_TYPE(result)!=IS_ARRAY){zval_ptr_dtor(&result);return 0;}
    zval *scripts=zend_hash_str_find(Z_ARRVAL(result),"scripts",sizeof("scripts")-1);
    if(scripts&&Z_TYPE_P(scripts)==IS_ARRAY){
        zend_string *key;
        ZEND_HASH_FOREACH_STR_KEY(Z_ARRVAL_P(scripts),key){
            if(!key){ok=0;break;}
            zval args[2],ret;
            ZVAL_STRING(&fn,"opcache_invalidate");
            ZVAL_STR_COPY(&args[0],key);ZVAL_TRUE(&args[1]);ZVAL_UNDEF(&ret);
            int called=call_user_function(EG(function_table),NULL,&fn,&ret,2,args)==SUCCESS&&!EG(exception);
            // Another worker may already have invalidated/deleted the same
            // script. A false result is ambiguous; fail closed rather than
            // publish a stale bootstrap.
            ok=called&&Z_TYPE(ret)==IS_TRUE;
            zval_ptr_dtor(&fn);zval_ptr_dtor(&args[0]);
            if(!Z_ISUNDEF(ret))zval_ptr_dtor(&ret);
            if(!ok)break;
        }ZEND_HASH_FOREACH_END();
    }
    zval_ptr_dtor(&result);
    return ok;
}
static int persistent_boot(const char *path,uint64_t generation) {
    SG(server_context)=NULL;
    SG(options)|=SAPI_OPTION_NO_CHDIR;
    SG(request_info).request_method="GET";
    SG(request_info).request_uri="/";
    SG(request_info).query_string="";
    SG(request_info).path_translated=(char *)path;
    SG(request_info).content_type=NULL;
    SG(request_info).content_length=0;
    SG(request_info).proto_num=1001;
    SG(request_info).no_headers=0;
    SG(request_info).headers_only=0;
    SG(request_info).argc=0;
    SG(request_info).argv=NULL;
    SG(sapi_headers).http_response_code=200;
    ZVAL_UNDEF(&persistent_handler);
    ZVAL_UNDEF(&persistent_dispatch);
    memset(&persistent_dispatch_fcc,0,sizeof(persistent_dispatch_fcc));
    persistent_native_http=0;
    persistent_http_idle=0;
    volatile int success=0;
    zend_first_try {
        if (php_request_startup()!=SUCCESS) abort();
        persistent_started=1;
        if (pr_apply_ini_locks()!=0) abort();
        // Fresh workers and workers that skipped epochs both invalidate
        // process-local cached scripts before loading a changed bootstrap.
        if(generation>1&&persistent_generation!=generation&&
           !(pr_inline_mode==2&&pr_auto_seen_generation==generation)&&!pr_invalidate_cached_code()){
            fprintf(stderr,"SAKER_PERSISTENT_OPCACHE_INVALIDATION_FAILED\n");
            goto bootstrap_done;
        }
        zend_file_handle file;
        zend_stream_init_filename(&file,path);
        zend_result result;
        if (pr_inline_mode) {
            zval bootstrap_result;
            ZVAL_UNDEF(&bootstrap_result);
            pr_registration_open=1;
            if(pr_inline_mode==2){
                /* The preceding real request proved actual registration.
                 * Revalidate the freshly compiled declaration BEFORE
                 * executing any user code in the neutral resident setup. */
                result=FAILURE;
                zend_op_array *a=zend_compile_file(&file,ZEND_REQUIRE);
                if(a){
                    if(!EG(exception)&&pr_auto_shape(a,path)){
                        if(file.opened_path)zend_hash_add_empty_element(&EG(included_files),file.opened_path);
                        pr_auto_bootstrap=1;
                        zend_execute(a,&bootstrap_result);
                        pr_auto_bootstrap=0;
                        result=EG(exception)?FAILURE:SUCCESS;
                    }else if(!EG(exception))pr_auto_bootstrap_rejected=1;
                    zend_destroy_static_vars(a);
                    destroy_op_array(a);
                    efree_size(a,sizeof(zend_op_array));
                }
            }else result=zend_execute_scripts(ZEND_REQUIRE,&bootstrap_result,1,&file);
            pr_registration_open=0;
            if (!Z_ISUNDEF(bootstrap_result)) zval_ptr_dtor(&bootstrap_result);
        } else {
            result=zend_execute_scripts(ZEND_REQUIRE,&persistent_handler,1,&file);
        }
        zend_destroy_file_handle(&file);
        success=result==SUCCESS && !EG(exception) && !Z_ISUNDEF(persistent_handler)
            && zend_is_callable(&persistent_handler,0,NULL);
        /* A userland Throwable crossing the outermost Zend call becomes
           a fatal error when there is no PHP caller frame. Catch it inside
           a fixed, trusted PHP trampoline; NULL forces a full recycle. */
        if (success) {
            success=zend_eval_string(
                persistent_native_http?
                "static function($handler) { try { $handler(); return true; } catch (\\Throwable $error) { return false; } }":
                "static function($handler, array $request) { try { return $handler($request); } catch (\\Throwable $error) { return null; } }",
                &persistent_dispatch,"PHrunner persistent dispatch")==SUCCESS
                && !EG(exception) && zend_is_callable(&persistent_dispatch,0,NULL);
            // Resolve only our fixed trusted static closure, never cache
            // arbitrary userland magic-method or temporary trampolines.
            if(success&&persistent_native_http){
                zend_fcall_info fci;
                success=zend_fcall_info_init(&persistent_dispatch,0,&fci,&persistent_dispatch_fcc,NULL,NULL)==SUCCESS
                    && persistent_dispatch_fcc.function_handler
                    && !(persistent_dispatch_fcc.function_handler->common.fn_flags&ZEND_ACC_CALL_VIA_TRAMPOLINE);
            }
        }
bootstrap_done:;
    } zend_catch { fprintf(stderr,"PHrunner: persistent bootstrap bailout\n"); abort(); } zend_end_try();
    if (!success) {
        if(EG(exception)) zend_clear_exception();
        pr_persistent_shutdown();
        return 0;
    }
    if(persistent_native_http&&(!pr_session_files_only()||pr_session_dirty()||
       zend_hash_str_exists(EG(zend_constants),"SID",sizeof("SID")-1)||!pr_session_snapshot_ini())){
        fprintf(stderr,"SAKER_PERSISTENT_SESSION_BOOT_UNSUPPORTED\n");
        pr_persistent_shutdown();
        return 0;
    }
    // A Zend request spans the worker generation, not the logical request.
    // Stop the bootstrap timer before waiting idle for the next HTTP job.
    persistent_timeout=INI_INT("max_execution_time");
    if(persistent_native_http){
        persistent_boundary_function=zend_hash_str_find_ptr(EG(function_table),"phrunner_on_request",sizeof("phrunner_on_request")-1);
        if(!persistent_boundary_function||persistent_boundary_function->type!=ZEND_INTERNAL_FUNCTION){
            pr_persistent_shutdown();return 0;
        }
        persistent_boot_shutdown=BG(user_shutdown_function_names);
        BG(user_shutdown_function_names)=NULL;
        persistent_error_reporting=EG(error_reporting);
        if(!pr_runtime_snapshot()){pr_persistent_shutdown();return 0;}
    }
    zend_unset_timeout();
    persistent_generation=generation;
    persistent_count=0;
    if(generation>1) fprintf(stderr,"TENSEKAI_OBSERVER_BOOTSTRAP_READY generation=%llu\n",(unsigned long long)generation);
    return 1;
}
// New native path: regular SAPI variables and I/O, no framework adapter.
// The Zend application context stays alive on successful logical requests.
static int pr_native_http_bootstrap_idle(void){
    if(persistent_http_idle)return 1;
    // Seal the exact neutral bootstrap baseline, with no real or fake HTTP
    // handler invocation. Also used by Isekai prewarm before readiness.
    php_output_discard_all();
    php_output_deactivate();
    if(pr_http_unsupported_state()||pr_session_dirty()||SG(rfc1867_uploaded_files)||EG(exception))return 0;
    pr_http_clear_globals();
    if(pr_http_unsupported_state()||pr_session_dirty()||EG(exception))return 0;
    pr_http_end_sapi();
    if(!pr_global_snapshot()||!pr_object_snapshot()||!pr_static_snapshot()||!pr_function_snapshot())return 0;
    pr_opaque_bootstrap_check();
#ifdef SAKER_FIXED32
    if(pr_warm_owner){
        pr_fixed32_slot *slot=&pr_fixed32_slots[pr_warm_owner-1];
        if(slot->epoch){
            F32_CHECK(!slot->epoch_retired&&!persistent_opaque_bootstrap,"epoch neutral bootstrap eligibility");
            zend_unset_timeout();
            F32_CHECK(pr_zend_epoch_capture(slot->epoch),"epoch capture");
        }
    }
#endif
    return 1;
}
static int pr_native_http_prepare(const pr_request *req,pr_context *context,zend_long *resource_floor,const char *volatile *stage){
        zend_set_timeout(persistent_timeout,0);
        if(!pr_native_http_bootstrap_idle())return 0;
#ifdef SAKER_FIXED32
        if(pr_warm_owner){
            // The buffered reply has the same transport-owned allocation as
            // Classic. Reuse its compact capacity policy without changing SAPI.
            static __thread int compact_output=-1;
            if(compact_output<0){
                const char *value=getenv("ISEKAI_COMPACT_HTTP_OUTPUT");
                compact_output=value&&strcmp(value,"1")==0;
                if(compact_output)fprintf(stderr,"ISEKAI_COMPACT_HTTP_OUTPUT_ENABLED\n");
            }
            context->compact_output=compact_output;
        }
#endif
        *resource_floor=EG(regular_list).nNextFreeElement;
        // Standard multipart POST is parsed by PHP's RFC1867 handler via
        // sapi_activate/php_hash_environment. No parallel custom parser.
        // Native session upload-progress callbacks are not supported here.
        // Disable them while SAPI parses input, then restore the setting.
        *stage="session-init/shutdown-clone";
        pr_phase_stamp phase=pr_phase_begin();
        int ready=pr_session_begin()&&pr_http_clone_shutdown();
        pr_phase_end(PR_PHASE_PREPARE_SESSION,phase);
        if(!ready)return 0;
        phase=pr_phase_begin();
        EG(exit_status)=0;
        EG(error_reporting)=persistent_error_reporting;
        pr_http_clear_last_error();
        const bool upload_progress=PS(rfc1867_enabled);
        PS(rfc1867_enabled)=false;
        SG(server_context)=context;
        SG(request_info).request_method=req->method;
        SG(request_info).request_uri=(char *)req->uri;
        SG(request_info).query_string=(char *)req->query;
        SG(request_info).path_translated=(char *)req->script;
        SG(request_info).content_type=req->content_type;
        SG(request_info).content_length=(zend_long)req->body_len;
        SG(sapi_headers).http_response_code=200;
        php_output_activate();
        if(req->authorization&&req->authorization[0])php_handle_auth_data(req->authorization);
        sapi_activate();
        SG(request_info).proto_num=req->proto_num;
        SG(sapi_started)=1;
        persistent_http_idle=0;
        PG(during_request_startup)=0;
        PG(connection_status)=PHP_CONNECTION_NORMAL;
        if(PG(expose_php)&&!SG(headers_sent))
            sapi_add_header("X-Powered-By: PHP/" PHP_VERSION,sizeof("X-Powered-By: PHP/" PHP_VERSION)-1,1);
        if(PG(output_handler)&&PG(output_handler)[0]){
            zval oh;ZVAL_STRING(&oh,PG(output_handler));
            php_output_start_user(&oh,0,PHP_OUTPUT_HANDLER_STDFLAGS);zval_ptr_dtor(&oh);
        }else if(PG(output_buffering)){
            php_output_start_user(NULL,PG(output_buffering)>1?PG(output_buffering):0,PHP_OUTPUT_HANDLER_STDFLAGS);
        }else if(PG(implicit_flush))php_output_set_implicit_flush(1);
        pr_phase_end(PR_PHASE_PREPARE_SAPI,phase);
        *stage="http-environment";
        phase=pr_phase_begin();
        php_hash_environment();
        PS(rfc1867_enabled)=upload_progress;
        // Cached opcodes may fetch an auto-global without compiling again.
        zend_is_auto_global_str("_SERVER",sizeof("_SERVER")-1);
        zend_is_auto_global_str("_ENV",sizeof("_ENV")-1);
        zend_is_auto_global_str("_REQUEST",sizeof("_REQUEST")-1);
        pr_phase_end(PR_PHASE_PREPARE_ENV,phase);
    return 1;
}
// Reuse checks after the HTTP/SAPI response has been finalized.
static void pr_native_http_restore_reuse(int good,volatile int *recycle){
        if(good&&!*recycle&&!pr_phase_call(PR_PHASE_RUNTIME,pr_runtime_restore)){
            fprintf(stderr,"SAKER_NATIVE_RECYCLE stage=runtime-state\n");*recycle=1;
        }else if(good&&!*recycle&&!pr_phase_call(PR_PHASE_GLOBALS,pr_global_matches)){
            fprintf(stderr,"SAKER_NATIVE_RECYCLE stage=bootstrap-globals\n");*recycle=1;
        }else if(good&&!*recycle&&!pr_phase_call(PR_PHASE_RESTORE,pr_boot_state_restore)){
            fprintf(stderr,"SAKER_NATIVE_RECYCLE stage=bootstrap-objects\n");*recycle=1;
        }
        EG(error_reporting)=persistent_error_reporting;
        EG(exit_status)=0;
        pr_http_clear_last_error();
}
static int pr_native_http_cleanup(pr_response *res,zend_long resource_floor,volatile int *recycle,const char *volatile *stage,bool defer_restore){
    int good=1;
        *stage="shutdown-callbacks";
    pr_phase_stamp phase=pr_phase_begin();
    good=pr_http_run_shutdown();
    pr_phase_end(PR_PHASE_SHUTDOWN_CALLBACKS,phase);
    if(!good)return 0;
        if(pr_has_retained_fiber())pr_fiber_fail_closed();
        *stage="session-finish";
    phase=pr_phase_begin();
    good=!pr_http_unsupported_state()&&pr_session_files_only()&&pr_session_finish();
    pr_phase_end(PR_PHASE_SESSION_FINISH,phase);
    if(!good)return 0;
        *stage="output-finish";
        // Buffered output only, no streaming claim.
    phase=pr_phase_begin();
        php_output_end_all();
    good=sapi_send_headers()!=FAILURE&&!EG(exception)&&!res->failed&&
         !BG(user_shutdown_function_names)&&!pr_http_unsupported_state()&&!pr_session_dirty()&&pr_session_files_only()&&INI_INT("max_execution_time")==persistent_timeout;
    pr_phase_end(PR_PHASE_OUTPUT_FINISH,phase);
    if(!good)return 0;
        if(pr_has_retained_fiber())pr_fiber_fail_closed();
        *stage="request-cleanup";
    phase=pr_phase_begin();
        pr_isekai_before_teardown();
        php_output_deactivate();
        pr_http_clear_globals();
    good=!EG(exception)&&!BG(user_shutdown_function_names)&&!pr_http_unsupported_state()&&!pr_session_dirty()&&pr_http_release_default_context();
    pr_phase_end(PR_PHASE_REQUEST_RELEASE,phase);
    if(!good)return 0;
    phase=pr_phase_begin();
        int retained=pr_http_new_resources_retained(resource_floor);
    pr_phase_end(PR_PHASE_RESOURCE_CHECK,phase);
    if(retained==1)return 0;
        if(retained==2){
            fprintf(stderr,"SAKER_NATIVE_RECYCLE stage=output-resource\n");*recycle=1;
        }
        *stage="sapi-deactivate";
    phase=pr_phase_begin();
        pr_http_end_sapi();
    pr_phase_end(PR_PHASE_SAPI_DEACTIVATE,phase);
        *stage="session-ini-restore";
    phase=pr_phase_begin();
        good=pr_session_restore_ini()&&!EG(exception)&&!res->failed;
    pr_phase_end(PR_PHASE_SESSION_RESTORE,phase);
        if(!defer_restore||!good||*recycle)pr_native_http_restore_reuse(good,recycle);
    return good;
}
static void pr_native_http_finalize(volatile int *good){
        if(pr_has_retained_fiber())pr_fiber_fail_closed();
        pr_isekai_before_teardown();
        zend_unset_timeout();
        if(EG(exception)){zend_clear_exception();*good=0;}
        // Do not persist a still-open built-in session on a rejected
        // request. An explicit earlier session_write_close cannot be undone.
        if(!*good&&PS(session_status)==php_session_active&&pr_session_files_only()){
            php_session_flush(0);
            if(EG(exception))zend_clear_exception();
        }
}
static int pr_native_http_result(pr_response *res,int good,int recycle,const char *stage){
    SG(server_context)=NULL;
    pr_diagnostic_response=NULL;pr_diagnostic_mode=0;
    if(!good){
        fprintf(stderr,"SAKER_NATIVE_REQUEST_REJECTED stage=%s\n",(const char *)stage);
        pr_persistent_shutdown();
        res->failed=1;res->execution_failed=1;
        return -1;
    }
    // Preserve a completed response but never dispatch another request into
    // a context retaining unsupported state or logical DB handles.
    if(recycle)pr_persistent_shutdown();
    return 0;
}
static int pr_native_http_execute(const pr_request *req,pr_response *res) {
    pr_context context={req,res,0,0,0};
    volatile int good=0,recycle=0;
    const char *volatile stage="bootstrap-http-cleanup";
    pr_diagnostic_mode=req->diagnostic_mode;
    pr_diagnostic_response=pr_diagnostic_mode?res:NULL;
    zend_first_try {
        zend_long resource_floor=0;
        if(!pr_native_http_prepare(req,&context,&resource_floor,&stage))goto finished;
        zval arg,result;ZVAL_COPY(&arg,&persistent_handler);ZVAL_UNDEF(&result);
        // The owning closure remains live for this generation; cache is
        // cleared before destroying it. No per-request callable resolution.
        stage="dispatch";
        zend_execute_data *frame=pr_http_enter_boundary();
        zend_call_known_fcc(&persistent_dispatch_fcc,&result,1,&arg,NULL);
        good=EG(exception)?pr_http_consume_exit():Z_TYPE(result)==IS_TRUE;
        pr_http_leave_boundary(frame);
        zval_ptr_dtor(&arg);
        if(!Z_ISUNDEF(result))zval_ptr_dtor(&result);
        if(pr_has_retained_fiber())pr_fiber_fail_closed();
        if(!good)goto finished;
        good=pr_native_http_cleanup(res,resource_floor,&recycle,&stage,false);
finished:
        pr_native_http_finalize(&good);
    } zend_catch {fprintf(stderr,"PHrunner: native HTTP bailout; refusing reuse\n");abort();} zend_end_try();
    return pr_native_http_result(res,good,recycle,(const char *)stage);
}

static int pr_persistent_prepare(const pr_request *req,pr_response *res,const char *bootstrap,uint64_t generation) {
    memset(res,0,sizeof(*res));res->status=500;
    if (persistent_started && (persistent_generation!=generation || persistent_count>=10000)) {
        /* Distinguish routine lifecycle rotation from isolation failures. */
        fprintf(stderr,"SAKER_PERSISTENT_ROTATE reason=%s requests=%u\n",
            persistent_generation!=generation?"generation-change":"request-limit",persistent_count);
        uint64_t begin=req->profile?pr_now_ns():0;
        pr_persistent_shutdown();
        if(req->profile)res->shutdown_ns=pr_elapsed(begin,pr_now_ns());
    }
    if (!persistent_started) {
        uint64_t begin=req->profile?pr_now_ns():0;
        if(!persistent_boot(bootstrap,generation)) return -1;
        if(req->profile)res->startup_ns=pr_elapsed(begin,pr_now_ns());
    }
#ifdef SAKER_FIXED32
    if(pr_warm_owner&&!persistent_native_http){
        /* First integration gate supports the real native SAPI contract,
         * never silently switch to the legacy tuple adapter. */
        pr_persistent_shutdown();res->failed=1;return -1;
    }
#endif
    ++persistent_count;
    return 0;
}
int pr_persistent_execute(const pr_request *req,pr_response *res,const char *bootstrap,uint64_t generation) {
    if(pr_persistent_prepare(req,res,bootstrap,generation)!=0)return -1;
    uint64_t execute_begin=req->profile?pr_now_ns():0;
    if(persistent_native_http){
        int rc=pr_native_http_execute(req,res);
        if(req->profile)res->execute_ns=pr_elapsed(execute_begin,pr_now_ns());
        return rc;
    }
    /* The adapter owns superglobals and scoped application state. It must
       return an explicit status/header/body tuple, not send SAPI output. */
    pr_context context={req,res,0,0,0};
    pr_diagnostic_mode=req->diagnostic_mode;
    pr_diagnostic_response=pr_diagnostic_mode?res:NULL;
    SG(server_context)=&context;
    volatile int good=0;
    zend_first_try {
        zend_set_timeout(persistent_timeout,0);
        if (!SG(headers_sent)) sapi_header_op(SAPI_HEADER_DELETE_ALL,NULL);
        SG(sapi_headers).http_response_code=200;
        zval args[2],server,result;
        ZVAL_COPY(&args[0],&persistent_handler);
        zval *input=&args[1];
        array_init_size(input,6);
        add_assoc_string(input,"method",(char *)req->method);
        add_assoc_string(input,"uri",(char *)req->uri);
        add_assoc_string(input,"query",(char *)req->query);
        add_assoc_string(input,"cookie",(char *)req->cookie);
        add_assoc_stringl(input,"body",req->body_len?(char *)req->body:"",req->body_len);
        array_init_size(&server,req->vars_len);
        for(size_t i=0;i<req->vars_len;i++)
            add_assoc_string(&server,req->vars[i].name,(char *)req->vars[i].value);
        add_assoc_zval(input,"server",&server);
        ZVAL_UNDEF(&result);
        if (call_user_function(EG(function_table),NULL,&persistent_dispatch,&result,2,args)==SUCCESS
            && !EG(exception) && Z_TYPE(result)==IS_ARRAY && !SG(headers_sent)
            && !res->failed && res->body_len==0 && res->headers_len==0) {
            zval *status=zend_hash_str_find(Z_ARRVAL(result),"status",6);
            zval *body=zend_hash_str_find(Z_ARRVAL(result),"body",4);
            zval *headers=zend_hash_str_find(Z_ARRVAL(result),"headers",7);
            if (status && Z_TYPE_P(status)==IS_LONG && Z_LVAL_P(status)>=200 && Z_LVAL_P(status)<=599
                && body && Z_TYPE_P(body)==IS_STRING && headers && Z_TYPE_P(headers)==IS_ARRAY) {
                good=append(&res->body,&res->body_len,&res->body_cap,Z_STRVAL_P(body),Z_STRLEN_P(body),MAX_BODY);
                zval *line;
                ZEND_HASH_FOREACH_VAL(Z_ARRVAL_P(headers),line) {
                    if (!good || Z_TYPE_P(line)!=IS_STRING || !Z_STRLEN_P(line)
                        || memchr(Z_STRVAL_P(line),'\r',Z_STRLEN_P(line))
                        || memchr(Z_STRVAL_P(line),'\n',Z_STRLEN_P(line))
                        || memchr(Z_STRVAL_P(line),'\0',Z_STRLEN_P(line))
                        || !memchr(Z_STRVAL_P(line),':',Z_STRLEN_P(line))) {good=0;break;}
                    good=append(&res->headers,&res->headers_len,&res->headers_cap,Z_STRVAL_P(line),Z_STRLEN_P(line),MAX_HEADERS)
                        && append(&res->headers,&res->headers_len,&res->headers_cap,"\n",1,MAX_HEADERS);
                } ZEND_HASH_FOREACH_END();
                if (good) res->status=(int)Z_LVAL_P(status);
            }
        }
        zval_ptr_dtor(&args[1]);
        zval_ptr_dtor(&args[0]);
        if (!Z_ISUNDEF(result)) zval_ptr_dtor(&result);
        if (EG(exception)) {zend_clear_exception();good=0;}
        if(pr_has_retained_fiber())pr_fiber_fail_closed();
        pr_isekai_before_teardown();
        zend_unset_timeout();
        // A callback that changed its deadline must not alter subsequent jobs.
        if (INI_INT("max_execution_time")!=persistent_timeout) good=0;
        if (!SG(headers_sent)) sapi_header_op(SAPI_HEADER_DELETE_ALL,NULL);
    } zend_catch { fprintf(stderr,"PHrunner: persistent callback bailout; refusing reuse\n"); abort(); } zend_end_try();
    SG(server_context)=NULL;
    pr_diagnostic_response=NULL;pr_diagnostic_mode=0;
    if(req->profile)res->execute_ns=pr_elapsed(execute_begin,pr_now_ns());
    if(!good) {
        pr_persistent_shutdown();
        res->failed=1;
        return -1;
    }
    return 0;
}


/* A thread owns at most one resident entrypoint. Classic and other
 * entrypoints evict before executing, never share a live Zend context.
 * The first real request runs fully classic; only a proven declaration
 * can be initialized in the resident phase of a subsequent real request. */
int pr_auto_execute(const pr_request *req,pr_response *res,uint64_t generation,int *lifecycle_observed){
    if(lifecycle_observed)*lifecycle_observed=0;
    pr_auto_generation=generation;
    pr_auto_candidate=0;
    int eligible=pr_auto_path&&pr_auto_eligible_generation==generation&&!strcmp(pr_auto_path,req->script);
    if(persistent_started&&(!eligible||persistent_generation!=generation||persistent_count>=10000)){
        fprintf(stderr,"SAKER_AUTO_EVICT\n");
        pr_persistent_shutdown();
    }
    if(!eligible){
        pr_auto_forget();
        return pr_execute_classic(req,res,lifecycle_observed,0,NULL);
    }
    if(!persistent_started){
        memset(res,0,sizeof(*res));res->status=500;
        uint64_t begin=req->profile?pr_now_ns():0;
        pr_auto_bootstrap_rejected=0;
        if(!persistent_boot(req->script,generation)){
            int rejected=pr_auto_bootstrap_rejected;
            pr_auto_bootstrap_rejected=0;
            pr_auto_forget();
            // Only pre-execution declaration rejection may fall back.
            // No PHP handler was executed, so no application replay.
            if(rejected)return pr_execute_classic(req,res,lifecycle_observed,0,NULL);
            res->failed=1;res->execution_failed=1;
            return -1;
        }
        if(req->profile)res->startup_ns=pr_elapsed(begin,pr_now_ns());
        fprintf(stderr,"SAKER_AUTO_PROMOTED engine=legacy\n");
    }else{
        memset(res,0,sizeof(*res));res->status=500;
        if(persistent_count==1)fprintf(stderr,"SAKER_AUTO_REUSED\n");
    }
    ++persistent_count;
    uint64_t begin=req->profile?pr_now_ns():0;
    int rc=pr_native_http_execute(req,res);
    if(req->profile)res->execute_ns=pr_elapsed(begin,pr_now_ns());
    if(!persistent_started)pr_auto_forget();
    return rc;
}


#ifdef SAKER_FIXED32
/* Each warm request has a stable native slot and owns exactly one scheduler
 * Fiber. All Zend methods run on the original OS thread with selected TSRM
 * and Warm state. No suspended C function crosses the Rust boundary. */
static void pr_fixed32_warm_select(int id){
    pr_fixed32_root_check();
    F32_CHECK(pr_warm_owner==0&&id>=0&&id<PR_FIXED32_CAP,"warm owner admission");
    pr_fixed32_slot *s=&pr_fixed32_slots[id];
    if(!s->created){
        if(pr_fixed32_epoch_enabled()){
            s->epoch=pr_zend_epoch_arm(id);
            F32_CHECK(s->epoch,"epoch private heap arm");
        }
        F32_CHECK(saker_tsrm_probe_create(id),"warm slot create");
        if(s->epoch)pr_zend_epoch_disarm();
        s->created=1;
    }
    F32_CHECK(saker_tsrm_probe_select(id),"warm slot select");
    pr_warm_owner=(unsigned)id+1;
    F32_CHECK(tsrm_get_ls_cache()!=pr_fixed32_root_cache,"warm distinct TSRM");
    F32_CHECK(!pr_registration_open&&!pr_auto_registered,"warm registration boundary");
    if(s->live&&s->context.request){
        pr_diagnostic_mode=s->context.request->diagnostic_mode;
        pr_diagnostic_response=pr_diagnostic_mode?s->context.response:NULL;
    }
}
static void pr_fixed32_warm_root(void){
    F32_CHECK(pr_warm_owner!=0&&!pr_registration_open,"warm root transition");
    pr_diagnostic_response=NULL;pr_diagnostic_mode=0;
    pr_warm_owner=0;
    pr_fixed32_restore_root();
}
int pr_fixed32_warm_prewarm(int id,const char *path,uint64_t generation){
    pr_fixed32_warm_select(id);
    pr_fixed32_slot *s=&pr_fixed32_slots[id];
    F32_CHECK(!s->live&&!persistent_started&&Z_ISUNDEF(s->warm_fiber),"Isekai prewarm fresh slot");
    volatile int ok=0;
    zend_first_try {
        ok=persistent_boot(path,generation)&&persistent_native_http&&
           pr_native_http_bootstrap_idle()&&!persistent_opaque_bootstrap&&!pr_has_retained_fiber()&&!EG(exception);
        zend_unset_timeout();
        if(!ok){
            if(EG(exception))zend_clear_exception();
            pr_persistent_shutdown();
        }else{
            F32_CHECK(persistent_count==0&&persistent_http_idle&&!SG(server_context)&&
                      !EG(current_execute_data)&&!EG(active_fiber)&&!zend_fiber_switch_blocked(),"Isekai prewarm neutral boundary");
            if(pr_fixed32_reuse_fiber_stack){
                /* Neutral boot is sealed. Reserve only the SDK's clean native
                 * stack mapping, outside the Zend snapshot and its objects. */
                F32_CHECK(isekai_fiber_stack_prewarm((unsigned)id)&&isekai_fiber_stack_idle((unsigned)id),
                          "prewarm guarded Fixed32 Fiber stack");
                pr_fixed32_prewarmed_fiber_stacks++;
            }
            fprintf(stderr,"ISEKAI_PREWARM_SLOT_READY slot=%d generation=%llu\n",id,(unsigned long long)generation);
        }
    } zend_catch { F32_CHECK(0,"Isekai prewarm bailout"); } zend_end_try();
    pr_fixed32_warm_root();
    return ok;
}
static void pr_fixed32_warm_finish_selected(pr_fixed32_slot *s,int success,const char *initial_stage){
    pr_response *res=s->context.response;
    volatile int good=success,recycle=0;
    const char *volatile stage=initial_stage;
    zend_first_try {
        if(!Z_ISUNDEF(s->warm_fiber)){
            pr_phase_stamp dispose=pr_phase_begin();
            zend_fiber *fiber=(zend_fiber *)Z_OBJ(s->warm_fiber);
            F32_CHECK(fiber->context.status==ZEND_FIBER_STATUS_DEAD||
                      fiber->context.status==ZEND_FIBER_STATUS_INIT,"no suspended fiber destruction");
            zval_ptr_dtor(&s->warm_fiber);ZVAL_UNDEF(&s->warm_fiber);
            pr_phase_end(PR_PHASE_FIBER_DISPOSE,dispose);
            if(pr_fixed32_reuse_fiber_stack){
                F32_CHECK(isekai_fiber_stack_idle(pr_warm_owner-1),"warm Fiber stack returned");
            }
        }
        if(pr_has_retained_fiber())pr_fiber_fail_closed();
        pr_phase_stamp phase=pr_phase_begin();
        if(good)good=pr_native_http_cleanup(res,s->warm_resource_floor,&recycle,&stage,pr_opt_deferred_cleanup);
        pr_phase_end(PR_PHASE_CLEANUP,phase);
        phase=pr_phase_begin();
        pr_native_http_finalize(&good);
        pr_phase_end(PR_PHASE_FINALIZE,phase);
    } zend_catch { F32_CHECK(0,"warm cleanup bailout"); } zend_end_try();
    if(pr_opt_deferred_cleanup&&good&&!recycle){
        // Owner-local dirty slot; Frame and response storage remain live.
        F32_CHECK(persistent_started&&persistent_http_idle&&!SG(server_context)&&
                  !EG(current_execute_data)&&!EG(active_fiber)&&!zend_fiber_switch_blocked(),"dirty response boundary");
        s->dirty=1;s->warm_rc=0;return;
    }
    if(s->epoch&&good&&!recycle){
        F32_CHECK(!s->epoch_retired&&persistent_http_idle&&!pr_opt_deferred_cleanup,"epoch idle cleanup");
        pr_phase_stamp epoch_phase=pr_phase_begin();
        F32_CHECK(pr_zend_epoch_restore(s->epoch),"epoch restore preflight");
        pr_phase_end(PR_PHASE_EPOCH,epoch_phase);
    }
    s->warm_rc=pr_native_http_result(res,good,recycle,(const char *)stage);
    F32_CHECK(!SG(server_context),"warm logical SAPI detached");
    if(persistent_started){
        F32_CHECK(persistent_http_idle&&!EG(current_execute_data)&&!EG(active_fiber)&&!zend_fiber_switch_blocked(),"warm resident idle boundary");
        F32_CHECK(zend_mm_get_heap()!=pr_fixed32_root_heap,"warm distinct heap");
    }
}
/* Return bounded positive timer delay or 0 when native cleanup completed.
 * The retained scheduler Fiber is destroyed before the original Warm
 * retained-fiber and snapshot guards. No exception may escape to Rust. */
#include "isekai_wait.h"
extern void pr_mysql_wait_scope(zend_fiber *owner);
static int pr_fixed32_warm_step(pr_fixed32_slot *s,int start,int cancel){
    zval result,arg,ignored;
    ZVAL_UNDEF(&result);ZVAL_UNDEF(&arg);ZVAL_UNDEF(&ignored);
    volatile int wait=0,good=0;
    pr_phase_stamp phase=pr_phase_begin();
    F32_CHECK(!zend_fiber_switch_blocked()&&!EG(current_execute_data),"warm owner fiber boundary");
    zend_first_try {
        zend_execute_data *frame=pr_http_enter_boundary();
        if(start){
            pr_phase_stamp setup=pr_phase_begin();
            object_init_ex(&s->warm_fiber,zend_ce_fiber);
            zend_call_method_with_1_params(Z_OBJ(s->warm_fiber),zend_ce_fiber,NULL,"__construct",&ignored,&persistent_dispatch);
            pr_phase_end(PR_PHASE_FIBER_SETUP,setup);
            if(!EG(exception)){
                zend_fiber *fiber=(zend_fiber *)Z_OBJ(s->warm_fiber);
                pr_mysql_wait_scope(fiber);
                pr_isekai_wait_scope(fiber);
                if(pr_fixed32_reuse_fiber_stack){
                    F32_CHECK(isekai_fiber_stack_arm(pr_warm_owner-1,&fiber->context),"warm Fiber stack arm");
                }
                zend_call_method_with_1_params(Z_OBJ(s->warm_fiber),zend_ce_fiber,NULL,"start",&result,&persistent_handler);
                if(pr_fixed32_reuse_fiber_stack){
                    int consumed=isekai_fiber_stack_disarm();
                    /* A rejected start may leave its arm unconsumed. Keep the
                     * existing Zend exception path, with no outstanding arm. */
                    F32_CHECK(consumed||(EG(exception)&&fiber->context.status==ZEND_FIBER_STATUS_INIT),
                              "warm Fiber stack arm consumed");
                }
            }
        }else if(cancel==1){
            zend_throw_exception(zend_ce_exception,"Isekai request cancelled",0);
            F32_CHECK(EG(exception),"warm cancellation exception");
            ZVAL_OBJ_COPY(&arg,EG(exception));zend_clear_exception();
            zend_call_method_with_1_params(Z_OBJ(s->warm_fiber),zend_ce_fiber,NULL,"throw",&result,&arg);
        }else{
            ZVAL_BOOL(&arg,cancel==0);
            pr_mysql_wait_scope((zend_fiber *)Z_OBJ(s->warm_fiber));
            pr_isekai_wait_scope((zend_fiber *)Z_OBJ(s->warm_fiber));
            zend_call_method_with_1_params(Z_OBJ(s->warm_fiber),zend_ce_fiber,NULL,"resume",&result,&arg);
        }
        pr_mysql_wait_scope(NULL);
        pr_isekai_wait_scope(NULL);
        zend_fiber *fiber=(zend_fiber *)Z_OBJ(s->warm_fiber);
        if(fiber->context.status==ZEND_FIBER_STATUS_SUSPENDED){
            F32_CHECK(!EG(exception)&&cancel!=1&&Z_TYPE(result)==IS_LONG&&Z_LVAL(result)>0&&Z_LVAL(result)<=2000,"warm suspension contract");
            wait=(int)Z_LVAL(result);
        }else{
            F32_CHECK(fiber->context.status==ZEND_FIBER_STATUS_DEAD||fiber->context.status==ZEND_FIBER_STATUS_INIT,"warm fiber termination");
            good=EG(exception)?pr_http_consume_exit():
                (fiber->context.status==ZEND_FIBER_STATUS_DEAD&&Z_TYPE(fiber->result)==IS_TRUE);
            if(cancel==1)good=0;
        }
        pr_http_leave_boundary(frame);
        if(!Z_ISUNDEF(arg))zval_ptr_dtor(&arg);
        if(!Z_ISUNDEF(ignored))zval_ptr_dtor(&ignored);
        if(!Z_ISUNDEF(result))zval_ptr_dtor(&result);
    } zend_catch { F32_CHECK(0,"warm dispatch bailout"); } zend_end_try();
    pr_mysql_wait_scope(NULL);
    pr_isekai_wait_scope(NULL);
    pr_phase_end(PR_PHASE_DISPATCH,phase);
    if(!wait)pr_fixed32_warm_finish_selected(s,good,cancel==1?"disconnect":"dispatch");
    else F32_CHECK(SG(server_context)==&s->context&&!EG(current_execute_data)&&!EG(active_fiber),"warm suspended root boundary");
    return wait;
}
static void pr_fixed32_epoch_drop_retired(int id){
    pr_fixed32_slot *s=&pr_fixed32_slots[id];
    if(!s->epoch||!s->epoch_retired)return;
    pr_fixed32_root_check();
    F32_CHECK(!s->live&&s->created,"epoch retired slot");
    if(pr_fixed32_reuse_fiber_stack){
        /* Owner scratch may survive a generation only after Zend has
         * destroyed the Fiber and the SDK has discarded its stack pages. */
        F32_CHECK(isekai_fiber_stack_idle((unsigned)id),"retired warm Fiber stack returned");
    }
    F32_CHECK(saker_tsrm_probe_destroy(id),"epoch retired TSRM destroy");
    pr_zend_epoch_destroy(s->epoch);
    memset(s,0,sizeof(*s));
}
int pr_fixed32_warm_begin(int id,const pr_request *req,pr_response *res,const char *path,uint64_t generation){
    static __thread int profile_initialized;
    if(!profile_initialized){
        const char *value=getenv("SAKER_ISEKAI_PHASE_PROFILE");
        pr_phase_enabled=value&&strcmp(value,"1")==0;
        /* Qualified immutable metadata plan: default only for the K128
         * production world. A diagnostic override can retain the control. */
        value=getenv("SAKER_ISEKAI_CACHE");
        const char *k128=getenv("TENSEKAI_HTTP_K128");
        pr_opt_cache=value?strcmp(value,"1")==0:(k128&&strcmp(k128,"1")==0);
        value=getenv("SAKER_ISEKAI_SYNC_ONLY");pr_opt_sync=value&&strcmp(value,"1")==0;
        value=getenv("ISEKAI_RESTORE_PLAN");pr_opt_restore_plan=value&&strcmp(value,"1")==0;
        value=getenv("ISEKAI_DEFERRED_CLEANUP");pr_opt_deferred_cleanup=value&&strcmp(value,"1")==0;
        F32_CHECK(!pr_opt_deferred_cleanup||pr_opt_sync,"deferred cleanup requires synchronous dispatch");
        if(pr_opt_restore_plan)fprintf(stderr,"ISEKAI_RESTORE_PLAN_ENABLED\n");
        if(pr_opt_cache||pr_opt_sync)fprintf(stderr,"ISEKAI_OPTIMIZATION cache=%d sync_only=%d\n",(int)pr_opt_cache,(int)pr_opt_sync);
        profile_initialized=1;
    }
    pr_phase_stamp phase=pr_phase_begin();
    pr_fixed32_warm_select(id);
    pr_phase_end(PR_PHASE_SELECT,phase);
    pr_fixed32_slot *s=&pr_fixed32_slots[id];
    F32_CHECK(!s->live&&!s->dirty&&Z_ISUNDEF(s->warm_fiber),"warm free slot");
    if(s->epoch&&persistent_started&&(persistent_generation!=generation||persistent_count>=10000)){
        fprintf(stderr,"SAKER_PERSISTENT_ROTATE reason=%s requests=%u\n",
                persistent_generation!=generation?"generation-change":"request-limit",persistent_count);
        pr_persistent_shutdown();
        pr_fixed32_warm_root();
        pr_fixed32_epoch_drop_retired(id);
        pr_fixed32_warm_select(id);
        s=&pr_fixed32_slots[id];
    }
    s->context=(pr_context){req,res,0,0,0};s->live=1;s->warm_rc=-1;s->warm_resource_floor=0;
    if(!persistent_started||persistent_generation!=generation||persistent_count>=10000)
        fprintf(stderr,"ISEKAI_WARM_SLOT_BOOT slot=%d generation=%llu\n",id,(unsigned long long)generation);
    phase=pr_phase_begin();
    int boot_status=pr_persistent_prepare(req,res,path,generation);
    pr_phase_end(PR_PHASE_BOOT,phase);
    if(boot_status!=0){
        res->failed=1;res->execution_failed=1;
        F32_CHECK(!persistent_started&&!SG(server_context),"warm bootstrap failure detached");
        pr_fixed32_warm_root();return 0;
    }
    pr_diagnostic_mode=req->diagnostic_mode;pr_diagnostic_response=pr_diagnostic_mode?res:NULL;
    const char *volatile stage="bootstrap-http-cleanup";
    volatile int prepared=0;
    phase=pr_phase_begin();
    zend_first_try {
        prepared=pr_native_http_prepare(req,&s->context,&s->warm_resource_floor,&stage);
    } zend_catch { F32_CHECK(0,"warm prepare bailout"); } zend_end_try();
    pr_phase_end(PR_PHASE_PREPARE,phase);
    int wait=0;
    if(prepared&&pr_opt_sync){
        // Explicit synchronous-only contract: execute exactly once on
        // the root stack, never replay a request that attempted to yield.
        // All logical SAPI teardown and native snapshot guards still run.
        volatile int good=0;
        phase=pr_phase_begin();
        zend_first_try {
            zval arg,result;ZVAL_COPY(&arg,&persistent_handler);ZVAL_UNDEF(&result);
            zend_execute_data *frame=pr_http_enter_boundary();
            zend_call_known_fcc(&persistent_dispatch_fcc,&result,1,&arg,NULL);
            good=EG(exception)?pr_http_consume_exit():Z_TYPE(result)==IS_TRUE;
            pr_http_leave_boundary(frame);
            zval_ptr_dtor(&arg);
            if(!Z_ISUNDEF(result))zval_ptr_dtor(&result);
        } zend_catch { F32_CHECK(0,"warm sync dispatch bailout"); } zend_end_try();
        pr_phase_end(PR_PHASE_DISPATCH,phase);
        pr_fixed32_warm_finish_selected(s,good,"sync-dispatch");
    }else if(prepared)wait=pr_fixed32_warm_step(s,1,0);
    else pr_fixed32_warm_finish_selected(s,0,(const char *)stage);
    phase=pr_phase_begin();
    pr_fixed32_warm_root();
    pr_phase_end(PR_PHASE_ROOT,phase);return wait;
}
int pr_fixed32_warm_resume(int id,int cancel){
    pr_phase_stamp phase=pr_phase_begin();
    pr_fixed32_warm_select(id);
    pr_phase_end(PR_PHASE_SELECT,phase);
    pr_fixed32_slot *s=&pr_fixed32_slots[id];
    F32_CHECK(s->live&&!Z_ISUNDEF(s->warm_fiber)&&SG(server_context)==&s->context,"warm live resume");
    int wait=pr_fixed32_warm_step(s,0,cancel);
    phase=pr_phase_begin();
    pr_fixed32_warm_root();
    pr_phase_end(PR_PHASE_ROOT,phase);return wait;
}
int pr_fixed32_warm_dirty(int id){
    pr_fixed32_root_check();
    F32_CHECK(id>=0&&id<PR_FIXED32_CAP&&pr_fixed32_slots[id].live,"dirty query slot");
    return pr_fixed32_slots[id].dirty;
}
int pr_fixed32_warm_clean(int id){
    pr_fixed32_root_check();
    F32_CHECK(id>=0&&id<PR_FIXED32_CAP,"clean slot");
    pr_fixed32_slot *s=&pr_fixed32_slots[id];
    F32_CHECK(s->live&&s->dirty&&Z_ISUNDEF(s->warm_fiber),"clean only dirty slot");
    pr_fixed32_warm_select(id);
    F32_CHECK(persistent_started&&persistent_http_idle&&!SG(server_context),"clean detached SAPI");
    volatile int good=1,recycle=0;
    zend_first_try {
        pr_native_http_restore_reuse(1,&recycle);
        pr_native_http_finalize(&good);
    } zend_catch { F32_CHECK(0,"deferred cleanup bailout"); } zend_end_try();
    s->warm_rc=pr_native_http_result(s->context.response,good,recycle,"deferred-cleanup");
    s->dirty=0;
    F32_CHECK(!SG(server_context),"clean logical SAPI detached");
    if(persistent_started){
        F32_CHECK(persistent_http_idle&&!EG(current_execute_data)&&!EG(active_fiber)&&!zend_fiber_switch_blocked(),"clean resident idle boundary");
        F32_CHECK(zend_mm_get_heap()!=pr_fixed32_root_heap,"clean distinct heap");
    }
    pr_fixed32_warm_root();
    return s->warm_rc;
}
int pr_fixed32_warm_end(int id){
    pr_fixed32_root_check();
    F32_CHECK(id>=0&&id<PR_FIXED32_CAP,"warm end slot");
    pr_fixed32_slot *s=&pr_fixed32_slots[id];
    F32_CHECK(s->live&&!s->dirty&&Z_ISUNDEF(s->warm_fiber),"warm completed slot");
    int rc=s->warm_rc;
    s->live=0;memset(&s->context,0,sizeof(s->context));
    pr_fixed32_epoch_drop_retired(id);
    return rc;
}
void pr_fixed32_warm_shutdown(void){
    pr_fixed32_root_check();
    pr_phase_dump();
    for(int id=0;id<PR_FIXED32_CAP;id++){
        if(!pr_fixed32_slots[id].created)continue;
        F32_CHECK(!pr_fixed32_slots[id].live,"warm drained slot");
        pr_fixed32_warm_select(id);
        pr_persistent_shutdown();
        pr_fixed32_warm_root();
    }
    if(pr_fixed32_reuse_fiber_stack){
        uint64_t hits=0;
        F32_CHECK(isekai_fiber_stack_drain(&hits),"warm Fiber stack mappings drained");
        fprintf(stderr,"ISEKAI_FIXED32_STACK_REUSE prewarmed=%u hits=%llu\n",
                pr_fixed32_prewarmed_fiber_stacks,(unsigned long long)hits);
        pr_fixed32_prewarmed_fiber_stacks=0;
        pr_fixed32_reuse_fiber_stack=false;
    }
    pr_fixed32_root_shutdown();
}
#endif

