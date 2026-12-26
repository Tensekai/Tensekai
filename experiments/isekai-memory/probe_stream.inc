/* The selected world owns this scope until its Fiber returns to the root.
 * The native socket descriptor belongs to the Rust frame, never to PHP. */
#include "main/php_output.h"
#include "main/php_streams.h"
#include "main/rfc1867.h"
#include "ext/standard/file.h"
#include "Zend/zend_smart_str.h"
#include <sys/socket.h>
extern int pr_snapshot_stream_start(void *,int,const unsigned char *,size_t);
extern int pr_snapshot_stream_budget(void *,size_t);
extern void pr_snapshot_stream_fail(void *);
typedef struct {
    void *transport;
    int fd,active,failed;
    zend_object *interruption;
    span input;
    size_t input_offset;
    sapi_request_info neutral_request;
    zend_string *input_method,*input_uri,*input_query,*input_type;
    zend_long resource_floor;
    php_stream_context *neutral_default_context;
    HashTable *shutdown_table;
    arena *world;
    sapi_headers_struct neutral_headers;
    unsigned char neutral_headers_sent;
    smart_str shutdown_output;
    zval cleanup;
    bool input_open,body_parsed,upload_progress,invoked,finished,finishing,cancelled,direct,stream_allowed;

} snapshot_stream;
static _Thread_local snapshot_stream *selected_stream;
static size_t (*snapshot_original_write)(const char *,size_t);

static size_t (*snapshot_original_read)(char *,size_t);
static zif_handler snapshot_original_parse_body;
/* Diagnostic branch only: paired wall and thread-CPU accounting.
 * Sample every 61st direct call, which rotates over K128 and 1024 phases.
 * No per-request logging; no change to session/restore semantics. */
enum {DIAG_SELECT,DIAG_PARAMETERS,DIAG_LIFECYCLE_BEGIN,DIAG_INPUT_BEGIN,DIAG_INVOKE_SETUP,DIAG_PHP_METADATA,DIAG_PHP_HANDLE,DIAG_PHP_TERMINATE,DIAG_PHP_RETURN,DIAG_PHP_ADAPTER,DIAG_RESPONSE_SHAPE,DIAG_SHUTDOWN,DIAG_RESOURCE_CALLBACK,DIAG_SESSION_FINISH,DIAG_HEADER_MERGE,DIAG_INVOKE_RETURN,DIAG_RESOURCE_SCAN,DIAG_INPUT_END,DIAG_MARSHAL,DIAG_RESTORE,DIAG_ROOT,DIAG_PHASES};
static const char *const diag_names[DIAG_PHASES]={"select","parameters","lifecycle_begin","input_begin","invoke_setup","php_metadata","php_handle","php_terminate","php_return","php_adapter","response_shape","shutdown","resource_callback","session_finish","header_merge","invoke_return","resource_scan","input_end","marshal","restore","root"};
static _Thread_local uint64_t diag_wall[DIAG_PHASES],diag_cpu[DIAG_PHASES],diag_last_wall,diag_last_cpu,diag_seq,diag_calls;
static _Thread_local bool diag_active;
static uint64_t diag_thread_ns(void){
    struct timespec t;
    CHECK(clock_gettime(CLOCK_THREAD_CPUTIME_ID,&t)==0,"diagnostic thread clock");
    return (uint64_t)t.tv_sec*1000000000ull+(uint64_t)t.tv_nsec;
}
static inline void diag_begin(bool direct){
    diag_active=direct&&((diag_seq++%61)==0);
    if(diag_active){diag_last_wall=ns();diag_last_cpu=diag_thread_ns();}
}
static inline void diag_mark(unsigned phase){
    if(!diag_active)return;
    uint64_t wall=ns(),cpu=diag_thread_ns();
    diag_wall[phase]+=wall-diag_last_wall;
    diag_cpu[phase]+=cpu-diag_last_cpu;
    diag_last_wall=wall;diag_last_cpu=cpu;
}
static void diag_end(void){
    if(diag_active){++diag_calls;diag_active=false;}
}
static void diag_report(unsigned owner){
    for(unsigned i=0;i<DIAG_PHASES;i++)fprintf(stderr,"TENSEKAI_FEATURE_PHASE owner=%u stage=%s samples=%llu wall_ns=%llu cpu_ns=%llu\n",
        owner,diag_names[i],(unsigned long long)diag_calls,(unsigned long long)diag_wall[i],(unsigned long long)diag_cpu[i]);
}
#include "probe_lifecycle.inc"

