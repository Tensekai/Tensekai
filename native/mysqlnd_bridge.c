#include <php.h>
#include <main/php_streams.h>
#include <ext/mysqlnd/mysqlnd.h>
#include <ext/mysqlnd/mysqlnd_ext_plugin.h>
#include <ext/mysqlnd/mysqlnd_structs.h>
#include <ext/mysqlnd/mysqlnd_priv.h>
#include <ext/mysqlnd/mysqlnd_connection.h>
#include <ext/mysqlnd/mysqlnd_charset.h>
#include <ext/mysqlnd/mysqlnd_alloc.h>
#include <stdint.h>
#include <sys/types.h>
#include <stdlib.h>

extern int pr_mysql_native_enabled(void);
extern int pr_mysql_native_matches(const uint8_t *,size_t);
extern void *pr_mysql_native_open(void);
extern ssize_t pr_mysql_native_read(void *,uint8_t *,size_t);
extern ssize_t pr_mysql_native_write(void *,const uint8_t *,size_t);
extern void pr_mysql_native_close(void *);
typedef struct {
    uint32_t thread_id;
    uint16_t status;
    unsigned char version[128];
} pr_backend_meta;
extern int pr_mysql_native_direct_enabled(void);
extern int pr_mysql_native_mysqli_scoped(void);
extern size_t pr_mysql_native_select(const uint8_t *,size_t,const uint8_t *,size_t,const uint8_t *,size_t);
extern void *pr_mysql_native_open_authenticated(size_t,const uint8_t *,size_t,const uint8_t *,size_t,const uint8_t *,size_t,pr_backend_meta *,int *,int,void **);
extern int pr_mysql_native_acquire_fd(void *);
extern void *pr_mysql_native_acquire_finish(void *,pr_backend_meta *);
extern void pr_mysql_native_acquire_cancel(void *);
/* Unlike VIO, mysqlnd_conn_data_set_methods retains the pointer, not a
   copy. Both tables must outlive all mysqlnd objects and PHP workers. */
static MYSQLND_CLASS_METHODS_TYPE(mysqlnd_conn_data) *original_conn;
static MYSQLND_CLASS_METHODS_TYPE(mysqlnd_conn_data) native_conn;
static int direct_installed;

static MYSQLND_CLASS_METHODS_TYPE(mysqlnd_vio) original;
static int installed;
static int scoped_mode;
static int probe_tracking;
void pr_mysqlnd_probe_tracking_enable(void){probe_tracking=1;}
static _Thread_local unsigned active_leases;
/* Scope zero preserves the original synchronous accounting. The scheduler
 * holds the physical lease in its original detached world, and may not
 * close another world's stream. Match identity, not just a global count. */
enum { MYSQL_PROBE_SCOPE_COUNT=5, MYSQL_PROBE_SCOPE_LEASES=64 };
static _Thread_local unsigned probe_scope;
static _Thread_local void *probe_world_leases[MYSQL_PROBE_SCOPE_COUNT][MYSQL_PROBE_SCOPE_LEASES];
void pr_mysqlnd_probe_scope(unsigned scope){
    if(scope>=MYSQL_PROBE_SCOPE_COUNT||(!probe_tracking&&scope))abort();
    probe_scope=scope;
}
unsigned pr_mysqlnd_active_leases(void){
    if(!probe_scope)return active_leases;
    unsigned n=0;
    for(unsigned i=0;i<MYSQL_PROBE_SCOPE_LEASES;i++)n+=probe_world_leases[probe_scope][i]!=NULL;
    return n;
}
static void mysql_lease_acquired(void *handle){
    if(!scoped_mode&&!probe_tracking)return;
    if(!probe_scope){++active_leases;return;}
    for(unsigned i=0;i<MYSQL_PROBE_SCOPE_LEASES;i++){
        if(!probe_world_leases[probe_scope][i]){
            probe_world_leases[probe_scope][i]=handle;
            return;
        }
    }
    abort();
}
static void mysql_lease_released(void *handle){
    if(!handle)abort();
    if(!scoped_mode&&!probe_tracking)return;
    if(!probe_scope){if(!active_leases)abort();--active_leases;return;}
    for(unsigned i=0;i<MYSQL_PROBE_SCOPE_LEASES;i++){
        if(probe_world_leases[probe_scope][i]==handle){
            probe_world_leases[probe_scope][i]=NULL;
            return;
        }
    }
    abort();
}
/* mysqli_init uses mysqlnd's persistent allocator even for noncached
 * connections. Never grant this exception to a PDO persistent object. */
