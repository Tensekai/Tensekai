/* Product CI-only buffered lifecycle. Included in the historical owner to
 * use the very same Zend world and checkpoint. Do not activate from HTTP. */
#include "zend_closures.h"
#include "zend_fibers.h"
#include "zend_API.h"
#include "ext/standard/basic_functions.h"
#include "ext/session/php_session.h"
#include "main/php_output.h"

static _Thread_local bool buffered_open,buffered_registered;
static _Thread_local arena *buffered_target;
static _Thread_local int buffered_output_level;

/* This buffered contract does not promise full SAPI shutdown, PHP sessions,
 * retained resources or streaming. Refuse the world rather than silently
 * rolling back a live external resource or discarding a shutdown callback.
 * Native DB lease verification separately remains at seal and restore. */
static bool buffered_quiescent(void){
    if(BG(user_shutdown_function_names)||PS(session_status)==php_session_active||
       php_output_get_level()!=buffered_output_level||SG(rfc1867_uploaded_files)||EG(exception))
        return false;
    zval *value;
    ZEND_HASH_FOREACH_VAL(&EG(regular_list),value){
        if(Z_TYPE_P(value)==IS_RESOURCE&&Z_RES_P(value)->type>=0)return false;
    }ZEND_HASH_FOREACH_END();
    // Retained Fiber stacks and native opaque objects are not checkpoint
    // resources. Admit only plain PHP objects or closures with no weak
    // ownership/custom destruction at the idle boundary.
    zend_objects_store *store=&EG(objects_store);
    for(uint32_t i=1;i<store->top;i++){
        zend_object *obj=store->object_buckets[i];
        if(!obj||!IS_OBJ_VALID(obj))continue;
        if(obj->ce==zend_ce_fiber||obj->ce->destructor||(GC_FLAGS(obj)&IS_OBJ_WEAKLY_REFERENCED))return false;
        if(obj->ce!=zend_ce_closure&&
           !(obj->handlers==zend_get_std_object_handlers()&&
             (obj->ce->type==ZEND_USER_CLASS||obj->ce==zend_standard_class_def)))return false;
    }
    return true;
}
ZEND_BEGIN_ARG_WITH_RETURN_TYPE_INFO_EX(arginfo_probe_buffered_registration,0,0,_IS_BOOL,0)
ZEND_END_ARG_INFO()
ZEND_BEGIN_ARG_WITH_RETURN_TYPE_INFO_EX(arginfo_probe_buffered_register,0,1,_IS_BOOL,0)
    ZEND_ARG_OBJ_INFO(0, callback, Closure, 0)
ZEND_END_ARG_INFO()
PHP_FUNCTION(tensekai_probe_buffered_registration){
    ZEND_PARSE_PARAMETERS_NONE();
    RETURN_BOOL(buffered_open&&buffered_target&&!buffered_registered);
}
PHP_FUNCTION(tensekai_probe_buffered_register){
    zval *callback;
    ZEND_PARSE_PARAMETERS_START(1,1)
        Z_PARAM_OBJECT_OF_CLASS(callback,zend_ce_closure)
    ZEND_PARSE_PARAMETERS_END();
    if(!buffered_open||!buffered_target||buffered_registered||!Z_ISUNDEF(buffered_target->callable)){
        zend_throw_error(NULL,"Buffered owner registration is closed");
        RETURN_THROWS();
    }
    ZVAL_COPY(&buffered_target->callable,callback);
    buffered_registered=true;
    buffered_open=false;
    buffered_target=NULL;
    RETURN_TRUE;
}
static const zend_function_entry buffered_functions[]={
    PHP_FE(tensekai_probe_buffered_registration,arginfo_probe_buffered_registration)
    PHP_FE(tensekai_probe_buffered_register,arginfo_probe_buffered_register)
    PHP_FE_END
};
static void buffered_seed(void){
    buffered_registered=false;
    buffered_target=&worlds[0];
    buffered_open=true;
    buffered_output_level=php_output_get_level();
    CHECK(buffered_quiescent(),"unsupported buffered bootstrap state");
    /* Register in this already selected detached world, before executing
     * its front controller. Functions are unavailable to other modes. */
    CHECK(zend_register_functions(NULL,buffered_functions,CG(function_table),MODULE_TEMPORARY)==SUCCESS,
          "buffered adapter functions");
}