static size_t snapshot_input_read(char *buf,size_t len){
    snapshot_stream *s=selected_stream;
    if(!s||!s->input_open)return snapshot_original_read?snapshot_original_read(buf,len):0;
    size_t left=s->input.len-s->input_offset;
    if(len>left)len=left;
    if(len)memcpy(buf,s->input.ptr+s->input_offset,len);
    s->input_offset+=len;
    return len;
}
/* request_parse_body uses PHP's actual RFC1867 parser and upload registry.
 * A second parse must never replace a still-owned upload registry. */
static void ZEND_FASTCALL snapshot_parse_body(INTERNAL_FUNCTION_PARAMETERS){
    snapshot_stream *s=selected_stream;
    if(s&&s->input_open){
        if(s->body_parsed||SG(rfc1867_uploaded_files)){
            zend_throw_error(NULL,"Request body already parsed");
            RETURN_THROWS();
        }
        s->body_parsed=true;
    }
    snapshot_original_parse_body(INTERNAL_FUNCTION_PARAM_PASSTHRU);
}
static void snapshot_input_begin(snapshot_stream *s,span body,zval *params){
    CHECK(!s->input_open&&!SG(rfc1867_uploaded_files)&&!SG(request_info).request_body&&
          !SG(request_info).content_type_dup,"neutral snapshot input");
    s->neutral_request=SG(request_info);
    s->input=body;s->input_offset=0;s->input_open=true;
    s->resource_floor=EG(regular_list).nNextFreeElement;
    s->neutral_default_context=FG(default_context);
    ZVAL_UNDEF(&s->cleanup);
    snapshot_lifecycle_begin(s);
    diag_mark(DIAG_LIFECYCLE_BEGIN);
    s->input_method=zend_string_copy(Z_STR(params[0]));
    s->input_uri=zend_string_copy(Z_STR(params[1]));
    zval *query=zend_hash_str_find(Z_ARRVAL(params[4]),"QUERY_STRING",sizeof("QUERY_STRING")-1);
    zval *type=zend_hash_str_find(Z_ARRVAL(params[4]),"CONTENT_TYPE",sizeof("CONTENT_TYPE")-1);
    s->input_query=query?zend_string_copy(Z_STR_P(query)):NULL;
    s->input_type=type?zend_string_copy(Z_STR_P(type)):NULL;
    SG(request_info).request_method=ZSTR_VAL(s->input_method);
    SG(request_info).request_uri=ZSTR_VAL(s->input_uri);
    SG(request_info).query_string=s->input_query?ZSTR_VAL(s->input_query):NULL;
    SG(request_info).content_type=s->input_type?ZSTR_VAL(s->input_type):NULL;
    SG(request_info).content_length=(zend_long)body.len;
    SG(request_info).post_entry=NULL;
    SG(read_post_bytes)=0;SG(post_read)=0;
    s->upload_progress=PS(rfc1867_enabled);PS(rfc1867_enabled)=false;
}
static void snapshot_input_end(snapshot_stream *s){
    if(!s->input_open)return;
    /* Unlink every upload still owned by this request; moved files have
     * already been removed by PHP's move_uploaded_file implementation. */
    if(SG(rfc1867_uploaded_files))destroy_uploaded_files_hash();
    php_stream *body=SG(request_info).request_body;
    /* PHP lazily creates the request default stream context (e.g. file_put_contents).
     * Stock request shutdown destroys it through the resource list; a snapshot
     * must release that exact request-owned reference, not any other resource. */
    zend_resource *request_context=NULL;
    if(FG(default_context)!=s->neutral_default_context){
        CHECK(FG(default_context)&&!s->neutral_default_context,"snapshot default context replaced neutral state");
        request_context=FG(default_context)->res;
        CHECK(request_context&&request_context->type==php_le_stream_context()&&
              request_context->handle>=s->resource_floor,"snapshot default stream context ownership");
        zval *registered=zend_hash_index_find(&EG(regular_list),(zend_ulong)request_context->handle);
        CHECK(registered&&Z_TYPE_P(registered)==IS_RESOURCE&&Z_RES_P(registered)==request_context,
              "snapshot default stream context registered");
    }
    bool retained=false;
    zend_ulong index;zval *value;
    ZEND_HASH_FOREACH_NUM_KEY_VAL(&EG(regular_list),index,value){
        if(index<(zend_ulong)s->resource_floor||Z_TYPE_P(value)!=IS_RESOURCE||Z_RES_P(value)->type<0)continue;
        zend_resource *resource=Z_RES_P(value);
        if(resource==request_context)continue;
        if(body&&(resource->type==php_file_le_stream()||resource->type==php_file_le_pstream())){
            php_stream *stream=resource->ptr;
            if(stream&&(stream==body||stream->enclosing_stream==body))continue;
        }
        const char *resource_type=zend_rsrc_list_get_rsrc_type(resource);
        fprintf(stderr,"TENSEKAI_SNAPSHOT_RETAINED_RESOURCE world=%d handle=%lu type=%s refcount=%u cancelled=%d\n",
                *(int *)SG(server_context),(unsigned long)index,resource_type?resource_type:"unknown",GC_REFCOUNT(resource),(int)s->cancelled);
        retained=true;
    }ZEND_HASH_FOREACH_END();
    diag_mark(DIAG_RESOURCE_SCAN);
    if(body){SG(request_info).request_body=NULL;php_stream_close(body);}
    if(request_context){
        CHECK(GC_REFCOUNT(request_context)==1,"snapshot default stream context retained by application");
        php_stream_context *context=request_context->ptr;
        CHECK(context&&!context->notifier&&Z_TYPE(context->options)==IS_ARRAY&&
              zend_hash_num_elements(Z_ARRVAL(context->options))==0,"snapshot default stream context has unsupported options");
        FG(default_context)=s->neutral_default_context;
        CHECK(zend_list_delete(request_context)==SUCCESS,"snapshot default stream context released");
    }
    if(SG(request_info).content_type_dup)efree(SG(request_info).content_type_dup);
    SG(request_info)=s->neutral_request;
    PS(rfc1867_enabled)=s->upload_progress;
    zend_string_release(s->input_method);zend_string_release(s->input_uri);
    if(s->input_query)zend_string_release(s->input_query);
    if(s->input_type)zend_string_release(s->input_type);
    s->input_open=false;s->input=(span){0};
    snapshot_lifecycle_end(s);
    CHECK(!retained,"snapshot request retained a native resource");
}


