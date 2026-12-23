/* Cooperative libpq command I/O for a stock, exclusively leased connection.
 * The ordinary libpq API and driver result ownership are unchanged. */
#include <libpq-fe.h>
#include "isekai_wait.h"
#include <stdint.h>
#include <sys/socket.h>
#include <time.h>

extern int pr_pg_wait_lease(uintptr_t);
extern void pr_pg_taint(uintptr_t);
extern int pr_pg_phase_enabled;
extern uint64_t pr_pg_statement_start(void);
extern void pr_pg_statement_end(unsigned,uint64_t);
extern PGresult *__real_PQexec(PGconn *, const char *);
extern PGresult *__real_PQexecParams(PGconn *, const char *, int, const Oid *,
    const char *const *, const int *, const int *, int);
extern PGresult *__real_PQprepare(PGconn *, const char *, const char *, int, const Oid *);
extern PGresult *__real_PQexecPrepared(PGconn *, const char *, int,
    const char *const *, const int *, const int *, int);

enum { PG_WAIT_BUDGET_MS = 30000 };
static int64_t pg_now_ms(void)
{
    struct timespec ts;
    if (clock_gettime(CLOCK_MONOTONIC, &ts) != 0) return -1;
    return (int64_t)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
}
static int pg_can_wait(PGconn *conn)
{
    return pr_isekai_wait_active() && conn && PQstatus(conn) == CONNECTION_OK &&
        PQpipelineStatus(conn) == PQ_PIPELINE_OFF &&
        PQtransactionStatus(conn) != PQTRANS_ACTIVE &&
        PQsocket(conn) >= 0 && !PQisnonblocking(conn) &&
        pr_pg_wait_lease((uintptr_t)conn);
}
static int pg_wait(PGconn *conn, int64_t deadline, int interest)
{
    int64_t now = pg_now_ms();
    if (now < 0 || now >= deadline) return 0;
    return pr_isekai_wait_fd(PQsocket(conn), (uint64_t)(deadline - now), interest) == 1;
}
static PGresult *pg_finish(PGconn *conn, int sent)
{
    PGresult *last = NULL;
    int64_t start = pg_now_ms();
    if (!sent || start < 0) goto abandon;
    int64_t until = start + PG_WAIT_BUDGET_MS;

    for (;;) {
        int flush = PQflush(conn);
        if (flush == 0) break;
        if (flush < 0 || !PQconsumeInput(conn) || !pg_wait(conn, until, PR_WAIT_WRITE)) goto abandon;
    }
    // Restore the original mode before reading results: changing mode once
    // libpq has drained the command can clear its connection error message.
    if (PQsetnonblocking(conn, 0)) goto abandon;
    for (;;) {
        // PQisBusy parses already-buffered input without reading the socket.
        // Consume only when libpq actually lacks a complete result. This
        // avoids another read/probe on a buffered command completion.
        if (pg_now_ms() >= until) goto abandon;
        if (PQisBusy(conn)) {
            if (!PQconsumeInput(conn)) goto abandon;
            if (PQisBusy(conn)) {
                if (!pg_wait(conn, until, PR_WAIT_READ)) goto abandon;
                continue;
            }
        }
        PGresult *next = PQgetResult(conn);
        if (!next) break;
        if (last) PQclear(last);
        last = next;
        ExecStatusType status = PQresultStatus(last);
        if (status == PGRES_COPY_IN || status == PGRES_COPY_OUT || status == PGRES_COPY_BOTH ||
            PQstatus(conn) == CONNECTION_BAD) break;
    }
    return last;

abandon:
    if (last) PQclear(last);
    // A partially sent or unread command may still be on the wire. Invalidate
    // this physical session; never drain/replay application SQL on the owner.
    pr_pg_taint((uintptr_t)conn);
    int fd = PQsocket(conn);
    if (fd >= 0) (void)shutdown(fd, SHUT_RDWR);
    return NULL;
}
PGresult *__wrap_PQexec(PGconn *c, const char *sql)
{
    if (!pg_can_wait(c) || PQsetnonblocking(c, 1)) return __real_PQexec(c, sql);
    return pg_finish(c, PQsendQuery(c, sql));
}
PGresult *__wrap_PQexecParams(PGconn *c, const char *sql, int n, const Oid *types,
    const char *const *values, const int *lengths, const int *formats, int result_format)
{
    if (!pg_can_wait(c) || PQsetnonblocking(c, 1))
        return __real_PQexecParams(c, sql, n, types, values, lengths, formats, result_format);
    return pg_finish(c, PQsendQueryParams(c, sql, n, types, values, lengths, formats, result_format));
}
PGresult *__wrap_PQprepare(PGconn *c, const char *name, const char *sql, int n, const Oid *types)
{
    uint64_t start=pr_pg_phase_enabled?pr_pg_statement_start():0;
    PGresult *result=(!pg_can_wait(c) || PQsetnonblocking(c, 1))
        ?__real_PQprepare(c, name, sql, n, types):pg_finish(c, PQsendPrepare(c, name, sql, n, types));
    if(start)pr_pg_statement_end(0,start);
    return result;
}
PGresult *__wrap_PQexecPrepared(PGconn *c, const char *name, int n,
    const char *const *values, const int *lengths, const int *formats, int result_format)
{
    uint64_t start=pr_pg_phase_enabled?pr_pg_statement_start():0;
    PGresult *result=(!pg_can_wait(c) || PQsetnonblocking(c, 1))
        ?__real_PQexecPrepared(c, name, n, values, lengths, formats, result_format)
        :pg_finish(c, PQsendQueryPrepared(c, name, n, values, lengths, formats, result_format));
    if(start)pr_pg_statement_end(1,start);
    return result;
}
