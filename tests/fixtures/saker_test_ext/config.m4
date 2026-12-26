PHP_ARG_ENABLE([saker_test_ext], [whether to enable saker_test_ext], [AS_HELP_STRING([--enable-saker_test_ext], [Enable test module])], [yes])
if test "$PHP_TENSEKAI_TEST_EXT" != "no"; then
  PHP_NEW_EXTENSION([saker_test_ext], [saker_test_ext.c], [$ext_shared])
fi