static size_t snapshot_stream_write(const char *buf,size_t len){
    snapshot_stream *s=selected_stream;
    if(!s)return snapshot_original_write(buf,len);
    if(s->finishing&&(s->cancelled||s->failed))return len;
    if(s->finishing&&s->fd<0){
        size_t used=s->shutdown_output.s?ZSTR_LEN(s->shutdown_output.s):0;
        if(len>16u*1024u*1024u-used){s->failed=1;return len;}
        smart_str_appendl(&s->shutdown_output,buf,len);return len;
    }
    if(!s->active){
        s->failed=1;pr_snapshot_stream_fail(s->transport);return 0;
    }
    if(!s->failed&&pr_isekai_wait_active()&&pr_snapshot_stream_budget(s->transport,len)){
        size_t off=0;
        while(off<len&&pr_snapshot_stream_budget(s->transport,0)){
            ssize_t n=send(s->fd,buf+off,len-off,MSG_NOSIGNAL|MSG_DONTWAIT);
            if(n>0){off+=(size_t)n;continue;}
            if(n<0&&errno==EINTR)continue;
            if(n<0&&(errno==EAGAIN||errno==EWOULDBLOCK)&&
               pr_isekai_wait_fd(s->fd,5000,PR_WAIT_WRITE)==1)continue;
            break;
        }
        if(off==len)return len;
    }
    s->failed=1;
    pr_snapshot_stream_fail(s->transport);
    if(s->finishing)return len;
    if(!EG(exception)){
        zend_throw_exception(zend_ce_exception,"Snapshot response interrupted",0);
        if(EG(exception)){
            if(s->interruption)OBJ_RELEASE(s->interruption);
            s->interruption=EG(exception);
            GC_ADDREF(s->interruption);
        }
    }
    return 0;
}

