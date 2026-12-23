#include <php.h>
#include "Zend/zend_interfaces.h"
#include "Zend/zend_observer.h"
#include "isekai_wait.h"
#include <fcntl.h>
#include <poll.h>
#include <string.h>
#include <stdlib.h>
#include <sys/timerfd.h>
#include <unistd.h>
#include <errno.h>
#include <time.h>
/* Only the scheduler owner may publish a single wait descriptor. The
 * descriptor belongs to the suspended request; Rust duplicates it into
 * the broker before any other world is selected. */
static _Thread_local zend_fiber *owner;
static _Thread_local int pending_fd=-1,pending_interest;
static _Thread_local uint64_t pending_ms;
static _Thread_local pr_wait_cancel_fn direct_cancel;
static _Thread_local const void *direct_context;
static _Thread_local uint64_t direct_wait_ns;
static _Thread_local uint64_t grace_attempts,grace_ready,grace_ns;
static _Thread_local int grace_owner_idle;
static _Thread_local uint64_t zend_suspend_count;
uint64_t pr_isekai_zend_suspend_count(void){return zend_suspend_count;}
void pr_isekai_grace_owner_idle(int idle){grace_owner_idle=idle!=0;}
void pr_isekai_grace_stats(uint64_t *attempts,uint64_t *ready,uint64_t *elapsed){
    *attempts=grace_attempts;*ready=grace_ready;*elapsed=grace_ns;
}
void pr_isekai_direct_begin(pr_wait_cancel_fn cancel,const void *context){
    if(owner||pending_fd>=0||direct_cancel||!cancel||!context)abort();
    direct_cancel=cancel;direct_context=context;direct_wait_ns=0;
}
int pr_isekai_direct_cancelled(void){
    return direct_cancel&&direct_cancel(direct_context);
}
uint64_t pr_isekai_direct_end(void){
    if(!direct_cancel||owner||pending_fd>=0)abort();
    direct_cancel=NULL;direct_context=NULL;
    uint64_t elapsed=direct_wait_ns;direct_wait_ns=0;return elapsed;
}
static uint64_t monotonic_ns(void){
    struct timespec ts;
    if(clock_gettime(CLOCK_MONOTONIC,&ts))abort();
    return (uint64_t)ts.tv_sec*1000000000ull+ts.tv_nsec;
}
/* Only trusted native driver waits use this path. Same absolute budget,
 * bounded disconnect polling, no FD transfer, no replay or PHP stack switch. */
