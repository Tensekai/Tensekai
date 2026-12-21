#include <php.h>
#include "Zend/zend_interfaces.h"
#include "isekai_wait.h"
#include <fcntl.h>
#include <poll.h>
#include <string.h>
#include <stdlib.h>
#include <sys/timerfd.h>
#include <unistd.h>
/* Only the scheduler owner may publish a single wait descriptor. The
 * descriptor belongs to the suspended request; Rust duplicates it into
 * the broker before any other world is selected. */
static _Thread_local zend_fiber *owner;
static _Thread_local int pending_fd=-1,pending_interest;
static _Thread_local uint64_t pending_ms;
void pr_isekai_wait_scope(zend_fiber *fiber){
    if(fiber && (owner || pending_fd>=0)) abort();
    owner=fiber;
}
int pr_isekai_wait_take(int *fd,uint64_t *timeout_ms,int *interest){
    if(owner || !fd || !timeout_ms || !interest) abort();
    if(pending_fd<0)return 0;
    *fd=pending_fd;*timeout_ms=pending_ms;*interest=pending_interest;
    pending_fd=-1;pending_ms=0;pending_interest=0;
    return 1;
}
int pr_isekai_wait_active(void){
    return owner && EG(active_fiber)==owner && !EG(exception) && !zend_fiber_switch_blocked();
}
/* 1 readiness, 0 not an eligible owner, -1 error/cancel/timeout. */
int pr_isekai_wait_fd(int fd,uint64_t timeout_ms,int interest){
    if(!pr_isekai_wait_active())return 0;
    if(fd<0 || !timeout_ms || timeout_ms>30000 || (interest!=PR_WAIT_READ && interest!=PR_WAIT_WRITE))return -1;
    int flags=fcntl(fd,F_GETFL);
    if(flags<0 || !(flags&O_NONBLOCK))return -1;
    static _Thread_local int adaptive=-1;
    if(adaptive<0){
        const char *mode=getenv("TENSEKAI_CI_ADAPTIVE_READY");
        adaptive=mode&&!strcmp(mode,"1");
    }
    if(adaptive){
        struct pollfd p={.fd=fd,.events=interest==PR_WAIT_READ?POLLIN:POLLOUT};
        int n=poll(&p,1,0);
        if(n>0){
            if(p.revents&POLLNVAL)return -1;
            if(p.revents&(p.events|POLLERR|POLLHUP))return 1;
        }
    }
    if(pending_fd>=0)abort();
    pending_fd=fd;pending_ms=timeout_ms;pending_interest=interest;
    zval delay,resumed;
    ZVAL_LONG(&delay,1);ZVAL_UNDEF(&resumed);
    zend_call_method_with_1_params(NULL,zend_ce_fiber,NULL,"suspend",&resumed,&delay);
    /* If suspend failed before reaching the owner, retract the descriptor.
     * A real resume/cancellation always consumes it on the root stack. */
    if(pending_fd>=0){pending_fd=-1;pending_ms=0;pending_interest=0;}
    int ok=Z_TYPE(resumed)==IS_TRUE && !EG(exception);
    if(!Z_ISUNDEF(resumed))zval_ptr_dtor(&resumed);
    return ok?1:-1;
}

/* Opt-in experiment; never suspend a normal Classic or nested PHP Fiber. */
int pr_isekai_cooperative_acquire(void){
    static _Thread_local int enabled=-1;
    if(enabled<0){
        const char *ci=getenv("GITHUB_ACTIONS"),*mode=getenv("TENSEKAI_CI_COOPERATIVE_ACQUIRE");
        enabled=ci&&!strcmp(ci,"true")&&mode&&!strcmp(mode,"1");
    }
    return enabled&&pr_isekai_wait_active();
}
/* PG capacity is currently a mutex/condvar with no pollable notification.
 * The bounded timer is only used while saturated: no busy spin or holding a
 * PG lease during suspension. The caller owns the absolute deadline. */
int pr_isekai_wait_capacity_tick(void){
    if(!pr_isekai_cooperative_acquire())return 0;
    int fd=timerfd_create(CLOCK_MONOTONIC,TFD_CLOEXEC|TFD_NONBLOCK);
    if(fd<0)return -1;
    struct itimerspec interval={0};
    interval.it_value.tv_nsec=100000;
    int result=timerfd_settime(fd,0,&interval,NULL)==0?pr_isekai_wait_fd(fd,100,PR_WAIT_READ):-1;
    close(fd);
    return result;
}