ZEND_BEGIN_ARG_WITH_RETURN_TYPE_INFO_EX(arginfo_snapshot_stream,0,3,_IS_BOOL,0)
    ZEND_ARG_TYPE_INFO(0,status,IS_LONG,0)
    ZEND_ARG_TYPE_INFO(0,headers,IS_ARRAY,0)
    ZEND_ARG_CALLABLE_INFO(0,content,0)
ZEND_END_ARG_INFO()
PHP_FUNCTION(tensekai_snapshot_stream){
    zend_long status;
    zval *headers,*content;
    ZEND_PARSE_PARAMETERS_START(3,3)
        Z_PARAM_LONG(status)
        Z_PARAM_ARRAY(headers)
        Z_PARAM_ZVAL(content)
    ZEND_PARSE_PARAMETERS_END();
    snapshot_stream *s=selected_stream;
    if(s&&!s->stream_allowed){s->failed=1;RETURN_FALSE;}
    if(!s||!s->transport||s->active||s->failed||s->fd>=0||
       !pr_isekai_wait_active()||php_output_get_level()!=0||
       status<200||status>599||status==204||status==205||status==304||
       !zend_is_callable(content,0,NULL)){
        zend_throw_error(NULL,"Snapshot streaming unavailable in this request");
        RETURN_THROWS();
    }
    SG(sapi_headers).http_response_code=(int)status;
    if(sapi_send_headers()==FAILURE&&!EG(exception))zend_throw_error(NULL,"Snapshot native headers failed");
    if(EG(exception))RETURN_THROWS();
    status=SG(sapi_headers).http_response_code;
    zval merged;snapshot_merge_headers(headers,&merged);
    unsigned char lines[16384];size_t used=0;
    zval *pair;
    ZEND_HASH_FOREACH_VAL(Z_ARRVAL(merged),pair){
        zval *k,*v;
        if(Z_TYPE_P(pair)!=IS_ARRAY||
           !(k=zend_hash_index_find(Z_ARRVAL_P(pair),0))||
           !(v=zend_hash_index_find(Z_ARRVAL_P(pair),1))||
           Z_TYPE_P(k)!=IS_STRING||Z_TYPE_P(v)!=IS_STRING||
           !Z_STRLEN_P(k)||Z_STRLEN_P(k)>sizeof(lines)-used||
           Z_STRLEN_P(v)>sizeof(lines)-used-Z_STRLEN_P(k)||
           sizeof(lines)-used-Z_STRLEN_P(k)-Z_STRLEN_P(v)<2||
           memchr(Z_STRVAL_P(k),':',Z_STRLEN_P(k))||
           strpbrk(Z_STRVAL_P(k),"\r\n")||strpbrk(Z_STRVAL_P(v),"\r\n")||
           memchr(Z_STRVAL_P(k),0,Z_STRLEN_P(k))||memchr(Z_STRVAL_P(v),0,Z_STRLEN_P(v))){
            zval_ptr_dtor(&merged);
            zend_throw_error(NULL,"Invalid snapshot stream header");
            RETURN_THROWS();
        }
        memcpy(lines+used,Z_STRVAL_P(k),Z_STRLEN_P(k));used+=Z_STRLEN_P(k);
        lines[used++]=':';
        memcpy(lines+used,Z_STRVAL_P(v),Z_STRLEN_P(v));used+=Z_STRLEN_P(v);
        lines[used++]='\n';
    }ZEND_HASH_FOREACH_END();
    zval_ptr_dtor(&merged);
    s->fd=pr_snapshot_stream_start(s->transport,(int)status,lines,used);
    if(s->fd<0)RETURN_FALSE;
    s->active=1;
    zval result;ZVAL_UNDEF(&result);
    zend_result ok=call_user_function(EG(function_table),NULL,content,&result,0,NULL);
    s->active=0;
    if(!Z_ISUNDEF(result))zval_ptr_dtor(&result);
    if(s->interruption){
        if(EG(exception)==s->interruption)zend_clear_exception();
        OBJ_RELEASE(s->interruption);s->interruption=NULL;
    }
    CHECK(php_output_get_level()==0,"snapshot stream output boundary");
    if(ok!=SUCCESS||EG(exception)){
        s->failed=1;pr_snapshot_stream_fail(s->transport);
    }
    if(EG(exception))RETURN_THROWS();
    RETURN_BOOL(!s->failed);
}
ZEND_BEGIN_ARG_WITH_RETURN_TYPE_INFO_EX(arginfo_snapshot_cleanup,0,1,_IS_BOOL,0)
    ZEND_ARG_OBJ_INFO(0,callback,Closure,0)
