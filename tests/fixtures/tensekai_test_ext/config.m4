PHP_ARG_ENABLE([tensekai_test_ext], [whether to enable tensekai_test_ext], [AS_HELP_STRING([--enable-tensekai_test_ext], [Enable test module])], [yes])
if test "$PHP_TENSEKAI_TEST_EXT" != "no"; then
  PHP_NEW_EXTENSION([tensekai_test_ext], [tensekai_test_ext.c], [$ext_shared])
fi