static bool scoped_mysqli_call(void){
    zend_execute_data *frame=EG(current_execute_data);
    return scoped_mode &&
        zend_ini_long("mysqli.allow_persistent",sizeof("mysqli.allow_persistent")-1,0)==0 &&
        frame && frame->func && frame->func->type==ZEND_INTERNAL_FUNCTION &&
        frame->func->internal_function.module &&
        !strcmp(frame->func->internal_function.module->name,"mysqli");
}

static ssize_t native_write(php_stream *s,const char *p,size_t n) {
    return pr_mysql_native_write(s->abstract,(const uint8_t *)p,n);
}
#include "Zend/zend_fibers.h"
#include "Zend/zend_interfaces.h"
#include <stdlib.h>

#include "isekai_wait.h"
extern int pr_mysql_native_wait_target(void *,int *,uint64_t *);
extern void pr_mysql_native_wait_cancel(void *);

/* Scheduler-owned Fiber only. Never suspend a nested application Fiber,
 * Classic execution, bootstrap, or a cancellation unwind. */
static _Thread_local zend_fiber *mysql_wait_owner;
static _Thread_local int mysql_wait_enabled=-1;
void pr_mysql_wait_scope(zend_fiber *owner){
    if(mysql_wait_enabled<0){
        const char *mode=getenv("PHRUNNER_NATIVE_MYSQL_FIBER_WAIT");
        mysql_wait_enabled=mode && strcmp(mode,"1")==0;
    }
    mysql_wait_owner=owner;
}