ZEND_END_ARG_INFO()
PHP_FUNCTION(tensekai_snapshot_cleanup){
    zval *callback;
    ZEND_PARSE_PARAMETERS_START(1,1)
        Z_PARAM_OBJECT_OF_CLASS(callback,zend_ce_closure)
    ZEND_PARSE_PARAMETERS_END();
    snapshot_stream *s=selected_stream;
    if(!s||!s->invoked||s->finishing||s->finished||!Z_ISUNDEF(s->cleanup)){
        zend_throw_error(NULL,"Snapshot cleanup registration closed");RETURN_THROWS();
    }
    ZVAL_COPY(&s->cleanup,callback);
    RETURN_TRUE;
}
ZEND_BEGIN_ARG_INFO_EX(arginfo_snapshot_invoke,0,0,5)
    ZEND_ARG_TYPE_INFO(0,method,IS_STRING,0)
    ZEND_ARG_TYPE_INFO(0,uri,IS_STRING,0)
    ZEND_ARG_TYPE_INFO(0,body,IS_STRING,0)
    ZEND_ARG_TYPE_INFO(0,headers,IS_ARRAY,0)
    ZEND_ARG_TYPE_INFO(0,server,IS_ARRAY,0)
ZEND_END_ARG_INFO()
PHP_FUNCTION(tensekai_snapshot_invoke){
    zval *args[5];
    ZEND_PARSE_PARAMETERS_START(5,5)
        Z_PARAM_ZVAL(args[0])
        Z_PARAM_ZVAL(args[1])
        Z_PARAM_ZVAL(args[2])
        Z_PARAM_ZVAL(args[3])
        Z_PARAM_ZVAL(args[4])
    ZEND_PARSE_PARAMETERS_END();
    snapshot_stream *s=selected_stream;
    if(!s||!s->input_open||s->invoked||(!pr_isekai_wait_active()&&!(s->direct&&!EG(active_fiber)))){
        zend_throw_error(NULL,"Snapshot invocation unavailable");RETURN_THROWS();
    }
    s->invoked=true;
    zval params[5];
    for(unsigned i=0;i<5;i++)ZVAL_COPY(&params[i],args[i]);
    diag_mark(DIAG_INVOKE_SETUP);
    zend_result called=call_user_function(EG(function_table),NULL,&s->world->callable,return_value,5,params);
    diag_mark(DIAG_PHP_ADAPTER);
    for(unsigned i=0;i<5;i++)zval_ptr_dtor(&params[i]);
    bool unwind=EG(exception)&&zend_is_unwind_exit(EG(exception));
    if(unwind){zend_clear_exception();EG(exit_status)=0;}
    bool application_error=EG(exception)!=NULL||(called!=SUCCESS&&!unwind);
    if(application_error){
        s->failed=1;pr_snapshot_stream_fail(s->transport);
        zend_exception_save();
    }
    if(Z_TYPE_P(return_value)!=IS_ARRAY){
        if(!Z_ISUNDEF_P(return_value))zval_ptr_dtor(return_value);
        array_init_size(return_value,3);
        add_next_index_long(return_value,application_error?500:SG(sapi_headers).http_response_code);
        zval headers;array_init(&headers);add_next_index_zval(return_value,&headers);
        add_next_index_string(return_value,"");
    }
    SEPARATE_ARRAY(return_value);
    zval *status=zend_hash_index_find(Z_ARRVAL_P(return_value),0);
    zval *headers=zend_hash_index_find(Z_ARRVAL_P(return_value),1);
    zval *body=zend_hash_index_find(Z_ARRVAL_P(return_value),2);
    CHECK(status&&Z_TYPE_P(status)==IS_LONG&&headers&&Z_TYPE_P(headers)==IS_ARRAY&&
          body&&Z_TYPE_P(body)==IS_STRING,"snapshot lifecycle response");
    if(s->fd<0&&!SG(headers_sent))SG(sapi_headers).http_response_code=(int)Z_LVAL_P(status);
    diag_mark(DIAG_RESPONSE_SHAPE);
    s->finishing=true;s->active=s->fd>=0;
    if(BG(user_shutdown_function_names))zend_hash_apply(BG(user_shutdown_function_names),snapshot_shutdown_entry);
    if(EG(exception)&&zend_is_unwind_exit(EG(exception))){zend_clear_exception();EG(exit_status)=0;}
    if(EG(exception)){s->failed=1;pr_snapshot_stream_fail(s->transport);}
    php_free_shutdown_functions();
    BG(user_shutdown_function_names)=s->shutdown_table;
    if(s->fd<0&&!s->failed&&!EG(exception)&&sapi_send_headers()==FAILURE)s->failed=1;

    diag_mark(DIAG_SHUTDOWN);
    // Run the adapter's resource release once, after the last shutdown
    // callback has had access to the application and its request globals.
    zend_object *shutdown_error=EG(exception);EG(exception)=NULL;
    if(!Z_ISUNDEF(s->cleanup)){
        zval ignored;ZVAL_UNDEF(&ignored);
        if(call_user_function(EG(function_table),NULL,&s->cleanup,&ignored,0,NULL)!=SUCCESS)s->failed=1;
        if(!Z_ISUNDEF(ignored))zval_ptr_dtor(&ignored);
        zval_ptr_dtor(&s->cleanup);ZVAL_UNDEF(&s->cleanup);
    }
    if(shutdown_error){
        if(EG(exception))OBJ_RELEASE(shutdown_error);
        else EG(exception)=shutdown_error;
    }
    if(s->direct&&pr_isekai_direct_cancelled())s->cancelled=true;
    bool live=!application_error&&!s->cancelled&&!s->failed&&!EG(exception);
    bool headers_sent=SG(headers_sent);
    // Session save/abort runs after shutdown callbacks and exactly once.
    zend_object *cleanup_error=EG(exception);EG(exception)=NULL;
    diag_mark(DIAG_RESOURCE_CALLBACK);
    bool session_ok=snapshot_session_finish(s,live);
    if(cleanup_error){
        if(EG(exception))OBJ_RELEASE(cleanup_error);
        else EG(exception)=cleanup_error;
    }
    SG(headers_sent)=headers_sent;
    if(!session_ok){s->failed=1;pr_snapshot_stream_fail(s->transport);}
    diag_mark(DIAG_SESSION_FINISH);
    if(s->fd<0&&!s->failed){
        if(sapi_send_headers()==FAILURE||EG(exception)){s->failed=1;}
        else{
            zval merged;snapshot_merge_headers(headers,&merged);
            zend_hash_index_update(Z_ARRVAL_P(return_value),1,&merged);
            Z_LVAL_P(status)=SG(sapi_headers).http_response_code;
            if(s->shutdown_output.s){
                size_t a=Z_STRLEN_P(body),b=ZSTR_LEN(s->shutdown_output.s);
                if(b>16u*1024u*1024u||a>16u*1024u*1024u-b)s->failed=1;
                else{
                    zend_string *combined=zend_string_alloc(a+b,0);
                    memcpy(ZSTR_VAL(combined),Z_STRVAL_P(body),a);
                    memcpy(ZSTR_VAL(combined)+a,ZSTR_VAL(s->shutdown_output.s),b);
                    ZSTR_VAL(combined)[a+b]=0;zval_ptr_dtor(body);ZVAL_STR(body,combined);
                }
            }
        }
    }
    diag_mark(DIAG_HEADER_MERGE);
    s->active=0;s->finishing=false;s->finished=true;
    if(application_error)zend_exception_restore();
    if(EG(exception))RETURN_THROWS();
    CHECK(session_ok,"snapshot files session cleanup");
    CHECK(php_output_get_level()==0,"snapshot shutdown output boundary");
}
/* Registration belongs to the selected neutral world and is closed before
 * capture. The ordinary Composer entrypoint supplies the callback once. */
