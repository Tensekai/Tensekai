/* Experimental PDO-only, thread-affine mysqlnd handle pool.
 * No custom SQL transport, no application query replay, no cross-thread
 * Zend objects. All leases have a unique owner. Stock mysqlnd performs
 * authentication and protocol I/O. Explicit opt-in, one configured profile.
 */
#include <php.h>
#include <ext/pdo/php_pdo_driver.h>
#include <ext/mysqlnd/mysqlnd.h>
#include <ext/mysqlnd/mysqlnd_structs.h>
#include <ext/mysqlnd/mysqlnd_priv.h>
#include <ext/mysqlnd/mysqlnd_connection.h>
#include <openssl/crypto.h>
#include <stdatomic.h>
#include <stdlib.h>
#include <string.h>
#include <stdio.h>
#include <main/php_streams.h>
#include <main/php_network.h>
#include <poll.h>

#define LOCAL_CAP 2
typedef struct { MYSQLND *handle; int active; unsigned int flags; } slot_t;
static _Thread_local slot_t slots[LOCAL_CAP];
static atomic_uint total,created,reused,resets,discarded,denied,active;
static int enabled,reset_command,local_health;
static unsigned int limit,port;
static char *host,*user,*db,*password;
static int eq(const char *a,const char *b){return a&&b&&!strcmp(a,b);}
static int number(const char *s,unsigned int min,unsigned int max,unsigned int *out){
    if(!s||!*s)return 0;
    unsigned int n=0;
    for(;*s;s++){if(*s<'0'||*s>'9'||n>max/10)return 0;n=n*10+(*s-'0');if(n>max)return 0;}
    if(n<min)return 0;*out=n;return 1;
}
int pr_mysql_handle_init(void){
    const char *flag=getenv("TENSEKAI_MYSQL_HANDLE_POOL");
    if(!flag||eq(flag,"0"))return 0;
    if(!eq(flag,"1")||eq(getenv("TENSEKAI_NATIVE_MYSQL"),"1")||getenv("TENSEKAI_MYSQL_POOL_COUNT")||getenv("TENSEKAI_DB_POOL_MAX_TOTAL"))return -1;
    const char *h=getenv("TENSEKAI_MYSQL_HANDLE_HOST"),*u=getenv("TENSEKAI_MYSQL_HANDLE_USER");
    const char *d=getenv("TENSEKAI_MYSQL_HANDLE_DB"),*p=getenv("TENSEKAI_MYSQL_HANDLE_PASSWORD");
    if(!eq(h,"127.0.0.1")||!u||!*u||strlen(u)>64||!d||!*d||strlen(d)>64||
       !p||!*p||strlen(p)>1024||
       !number(getenv("TENSEKAI_MYSQL_HANDLE_PORT"),1,65535,&port)||
       !number(getenv("TENSEKAI_MYSQL_HANDLE_MAX"),1,64,&limit))return -1;
    /* PHP putenv() may change or free environment storage during requests. */
    const char *reset=getenv("TENSEKAI_MYSQL_HANDLE_RESET"),*health=getenv("TENSEKAI_MYSQL_HANDLE_HEALTH");
    if(reset&&!eq(reset,"change-user")&&!eq(reset,"command"))return -1;
    if(health&&!eq(health,"ping")&&!eq(health,"local"))return -1;
    reset_command=eq(reset,"command");local_health=eq(health,"local");
    host=strdup(h);user=strdup(u);db=strdup(d);password=strdup(p);
    if(!host||!user||!db||!password){free(host);free(user);free(db);if(password){OPENSSL_cleanse(password,strlen(password));free(password);}return -1;}
    enabled=1;return 0;
}
static int reserve(void){
    unsigned int n=atomic_load(&total);
    while(n<limit){if(atomic_compare_exchange_weak(&total,&n,n+1))return 1;}
    return 0;
}
static void drop_slot(slot_t *s,int bad){
    MYSQLND *handle=s->handle;
    if(s->active)atomic_fetch_sub(&active,1);
    memset(s,0,sizeof(*s));
    if(handle)mysqlnd_close(handle,MYSQLND_CLOSE_IMPLICIT);
    atomic_fetch_sub(&total,1);
    if(bad)atomic_fetch_add(&discarded,1);
}
static int ready(MYSQLND *h){
    return h&&h->persistent&&h->data->persistent&&h->data->refcount==1&&
        GET_CONNECTION_STATE(&h->data->state)==CONN_READY&&!h->data->current_result;
}
/* A locally readable idle TCP socket (including EOF) is not reusable.
 * No attempt to consume an unexpected packet. Fall back to stock ping
 * for SSL/unsupported transports; the acknowledged reset remains mandatory.
 * An idle TCP socket may fail immediately after checkout: surface that error,
 * never retry or replay a user query. */
