#!/usr/bin/env python3
"""Pinned PHP 8.5.13 PDO/mysqlnd experimental handle-pool hook.
Weak symbols keep the standalone PHP CLI and non-Tensekai embeds unchanged.
Fail on upstream source drift rather than silently applying a partial patch.
"""
import pathlib,sys
p=pathlib.Path(sys.argv[1])/'ext/pdo_mysql/mysql_driver.c'
s=p.read_text()
def replace(old,new):
    global s
    assert s.count(old)==1,old
    s=s.replace(old,new)
replace('/* {{{ mysql_handle_closer */', '''#if defined(PDO_USE_MYSQLND) && defined(__GNUC__)
extern int pr_mysql_handle_checkout(MYSQLND **, pdo_dbh_t *, zval *, const char *, const char *, const char *, unsigned int, const char *, unsigned int, unsigned int, unsigned int) __attribute__((weak));
extern int pr_mysql_handle_release(MYSQLND *) __attribute__((weak));
#endif

/* {{{ mysql_handle_closer */''')
replace('\t\t\tmysql_close(H->server);','''#if defined(PDO_USE_MYSQLND) && defined(__GNUC__)
            if (!pr_mysql_handle_release || !pr_mysql_handle_release(H->server))
#endif
                mysql_close(H->server);''')
replace('''	if (mysqlnd_connect(H->server, host, dbh->username, dbh->password, password_len, dbname, dbname_len,
						port, unix_socket, connect_opts, MYSQLND_CLIENT_NO_FLAG) == NULL) {''','''    int tensekai_checkout = 0;
#if defined(__GNUC__)
    if (pr_mysql_handle_checkout) {
        tensekai_checkout = pr_mysql_handle_checkout(&H->server, dbh, driver_options, host, dbname,
            vars[0].optval, port, unix_socket, connect_opts, local_infile, int_and_float_native);
    }
#endif
    if (tensekai_checkout < 0 || (tensekai_checkout == 0 && mysqlnd_connect(H->server, host, dbh->username, dbh->password, password_len, dbname, dbname_len,
                        port, unix_socket, connect_opts, MYSQLND_CLIENT_NO_FLAG) == NULL)) {''')
p.write_text(s)