static _Thread_local arena *snapshot_registration_target;
ZEND_BEGIN_ARG_WITH_RETURN_TYPE_INFO_EX(arginfo_snapshot_registration,0,0,_IS_BOOL,0)
ZEND_END_ARG_INFO()
ZEND_BEGIN_ARG_WITH_RETURN_TYPE_INFO_EX(arginfo_snapshot_register,0,1,_IS_BOOL,0)
    ZEND_ARG_OBJ_INFO(0,callback,Closure,0)
ZEND_END_ARG_INFO()
PHP_FUNCTION(tensekai_snapshot_registration){
    ZEND_PARSE_PARAMETERS_NONE();
    RETURN_BOOL(snapshot_registration_target!=NULL);
}
PHP_FUNCTION(tensekai_snapshot_register){
    zval *callback;
    ZEND_PARSE_PARAMETERS_START(1,1)
        Z_PARAM_OBJECT_OF_CLASS(callback,zend_ce_closure)
    ZEND_PARSE_PARAMETERS_END();
    arena *target=snapshot_registration_target;
    if(!target||!Z_ISUNDEF(target->callable)||EG(active_fiber)){
        zend_throw_error(NULL,"Snapshot registration is closed");
        RETURN_THROWS();
    }
    ZVAL_COPY(&target->callable,callback);
    snapshot_registration_target=NULL;
    RETURN_TRUE;
}
ZEND_BEGIN_ARG_WITH_RETURN_TYPE_INFO_EX(arginfo_diag_mark,0,1,IS_VOID,0)
    ZEND_ARG_TYPE_INFO(0,stage,IS_LONG,0)
