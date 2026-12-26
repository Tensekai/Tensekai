PHP_ARG_ENABLE([tensekai_test_dep], [whether to enable tensekai_test_dep], [AS_HELP_STRING([--enable-tensekai_test_dep], [Enable dependency test module])], [yes])
if test "$PHP_TENSEKAI_TEST_DEP" != "no"; then
  PHP_NEW_EXTENSION([tensekai_test_dep], [tensekai_test_dep.c], [$ext_shared])
fi
