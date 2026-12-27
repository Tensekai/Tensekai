#ifndef TENSEKAI_PHP_MINOR_COMPAT_H
#define TENSEKAI_PHP_MINOR_COMPAT_H
#include <php.h>
#include <string.h>
#include <Zend/zend_exceptions.h>
#include <SAPI.h>
#include <Zend/zend_API.h>
#include <Zend/zend_map_ptr.h>
#include <Zend/zend_ini.h>
#include <Zend/zend_enum.h>
#include <ext/session/php_session.h>
#include <ext/json/php_json.h>
#include <ext/standard/basic_functions.h>

/* All branches reflect the corresponding upstream minor's layout. Never
 * approximate a later field by reading beyond the older Zend structure. */
#if PHP_VERSION_ID < 80100 || PHP_VERSION_ID >= 80700
#error PHP minor is outside the current qualification matrix
#endif

#if PHP_VERSION_ID < 80400
/* PHP 8.1–8.3 have a single dynamic map with a biased base of real_base-1,
 * not a separately allocated static prefix. Preserve the entire live map. */
#define TENSEKAI_MAP_PTR_STATIC_SIZE ((size_t)0)
static inline bool tensekai_object_is_lazy(zend_object *obj) { (void)obj; return false; }
#else
#include <Zend/zend_lazy_objects.h>
#define TENSEKAI_MAP_PTR_STATIC_SIZE zend_map_ptr_static_size
#define tensekai_object_is_lazy zend_object_is_lazy
#endif

/* Old Zend exports the same internal object behavior but keeps its handler
 * tables private. The pinned SDK exposes only identity predicates; the
 * bridge still enforces all existing class/layout/constant checks. */
#if PHP_VERSION_ID < 80300
extern bool tensekai_legacy_weakmap_handlers(const zend_object *);
extern bool tensekai_legacy_enum_handlers(const zend_object *);
#define TENSEKAI_WEAKMAP_HANDLERS_MATCH(obj,ce) tensekai_legacy_weakmap_handlers(obj)
#define TENSEKAI_ENUM_HANDLERS_MATCH(obj) tensekai_legacy_enum_handlers(obj)
#define TENSEKAI_SESSION_USER_OPEN PS(mod_user_names).name.ps_open
#else
#define TENSEKAI_WEAKMAP_HANDLERS_MATCH(obj,ce) ((obj)->handlers==(ce)->default_object_handlers)
#define TENSEKAI_ENUM_HANDLERS_MATCH(obj) ((obj)->handlers==&zend_enum_object_handlers)
#define TENSEKAI_SESSION_USER_OPEN PS(mod_user_names).ps_open
#endif

#if PHP_VERSION_ID < 80200
static inline bool tensekai_string_equals_cstr(const zend_string *str,const char *value,size_t len) {
    return ZSTR_LEN(str)==len && memcmp(ZSTR_VAL(str),value,len)==0;
}
#else
#define tensekai_string_equals_cstr zend_string_equals_cstr
#endif

/* 8.6 stores the error code and source location together; all three
 * scalar fields belong to the same world and must be restored together. */
#if PHP_VERSION_ID >= 80600
typedef php_json_error_details tensekai_json_error_state;
#define TENSEKAI_JSON_ERROR_STATE JSON_G(error_details)
#define TENSEKAI_INI_INT(name) zend_ini_long_literal(name)
#define TENSEKAI_INI_BOOL(name) zend_ini_bool_literal(name)
#define TENSEKAI_INI_STR(name) zend_ini_string_ex((name),sizeof(name)-1,false,NULL)
#else
typedef php_json_error_code tensekai_json_error_state;
#define TENSEKAI_JSON_ERROR_STATE JSON_G(error_code)
#define TENSEKAI_INI_INT(name) INI_INT(name)
#define TENSEKAI_INI_BOOL(name) INI_BOOL(name)
#define TENSEKAI_INI_STR(name) INI_STR(name)
#endif

static inline void tensekai_clear_http_header_state(void) {
#if PHP_VERSION_ID >= 80400
    zval_ptr_dtor(&BG(last_http_headers)); ZVAL_UNDEF(&BG(last_http_headers));
#endif
    /* Before 8.4 the wrapper stores its response headers only in the
     * current local variable table. pr_http_clear_globals restores the
     * global symbol, and normal call teardown releases local scopes. */
}

