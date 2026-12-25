/* The selected world owns this scope until its Fiber returns to the root.
 * The native socket descriptor belongs to the Rust frame, never to PHP. */
#include "main/php_output.h"
#include "main/php_streams.h"
#include "main/rfc1867.h"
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
    uint32_t shutdown_count;
    HashTable *shutdown_table;
    bool input_open,body_parsed,upload_progress;

} snapshot_stream;
static _Thread_local snapshot_stream *selected_stream;
static size_t (*snapshot_original_write)(const char *,size_t);

static size_t (*snapshot_original_read)(char *,size_t);
static zif_handler snapshot_original_parse_body;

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
    s->shutdown_table=BG(user_shutdown_function_names);
    s->shutdown_count=s->shutdown_table?zend_hash_num_elements(s->shutdown_table):0;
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
    bool retained=false;
    zend_ulong index;zval *value;
    ZEND_HASH_FOREACH_NUM_KEY_VAL(&EG(regular_list),index,value){
        if(index<(zend_ulong)s->resource_floor||Z_TYPE_P(value)!=IS_RESOURCE||Z_RES_P(value)->type<0)continue;
        zend_resource *resource=Z_RES_P(value);
        if(body&&(resource->type==php_file_le_stream()||resource->type==php_file_le_pstream())){
            php_stream *stream=resource->ptr;
            if(stream&&(stream==body||stream->enclosing_stream==body))continue;
        }
        retained=true;
    }ZEND_HASH_FOREACH_END();
    if(body){SG(request_info).request_body=NULL;php_stream_close(body);}
    if(SG(request_info).content_type_dup)efree(SG(request_info).content_type_dup);
    SG(request_info)=s->neutral_request;
    PS(rfc1867_enabled)=s->upload_progress;
    zend_string_release(s->input_method);zend_string_release(s->input_uri);
    if(s->input_query)zend_string_release(s->input_query);
    if(s->input_type)zend_string_release(s->input_type);
    s->input_open=false;s->input=(span){0};
    bool session_active=PS(session_status)==php_session_active;
    if(session_active)php_session_flush(0);
    CHECK(!session_active,"snapshot request retained a native session");
    CHECK(BG(user_shutdown_function_names)==s->shutdown_table&&
          (!s->shutdown_table||zend_hash_num_elements(s->shutdown_table)==s->shutdown_count),
          "snapshot request retained a shutdown callback");
    CHECK(!retained,"snapshot request retained a native resource");
}


static size_t snapshot_stream_write(const char *buf,size_t len){
    snapshot_stream *s=selected_stream;
    if(!s)return snapshot_original_write(buf,len);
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
    if(!s||!s->transport||s->active||s->failed||s->fd>=0||
       !pr_isekai_wait_active()||php_output_get_level()!=0||
       status<200||status>599||status==204||status==205||status==304||
       !zend_is_callable(content,0,NULL)){
        zend_throw_error(NULL,"Snapshot streaming unavailable in this request");
        RETURN_THROWS();
    }
    unsigned char lines[16384];size_t used=0;
    zval *pair;
    ZEND_HASH_FOREACH_VAL(Z_ARRVAL_P(headers),pair){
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
            zend_throw_error(NULL,"Invalid snapshot stream header");
            RETURN_THROWS();
        }
        memcpy(lines+used,Z_STRVAL_P(k),Z_STRLEN_P(k));used+=Z_STRLEN_P(k);
        lines[used++]=':';
        memcpy(lines+used,Z_STRVAL_P(v),Z_STRLEN_P(v));used+=Z_STRLEN_P(v);
        lines[used++]='\n';
    }ZEND_HASH_FOREACH_END();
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
static const zend_function_entry snapshot_stream_functions[]={
    PHP_FE(tensekai_snapshot_stream,arginfo_snapshot_stream)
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
