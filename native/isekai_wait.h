#ifndef TENSEKAI_ISEKAI_WAIT_H
#define TENSEKAI_ISEKAI_WAIT_H
#include "Zend/zend_fibers.h"
#include <stdint.h>
/* Internal, trusted driver ABI. Never exposes an FD to PHP userland. */
enum { PR_WAIT_READ=1, PR_WAIT_WRITE=2 };
void pr_isekai_wait_scope(zend_fiber *owner);
int pr_isekai_wait_active(void);
void pr_isekai_enable_production_reactor(void);
int pr_isekai_production_reactor_enabled(void);
/* Direct owner mode: native waits remain cancellable without a Zend Fiber. */
typedef int (*pr_wait_cancel_fn)(const void *);
void pr_isekai_direct_begin(pr_wait_cancel_fn cancel,const void *context);
uint64_t pr_isekai_direct_end(void);
int pr_isekai_direct_cancelled(void);
int pr_isekai_cooperative_acquire(void);
int pr_isekai_wait_capacity_tick(void);
int pr_isekai_wait_fd(int fd, uint64_t timeout_ms, int interest);
int pr_isekai_wait_take(int *fd, uint64_t *timeout_ms, int *interest);
#endif