#ifndef ZEND_HASH_MAP_FOREACH_PTR
#define ZEND_HASH_MAP_FOREACH_PTR(ht, ptr) ZEND_HASH_FOREACH_PTR(ht, ptr)
#endif

#if PHP_VERSION_ID < 80300
/* Same ownership convention used by the later Zend public known-fcc helper:
 * a trampoline is one-shot, so invoke a copy, never consume the stored handler. */
static inline void tensekai_call_known_fcc(const zend_fcall_info_cache *fcc, zval *retval,
        uint32_t count, zval *params, HashTable *named) {
    zend_function *fn=fcc->function_handler;
    if (UNEXPECTED(fn->common.fn_flags & ZEND_ACC_CALL_VIA_TRAMPOLINE)) {
        fn=emalloc(sizeof(zend_function));
        memcpy(fn,fcc->function_handler,sizeof(zend_function));
        zend_string_addref(fn->op_array.function_name);
    }
    zend_call_known_function(fn,fcc->object,fcc->called_scope,retval,count,params,named);
}
#else
#define tensekai_call_known_fcc zend_call_known_fcc
#endif

static inline bool tensekai_header_callback_pending(void) {
#if PHP_VERSION_ID >= 80600
    return ZEND_FCC_INITIALIZED(SG(send_header_fcc));
#else
    return !Z_ISUNDEF(SG(callback_func));
#endif
}
static inline void tensekai_header_callback_clear(void) {
#if PHP_VERSION_ID >= 80600
    if (ZEND_FCC_INITIALIZED(SG(send_header_fcc))) {
        zend_fcc_dtor(&SG(send_header_fcc));
        SG(send_header_fcc)=empty_fcall_info_cache;
    }
#else
    if (!Z_ISUNDEF(SG(callback_func))) {
        zval_ptr_dtor(&SG(callback_func)); ZVAL_UNDEF(&SG(callback_func));
    }
#endif
}

/* Match the stock standard-extension shutdown entry representation for the
 * selected minor. In particular, do not retain a request's retval pointer. */
static inline bool tensekai_shutdown_clone(php_shutdown_function_entry *copy,
        const php_shutdown_function_entry *source) {
    *copy=*source;
#if PHP_VERSION_ID >= 80500
    zend_fcc_addref(&copy->fci_cache);
    copy->params=copy->param_count?safe_emalloc(copy->param_count,sizeof(zval),0):NULL;
    for(uint32_t i=0;i<copy->param_count;i++)ZVAL_COPY(&copy->params[i],&source->params[i]);
#else
    if (source->fci.named_params) return false; /* no borrowed named argument table */
    Z_TRY_ADDREF(copy->fci.function_name);
    if(copy->fci_cache.object)GC_ADDREF(copy->fci_cache.object);
    copy->fci.retval=NULL;
    copy->fci.params=copy->fci.param_count?safe_emalloc(copy->fci.param_count,sizeof(zval),0):NULL;
    for(uint32_t i=0;i<copy->fci.param_count;i++)ZVAL_COPY(&copy->fci.params[i],&source->fci.params[i]);
#endif
    return true;
}
static inline void tensekai_shutdown_drop(php_shutdown_function_entry *entry) {
#if PHP_VERSION_ID >= 80500
    zend_fcc_dtor(&entry->fci_cache);
    for(uint32_t i=0;i<entry->param_count;i++)zval_ptr_dtor(&entry->params[i]);
    if(entry->params)efree(entry->params);
#else
    zend_fcall_info_args_clear(&entry->fci,true);
    zval_ptr_dtor(&entry->fci.function_name);
    if(entry->fci_cache.object)zend_object_release(entry->fci_cache.object);
#endif
}
static inline void tensekai_shutdown_call(php_shutdown_function_entry *entry) {
#if PHP_VERSION_ID >= 80500
    zend_call_known_fcc(&entry->fci_cache,NULL,entry->param_count,entry->params,NULL);
#else
    zend_fcall_info fci=entry->fci;
    zval retval; ZVAL_UNDEF(&retval);
    fci.retval=&retval;
    zend_result result=zend_call_function(&fci,&entry->fci_cache);
    if(!Z_ISUNDEF(retval))zval_ptr_dtor(&retval);
    if(result!=SUCCESS&&!EG(exception))zend_throw_error(NULL,"Shutdown callback failed");
#endif
}
#endif
