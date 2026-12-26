PHP_ARG_ENABLE([saker_test_dep], [whether to enable saker_test_dep], [AS_HELP_STRING([--enable-saker_test_dep], [Enable dependency test module])], [yes])
if test "$PHP_TENSEKAI_TEST_DEP" != "no"; then
  PHP_NEW_EXTENSION([saker_test_dep], [saker_test_dep.c], [$ext_shared])
fi