static int direct_wait(int fd,uint64_t timeout_ms,int interest){
    uint64_t start=monotonic_ns(),deadline=start+timeout_ms*1000000ull;
    int result=-1;
    struct pollfd p={.fd=fd,.events=interest==PR_WAIT_READ?POLLIN:POLLOUT};
    for(;;){
        if(pr_isekai_direct_cancelled())break;
        uint64_t now=monotonic_ns();
        if(now>=deadline)break;
        uint64_t remain=deadline-now;
        int ms=(int)((remain+999999)/1000000);
        if(ms>2)ms=2;
        p.revents=0;
        int n=poll(&p,1,ms);
        if(n<0){if(errno==EINTR)continue;break;}
        if(p.revents&POLLNVAL)break;
        if(n>0&&(p.revents&(p.events|POLLERR|POLLHUP))){
            if(!pr_isekai_direct_cancelled()&&monotonic_ns()<deadline)result=1;
            break;
        }
    }
    uint64_t elapsed=monotonic_ns()-start;
    direct_wait_ns=UINT64_MAX-direct_wait_ns<elapsed?UINT64_MAX:direct_wait_ns+elapsed;
    return result;
}
void pr_isekai_wait_scope(zend_fiber *fiber){
    if(fiber && (owner || pending_fd>=0 || direct_cancel)) abort();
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
    if(direct_cancel)return !EG(active_fiber)&&!EG(exception);
    return owner && EG(active_fiber)==owner && !EG(exception) && !zend_fiber_switch_blocked();
}
/* 1 readiness, 0 not an eligible owner, -1 error/cancel/timeout. */
int pr_isekai_wait_fd(int fd,uint64_t timeout_ms,int interest){
    if(!pr_isekai_wait_active())return 0;
    if(fd<0 || !timeout_ms || timeout_ms>30000 || (interest!=PR_WAIT_READ && interest!=PR_WAIT_WRITE))return -1;
    int flags=fcntl(fd,F_GETFL);
    if(flags<0 || !(flags&O_NONBLOCK))return -1;
    if(direct_cancel)return direct_wait(fd,timeout_ms,interest);
    static _Thread_local int adaptive=-1;
    if(adaptive<0){
        const char *mode=getenv("TENSEKAI_CI_ADAPTIVE_READY");
        adaptive=mode&&!strcmp(mode,"1");
    }
    if(adaptive){
        // Short, sleeping grace interval for real socket readiness, never a
        // speculative replay or an unbounded spin. Only CI can select it.
        static _Thread_local int grace_us=-1;
        if(grace_us<0){
            const char *ci=getenv("GITHUB_ACTIONS"),*v=getenv("TENSEKAI_CI_READY_GRACE_US");
            grace_us=ci&&!strcmp(ci,"true")&&v&&!strcmp(v,"25")?25:
                     ci&&!strcmp(ci,"true")&&v&&!strcmp(v,"75")?75:0;
        }
        struct pollfd p={.fd=fd,.events=interest==PR_WAIT_READ?POLLIN:POLLOUT};
        int n;
        static _Thread_local int adaptive_grace=-1;
        if(adaptive_grace<0){
            const char *v=getenv("TENSEKAI_CI_READY_GRACE_ADAPTIVE");
            adaptive_grace=v&&!strcmp(v,"1");
        }
        // If another world can make progress, yield immediately instead
        // of sleeping on this owner's thread.
        if(grace_us&&timeout_ms>1&&(!adaptive_grace||grace_owner_idle)){
            uint64_t start=monotonic_ns();
            struct timespec ts={.tv_sec=0,.tv_nsec=(long)grace_us*1000};
            n=ppoll(&p,1,&ts,NULL);
            uint64_t elapsed=monotonic_ns()-start;
            grace_attempts++;grace_ns+=elapsed;
            if(n>0&&(p.revents&(p.events|POLLERR|POLLHUP))&&!(p.revents&POLLNVAL))grace_ready++;
            if(elapsed>=timeout_ms*1000000ull)return -1;
            // Use the remaining whole milliseconds, never extend the budget.
            timeout_ms-=(elapsed+999999)/1000000;
            if(!timeout_ms && n<=0)return -1;
        }else n=poll(&p,1,0);
        if(n>0){
            if(p.revents&POLLNVAL)return -1;
            if(p.revents&(p.events|POLLERR|POLLHUP))return 1;
        }
    }
    if(pending_fd>=0)abort();
    pending_fd=fd;pending_ms=timeout_ms;pending_interest=interest;
    zval delay,resumed;
    ZVAL_LONG(&delay,1);ZVAL_UNDEF(&resumed);
#if defined(ZTS) && PHP_VERSION_ID >= 80513
    static _Thread_local int native_suspend=-1;
    if(native_suspend<0){
        const char *ci=getenv("GITHUB_ACTIONS"),*mode=getenv("TENSEKAI_CI_ZEND_FIBER_SUSPEND");
        native_suspend=ci&&!strcmp(ci,"true")&&mode&&!strcmp(mode,"1");
    }
    /* pr_isekai_wait_active already rejects blocked switches, active
     * exceptions and unowned Fibers. Keep the method path for observers,
     * internal call interception and Fibers outside the stock VM context. */
    if(native_suspend&&!ZEND_OBSERVER_ENABLED&&!zend_execute_internal&&
            EG(current_execute_data)&&EG(current_fiber_context)==&owner->context&&
            owner->caller&&owner->stack_bottom&&!(owner->flags&ZEND_FIBER_FLAG_DESTROYED)&&
            owner->context.status==ZEND_FIBER_STATUS_RUNNING){
        zend_suspend_count++;
        /* Zend maintains the executor and GC frame chain and delegates the
         * resume value, exception or bailout through its normal transfer. */
        zend_fiber_suspend(owner,&delay,&resumed);
    }else
#endif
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