static ssize_t native_read(php_stream *s,char *p,size_t n) {
    // The scheduler retains the world and its exclusive physical lease.
    if(n && mysql_wait_enabled==1 && mysql_wait_owner && !EG(exception)
        && EG(active_fiber)==mysql_wait_owner && !zend_fiber_switch_blocked()){
        int fd;uint64_t ms;
        while(pr_mysql_native_wait_target(s->abstract,&fd,&ms)){
            int ready=pr_isekai_wait_fd(fd,ms,PR_WAIT_READ);
            if(ready==0)break; /* no qualified scheduler owner */
            if(ready<0){
                pr_mysql_native_wait_cancel(s->abstract);
                s->eof=1;
                return -1;
            }
        }
    }
    ssize_t k=pr_mysql_native_read(s->abstract,(uint8_t *)p,n);
    if(k<=0) s->eof=1;
    return k;
}
static int native_close(php_stream *s,int close_handle) {
    (void)close_handle;
    void *h=s->abstract;s->abstract=NULL;
    mysql_lease_released(h);
    pr_mysql_native_close(h);return 0;
}
static int native_flush(php_stream *s){(void)s;return 0;}
static const php_stream_ops native_ops={
    native_write,native_read,native_close,native_flush,
    "PHrunner native MySQL",NULL,NULL,NULL,NULL
};
static php_stream *native_stream(void *h){
    php_stream *s=php_stream_alloc(&native_ops,h,NULL,"r+");
    if(!s){pr_mysql_native_close(h);return NULL;}
    /* Same resource-list ownership transfer used by mysqlnd's normal
       nonpersistent stream path: VIO owns it until close_stream. */
    if(s->res){
        dtor_func_t old=EG(regular_list).pDestructor;
        EG(regular_list).pDestructor=NULL;
        zend_hash_index_del(&EG(regular_list),s->res->handle);
        EG(regular_list).pDestructor=old;
        efree(s->res);s->res=NULL;
    }
    s->flags|=PHP_STREAM_FLAG_NO_SEEK|PHP_STREAM_FLAG_NO_BUFFER|PHP_STREAM_FLAG_SUPPRESS_ERRORS;
    mysql_lease_acquired(h);
    return s;
}
static php_stream *native_open(MYSQLND_VIO * const vio,const MYSQLND_CSTRING scheme,
    const bool persistent,MYSQLND_STATS * const stats,MYSQLND_ERROR_INFO * const err)
{
    if(!pr_mysql_native_matches((const uint8_t *)scheme.s,scheme.l))
        return original.open_tcp_or_unix(vio,scheme,persistent,stats,err);
    /* No native persistent mysqlnd/PDO object, SSL downgrade, or silent
       fallback for the intercepted address. Other endpoints are unchanged. */
    if(persistent || vio->data->options.ssl_key || vio->data->options.ssl_cert ||
       vio->data->options.ssl_ca || vio->data->options.ssl_capath ||
       vio->data->options.ssl_cipher || vio->data->options.ssl_verify_peer != MYSQLND_SSL_PEER_DEFAULT) {
        SET_CLIENT_ERROR(err,CR_CONNECTION_ERROR,UNKNOWN_SQLSTATE,"Unsupported native MySQL transport options");
        return NULL;
    }
    void *h=pr_mysql_native_open();
    if(!h){SET_CLIENT_ERROR(err,CR_CONNECTION_ERROR,UNKNOWN_SQLSTATE,"Native MySQL admission failed");return NULL;}
    return native_stream(h);
}
static void native_post_connect(MYSQLND_VIO * const vio,const MYSQLND_CSTRING scheme,
    MYSQLND_STATS * const stats,MYSQLND_ERROR_INFO * const err)
{
    php_stream *s=vio->data->m.get_stream(vio);
    /* Stock TCP option handler casts stream->abstract to php_netstream_data_t.
       The custom stream stores an opaque Rust handle, never make that cast. */
    if(s && s->ops==&native_ops) return;
    original.post_connect_set_opt(vio,scheme,stats,err);
}
static enum_func_status native_enable_ssl(MYSQLND_VIO * const vio) {
    php_stream *s=vio->data->m.get_stream(vio);
    if(s && s->ops==&native_ops)return FAIL;
    return original.enable_ssl(vio);
}
/* The PHP 8.5 connect_handshake hook initializes only request-local
   mysqlnd fields normally populated by the greeting/authentication path.
   The stock outer connect() still owns scheme/host info, state transition,
   init commands, statistics and error cleanup. */
