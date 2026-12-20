#ifndef TENSEKAI_ISEKAI_EPOCH_H
#define TENSEKAI_ISEKAI_EPOCH_H
#include <stddef.h>
#include <stdint.h>
/* The caller must own a dedicated, page-aligned anonymous arena of capacity
 * bytes. No shared pages, foreign pointers or concurrently running Fibers.
 * This primitive restores bytes, NOT Zend/external resources. */
typedef struct pr_epoch pr_epoch;
typedef struct {
    uint64_t restores,rearms,verified,dirty_pages,dirty_ranges,scan_retries;
} pr_epoch_stats;
pr_epoch *pr_epoch_create(void *base,size_t baseline,size_t capacity,uint64_t seed);
/* Same historical sampled policy for heap and external Zend image.
 * Query before restoring; -1 means wrong owner/poisoned. */
int pr_epoch_next_verification(const pr_epoch *epoch);
int pr_epoch_restore_checked(pr_epoch *epoch,size_t used,int exhaustive);
int pr_epoch_restore(pr_epoch *epoch,size_t used);
int pr_epoch_verify_idle(pr_epoch *epoch);
int pr_epoch_read_stats(const pr_epoch *epoch,pr_epoch_stats *out);
void pr_epoch_destroy(pr_epoch *epoch);
#endif
