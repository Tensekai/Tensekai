#ifdef HAVE_CONFIG_H
#include "config.h"
#endif
#include "php.h"
#ifndef ZTS
#error This fixture requires ZTS
#endif
ZEND_BEGIN_ARG_WITH_RETURN_TYPE_INFO_EX(arginfo_tensekai_dep_version,0,0,IS_STRING,0)
ZEND_END_ARG_INFO()
PHP_FUNCTION(tensekai_dep_version) {
    ZEND_PARSE_PARAMETERS_NONE();
    RETURN_STRING(PHP_VERSION);
}
static const zend_function_entry functions[] = {
    PHP_FE(tensekai_dep_version,arginfo_tensekai_dep_version)
    PHP_FE_END
};
static const zend_module_dep deps[] = {
    ZEND_MOD_REQUIRED("tensekai_test_ext")
    ZEND_MOD_END
};
zend_module_entry tensekai_test_dep_module_entry = {
    STANDARD_MODULE_HEADER_EX, NULL, deps,
    "tensekai_test_dep", functions,
    NULL,NULL,NULL,NULL,NULL,
    "1.0.0",STANDARD_MODULE_PROPERTIES
};
ZEND_GET_MODULE(tensekai_test_dep)