static enum_func_status native_handshake(MYSQLND_CONN_DATA *conn,
    const MYSQLND_CSTRING * const scheme,const MYSQLND_CSTRING * const username,
    const MYSQLND_CSTRING * const password,const MYSQLND_CSTRING * const database,
    const unsigned int flags)
{
    size_t profile=pr_mysql_native_select((const uint8_t *)scheme->s,scheme->l,(const uint8_t *)username->s,username->l,(const uint8_t *)database->s,database->l);
    if(!profile)
        return original_conn->connect_handshake(conn,scheme,username,password,database,flags);
    MYSQLND_VIO *vio=conn->vio;
    const MYSQLND_CHARSET *charset=mysqlnd_find_charset_nr(45);
    if(conn->options->charset_name)
        charset=mysqlnd_find_charset_name(conn->options->charset_name);
    /* MYSQLND_CAPABILITIES includes LOCAL_FILES and PDO requests
       MULTI_STATEMENTS by default. Neither is advertised/enabled by
       our restricted backend, as in the previous wire implementation.
       Reject options that would change framing or affected-row semantics. */
    const unsigned int allowed=MYSQLND_CAPABILITIES|CLIENT_CONNECT_WITH_DB|CLIENT_CONNECT_ATTRS|CLIENT_MULTI_STATEMENTS;
    bool scoped=scoped_mysqli_call();
    if((conn->persistent && !scoped) || (database->l==0 && !scoped) || !charset || charset->nr!=45 ||
       (flags & ~allowed) ||
       vio->data->options.ssl_key || vio->data->options.ssl_cert ||
       vio->data->options.ssl_ca || vio->data->options.ssl_capath ||
       vio->data->options.ssl_cipher || vio->data->options.ssl_passphrase ||
       vio->data->options.ssl_verify_peer != MYSQLND_SSL_PEER_DEFAULT) {
        SET_CLIENT_ERROR(conn->error_info,CR_CONNECTION_ERROR,UNKNOWN_SQLSTATE,"Unsupported native MySQL handshake options");
        return FAIL;
    }
    pr_backend_meta meta={0};int err=2002;void *pending=NULL;
    const int cooperative=pr_isekai_cooperative_acquire();
    void *h=pr_mysql_native_open_authenticated(profile,
        (const uint8_t *)username->s,username->l,
        (const uint8_t *)password->s,password->l,
        (const uint8_t *)database->s,database->l,&meta,&err,cooperative,&pending);
    if(pending){
        if(pr_isekai_wait_fd(pr_mysql_native_acquire_fd(pending),5000,PR_WAIT_READ)==1){
            h=pr_mysql_native_acquire_finish(pending,&meta);
        }else{pr_mysql_native_acquire_cancel(pending);}
    }
    if(!h){
        if(err==1045){SET_CLIENT_ERROR(conn->error_info,1045,"28000","Access denied");}
        else{SET_CLIENT_ERROR(conn->error_info,CR_CONNECTION_ERROR,UNKNOWN_SQLSTATE,"Native MySQL lease unavailable");}
        return FAIL;
    }
    php_stream *stream=native_stream(h);
    if(!stream){SET_CLIENT_ERROR(conn->error_info,CR_CONNECTION_ERROR,UNKNOWN_SQLSTATE,"Native MySQL stream allocation failed");return FAIL;}
    vio->data->m.close_stream(vio,conn->stats,conn->error_info);
    if(PASS!=vio->data->m.set_stream(vio,stream)){
        php_stream_free(stream,PHP_STREAM_FREE_CLOSE|PHP_STREAM_FREE_RSRC_DTOR);
        return FAIL;
    }
    conn->protocol_frame_codec->data->m.reset(conn->protocol_frame_codec,conn->stats,conn->error_info);
    conn->thread_id=meta.thread_id;
    conn->protocol_version=10;
    conn->server_version=mnd_pestrdup((const char *)meta.version,conn->persistent);
    conn->charset=charset;
    conn->greet_charset=charset;
    conn->server_capabilities=CLIENT_LONG_PASSWORD|CLIENT_LONG_FLAG|CLIENT_CONNECT_WITH_DB|
        CLIENT_PROTOCOL_41|CLIENT_TRANSACTIONS|CLIENT_SECURE_CONNECTION|CLIENT_MULTI_RESULTS|CLIENT_PLUGIN_AUTH;
    /* COM_CHANGE_USER is unsupported; no upstream auth nonce is exposed. */
    conn->m->set_client_option(conn,MYSQLND_OPT_AUTH_PROTOCOL,"caching_sha2_password");
    UPSERT_STATUS_RESET(conn->upsert_status);
    UPSERT_STATUS_SET_SERVER_STATUS(conn->upsert_status,meta.status);
    return PASS;
}

void pr_mysqlnd_install(void) {
    if(!pr_mysql_native_enabled()||installed)return;
    scoped_mode=pr_mysql_native_mysqli_scoped();
    original=*mysqlnd_vio_get_methods();
    MYSQLND_CLASS_METHODS_TYPE(mysqlnd_vio) methods=original;
    /* Direct mode selects the complete identity in the handshake hook.
       Nonmatching identities must reach the stock transport, not the legacy actor. */
    if(!pr_mysql_native_direct_enabled())methods.open_tcp_or_unix=native_open;
    methods.post_connect_set_opt=native_post_connect;
    methods.enable_ssl=native_enable_ssl;
    mysqlnd_vio_set_methods(&methods);
    installed=1;
    if(pr_mysql_native_direct_enabled()){
        original_conn=mysqlnd_conn_data_get_methods();
        native_conn=*original_conn;
        native_conn.connect_handshake=native_handshake;
        mysqlnd_conn_data_set_methods(&native_conn);direct_installed=1;
    }
}
void pr_mysqlnd_uninstall(void) {
    if(direct_installed){mysqlnd_conn_data_set_methods(original_conn);direct_installed=0;}
    if(installed){mysqlnd_vio_set_methods(&original);installed=0;}
    scoped_mode=0;
}