ZEND_END_ARG_INFO()
PHP_FUNCTION(tensekai_diagnostic_mark){
    zend_long stage;
    ZEND_PARSE_PARAMETERS_START(1,1)
        Z_PARAM_LONG(stage)
    ZEND_PARSE_PARAMETERS_END();
    if(stage>=0&&stage<=3){
        static const unsigned ids[]={DIAG_PHP_METADATA,DIAG_PHP_HANDLE,DIAG_PHP_TERMINATE,DIAG_PHP_RETURN};
        diag_mark(ids[stage]);
    }
}
static const zend_function_entry snapshot_stream_functions[]={
    PHP_FE(tensekai_diagnostic_mark,arginfo_diag_mark)
    PHP_FE(tensekai_snapshot_stream,arginfo_snapshot_stream)
    PHP_FE(tensekai_snapshot_invoke,arginfo_snapshot_invoke)
    PHP_FE(tensekai_snapshot_cleanup,arginfo_snapshot_cleanup)
    PHP_FE(tensekai_snapshot_registration,arginfo_snapshot_registration)
    PHP_FE(tensekai_snapshot_register,arginfo_snapshot_register)
    PHP_FE_END
};
static bool snapshot_stream_enabled;
static void snapshot_stream_seed(void){
    CHECK(!snapshot_registration_target&&SG(server_context),"snapshot seed boundary");
    int id=*(int *)SG(server_context);
    CHECK(id>=0&&id<(int)(sizeof(worlds)/sizeof(worlds[0])),"snapshot registration world");
    snapshot_registration_target=&worlds[id];
    CHECK(zend_register_functions(NULL,snapshot_stream_functions,CG(function_table),MODULE_TEMPORARY)==SUCCESS,"snapshot stream functions");
}
