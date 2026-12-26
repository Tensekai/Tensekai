/* Research only: reconstruct a closure from receiving-world code and a
 * receiving-world capture graph. No pointers from a master world are used.
 * A named/proven code recipe is required; arbitrary foreign op_arrays,
 * inherited scopes, references and fake/internal closures are rejected. */
#include "php.h"
#include "Zend/zend_closures.h"
#include "Zend/zend_exceptions.h"
#include "Zend/zend_map_ptr.h"
ZEND_BEGIN_ARG_WITH_RETURN_OBJ_INFO_EX(arginfo_kage_rehydrate,0,2,Closure,0)
    ZEND_ARG_OBJ_INFO(0,template,Closure,0)
    ZEND_ARG_TYPE_INFO(0,captures,IS_ARRAY,0)
    ZEND_ARG_TYPE_INFO_WITH_DEFAULT_VALUE(0,bound,IS_OBJECT,1,"null")
ZEND_END_ARG_INFO()
PHP_FUNCTION(kage_blueprint_rehydrate) {
    zval *source,*captures,*bound=NULL;
    ZEND_PARSE_PARAMETERS_START(2,3)
        Z_PARAM_OBJECT_OF_CLASS(source,zend_ce_closure)
        Z_PARAM_ARRAY(captures)
        Z_PARAM_OPTIONAL
        Z_PARAM_OBJECT_OR_NULL(bound)
    ZEND_PARSE_PARAMETERS_END();
    const zend_function *original=zend_get_closure_method_def(Z_OBJ_P(source));
    if(original->type!=ZEND_USER_FUNCTION || (original->common.fn_flags & ZEND_ACC_FAKE_CLOSURE)){
        zend_value_error("requires a real receiving-world user closure"); RETURN_THROWS();
    }
    zend_class_entry *scope=original->common.scope;
    zval *old_this=zend_get_closure_this_ptr(source);
    if (Z_TYPE_P(old_this)==IS_OBJECT) {
        if (!bound || Z_OBJCE_P(bound)!=scope || Z_OBJCE_P(old_this)!=scope || Z_OBJ_P(bound)==Z_OBJ_P(old_this)){
            zend_value_error("requires a new bound object with identical receiving-world scope"); RETURN_THROWS();
        }
    } else if (bound) {
        zend_value_error("unexpected bound object"); RETURN_THROWS();
    }
    HashTable *old=ZEND_MAP_PTR_GET(original->op_array.static_variables_ptr);
    if(!old) old=original->op_array.static_variables;
    HashTable *next=Z_ARRVAL_P(captures);
    if(zend_hash_num_elements(next)!=(old?zend_hash_num_elements(old):0)){
        zend_value_error("capture shape changed"); RETURN_THROWS();
    }
    zend_string *key; zval *value;
    ZEND_HASH_FOREACH_STR_KEY_VAL(next,key,value) {
        zval *prior=(old&&key)?zend_hash_find(old,key):NULL;
        if(!prior || Z_ISREF_P(prior) || Z_ISREF_P(value)){
            zend_value_error("unknown capture or unsafe reference"); RETURN_THROWS();
        }
    } ZEND_HASH_FOREACH_END();
    /* Only the destination world owns both op_array and captures. In
     * particular, even refcounted code is local to this world. The temporary
     * descriptor points only to rehydrated values. Zend takes its own
     * capture table and code refcounts through the supported constructor. */
    /* Opcode static-variable offsets refer to bucket order, not just
     * keys. Preserve the exact local template layout; never use the
     * model array's insertion order. */
    HashTable *ordered=old?zend_array_dup(old):NULL;
    ZEND_HASH_FOREACH_STR_KEY_VAL(next,key,value) {
        zval copy; ZVAL_COPY(&copy,value);
        zend_hash_update(ordered,key,&copy);
    } ZEND_HASH_FOREACH_END();
    zend_function local=*original;
    ZEND_MAP_PTR_INIT(local.op_array.static_variables_ptr,ordered);
    ZEND_MAP_PTR_INIT(local.op_array.run_time_cache,NULL);
    zend_create_closure(return_value,&local,scope,scope,bound);
    if(ordered)zend_array_destroy(ordered);
}
static const zend_function_entry functions[]={PHP_FE(kage_blueprint_rehydrate,arginfo_kage_rehydrate) PHP_FE_END};
zend_module_entry kage_blueprint_module_entry={
    STANDARD_MODULE_HEADER,"kage_blueprint",functions,NULL,NULL,NULL,NULL,NULL,"0.0.1",STANDARD_MODULE_PROPERTIES
};
ZEND_GET_MODULE(kage_blueprint)
