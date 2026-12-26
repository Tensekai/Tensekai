#ifdef HAVE_CONFIG_H
#include "config.h"
#endif
#include "php.h"
#include "php_ini.h"
#ifndef ZTS
#error This fixture requires ZTS
#endif
ZEND_BEGIN_ARG_WITH_RETURN_TYPE_INFO_EX(arginfo_tensekai_test_version,0,0,IS_STRING,0)
ZEND_END_ARG_INFO()
PHP_FUNCTION(tensekai_test_version) {
    ZEND_PARSE_PARAMETERS_NONE();
    RETURN_STRING(PHP_VERSION);
}
static const zend_function_entry tensekai_test_functions[] = {
    PHP_FE(tensekai_test_version,arginfo_tensekai_test_version)
    PHP_FE_END
};
PHP_INI_BEGIN()
    PHP_INI_ENTRY("tensekai_test_ext.label","default",PHP_INI_ALL,NULL)
PHP_INI_END()
PHP_MINIT_FUNCTION(tensekai_test_ext) {
    REGISTER_INI_ENTRIES();
    return SUCCESS;
}
PHP_MSHUTDOWN_FUNCTION(tensekai_test_ext) {
    UNREGISTER_INI_ENTRIES();
    return SUCCESS;
}
zend_module_entry tensekai_test_ext_module_entry = {
    STANDARD_MODULE_HEADER,
    "tensekai_test_ext", tensekai_test_functions,
    PHP_MINIT(tensekai_test_ext),PHP_MSHUTDOWN(tensekai_test_ext),NULL,NULL,NULL,
    "1.0.0",STANDARD_MODULE_PROPERTIES
};
ZEND_GET_MODULE(tensekai_test_ext)