static int healthy(MYSQLND *h){
    if(!local_health||h->data->vio->data->ssl)return mysqlnd_ping(h)==PASS;
    php_stream *stream=h->data->vio->data->m.get_stream(h->data->vio);
    php_socket_t fd=-1;
    if(!stream||stream->eof||stream->readpos!=stream->writepos)return 0;
    if(php_stream_cast(stream,PHP_STREAM_AS_FD_FOR_SELECT|PHP_STREAM_CAST_INTERNAL,(void **)&fd,0)!=SUCCESS||fd<0)
        return mysqlnd_ping(h)==PASS;
    struct pollfd p={.fd=fd,.events=POLLIN|POLLERR|POLLHUP};
    return poll(&p,1,0)==0;
}
static int reset_handle(MYSQLND *h){
    if(!reset_command)return mysqlnd_change_user_ex(h,user,password,db,true,strlen(password))==PASS;
    MYSQLND_CONN_DATA *c=h->data;
    MYSQLND_PROTOCOL_PAYLOAD_DECODER_FACTORY *f=c->payload_decoder_factory;
    SET_EMPTY_ERROR(c->error_info);
    if(f->m.send_command(f,COM_RESET_CONNECTION,NULL,0,true,&c->state,c->error_info,c->upsert_status,c->stats,c->m->send_close,c)!=PASS||
       f->m.send_command_handle_response(f,PROT_OK_PACKET,true,COM_RESET_CONNECTION,false,c->error_info,c->upsert_status,&c->last_message)!=PASS||
       c->error_info->error_no||!ready(h)||
       (mysqlnd_get_server_status(h)&(SERVER_STATUS_IN_TRANS|SERVER_STATUS_AUTOCOMMIT))!=SERVER_STATUS_AUTOCOMMIT)return 0;
    /* RESET does not promise the configured default schema. Restore it
     * explicitly, then restore charset in the caller. Every reply is checked. */
    return mysqlnd_select_db(h,db,strlen(db))==PASS&&!c->error_info->error_no;
}
static int reject(MYSQLND *h,unsigned int code,const char *message){
    SET_CLIENT_ERROR(h->data->error_info,code,UNKNOWN_SQLSTATE,message);
    atomic_fetch_add(&denied,1);return -1;
}
static int compatible(zval *options){
    if(!options||Z_TYPE_P(options)==IS_NULL)return 1;
    if(Z_TYPE_P(options)!=IS_ARRAY)return 0;
    zend_ulong key;zend_string *str;zval *value;
    ZEND_HASH_FOREACH_KEY_VAL(Z_ARRVAL_P(options),key,str,value){
        if(str)return 0;
        switch(key){
            case PDO_ATTR_ERRMODE:case PDO_ATTR_EMULATE_PREPARES:case PDO_ATTR_STRINGIFY_FETCHES:case PDO_ATTR_PERSISTENT:
                if(Z_TYPE_P(value)!=IS_LONG&&Z_TYPE_P(value)!=IS_TRUE&&Z_TYPE_P(value)!=IS_FALSE)return 0;
                break;
            case PDO_ATTR_TIMEOUT:if(Z_TYPE_P(value)!=IS_LONG||Z_LVAL_P(value)!=30)return 0;break;
            default:return 0;
        }
    } ZEND_HASH_FOREACH_END();
    return 1;
}
int pr_mysql_handle_checkout(MYSQLND **server,pdo_dbh_t *dbh,zval *options,
    const char *actual_host,const char *actual_db,const char *charset,unsigned int actual_port,
    const char *socket,unsigned int flags,unsigned int local_infile,unsigned int native_numbers){
    if(!enabled||!server||!*server)return 0;
    if(!eq(actual_host,host)||actual_port!=port||!eq(actual_db,db)||!eq(dbh->username,user))return 0;
    size_t n=strlen(password);
    if(!dbh->password||strlen(dbh->password)!=n||CRYPTO_memcmp(dbh->password,password,n))
        return reject(*server,1045,"Access denied");
    /* Unsupported options keep their stock semantics, not a pooled session.
     * A matching wrong password was already rejected before this fallback. */
    if(dbh->is_persistent||!dbh->auto_commit||socket||local_infile||!eq(charset,"utf8mb4")||
       (flags&~(CLIENT_MULTI_RESULTS|CLIENT_MULTI_STATEMENTS))||!compatible(options))return 0;
    slot_t *free_slot=NULL;
    for(unsigned int i=0;i<LOCAL_CAP;i++){
        slot_t *s=&slots[i];
        if(s->handle&&!s->active&&s->flags==flags){
            if(!ready(s->handle)||!healthy(s->handle)||
               mysqlnd_options(s->handle,MYSQLND_OPT_INT_AND_FLOAT_NATIVE,(const char *)&native_numbers)!=PASS){
                drop_slot(s,1);
            }else{
                mysqlnd_end_psession(s->handle);
                mysqlnd_restart_psession(s->handle);
                mysqlnd_close(*server,MYSQLND_CLOSE_IMPLICIT);
                *server=s->handle;s->active=1;
                atomic_fetch_add(&active,1);atomic_fetch_add(&reused,1);return 1;
            }
        }
        if(!s->handle&&!free_slot)free_slot=s;
    }
    if(!free_slot||!reserve())return reject(*server,2002,"Native mysqlnd handle capacity exhausted");
    MYSQLND *h=mysqlnd_init(MYSQLND_CLIENT_NO_FLAG,true);
    unsigned int zero=0,timeout=30;
    if(!h||mysqlnd_options(h,MYSQL_OPT_LOCAL_INFILE,(const char *)&zero)!=PASS||
       mysqlnd_options(h,MYSQL_OPT_CONNECT_TIMEOUT,(const char *)&timeout)!=PASS||
       mysqlnd_options(h,MYSQLND_OPT_INT_AND_FLOAT_NATIVE,(const char *)&native_numbers)!=PASS||
       mysqlnd_options(h,MYSQL_SET_CHARSET_NAME,"utf8mb4")!=PASS||
       !mysqlnd_connect(h,host,user,password,(unsigned int)n,db,(unsigned int)strlen(db),port,NULL,flags,MYSQLND_CLIENT_NO_FLAG)||
       !ready(h)){
        if(h)mysqlnd_close(h,MYSQLND_CLOSE_IMPLICIT);
        atomic_fetch_sub(&total,1);
        return reject(*server,2002,"Native mysqlnd handle connection failed");
    }
    mysqlnd_close(*server,MYSQLND_CLOSE_IMPLICIT);
    *server=h;free_slot->handle=h;free_slot->flags=flags;free_slot->active=1;
    atomic_fetch_add(&created,1);atomic_fetch_add(&active,1);return 1;
}
int pr_mysql_handle_release(MYSQLND *h){
    if(!enabled||!h)return 0;
    for(unsigned int i=0;i<LOCAL_CAP;i++){
        slot_t *s=&slots[i];
        if(s->handle!=h)continue;
        if(!s->active)abort();
        /* A statement/result still holding a reference is never eligible.
         * A dirty or uncertain client state is destroyed, never repaired by replay. */
        if(!ready(h)||!reset_handle(h)||
           mysqlnd_set_character_set(h,"utf8mb4")!=PASS||!ready(h)||
           (mysqlnd_get_server_status(h)&(SERVER_STATUS_IN_TRANS|SERVER_STATUS_AUTOCOMMIT))!=SERVER_STATUS_AUTOCOMMIT){
            drop_slot(s,1);return 1;
        }
        mysqlnd_end_psession(h);
        SET_EMPTY_ERROR(h->data->error_info);
        UPSERT_STATUS_RESET(h->data->upsert_status);
        UPSERT_STATUS_SET_SERVER_STATUS(h->data->upsert_status,SERVER_STATUS_AUTOCOMMIT);
        h->data->field_count=0;
        s->active=0;atomic_fetch_sub(&active,1);atomic_fetch_add(&resets,1);return 1;
    }
    return 0;
}
void pr_mysql_handle_thread_shutdown(void){
    if(!enabled)return;
    for(unsigned int i=0;i<LOCAL_CAP;i++){
        if(slots[i].active)abort();
        if(slots[i].handle)drop_slot(&slots[i],0);
    }
}
void pr_mysql_handle_summary(void){
    if(!enabled)return;
    fprintf(stderr,"MYSQL_HANDLE_POLICY reset=%s health=%s\n",reset_command?"command":"change-user",local_health?"local":"ping");
    fprintf(stderr,"MYSQL_HANDLE_POOL_STATS created=%u reused=%u reset=%u discarded=%u denied=%u drained=%s\n",
        atomic_load(&created),atomic_load(&reused),atomic_load(&resets),atomic_load(&discarded),atomic_load(&denied),
        atomic_load(&total)==0&&atomic_load(&active)==0?"true":"false");
    if(atomic_load(&total)||atomic_load(&active))abort();
    enabled=0;
    OPENSSL_cleanse(password,strlen(password));
    free(host);free(user);free(db);free(password);
    host=user=db=password=NULL;
}
