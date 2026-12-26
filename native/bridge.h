#ifndef TENSEKAI_BRIDGE_H
#define TENSEKAI_BRIDGE_H
#include <stddef.h>
#include <stdint.h>

typedef struct { const char *name, *value; } pr_var;
typedef struct {
    const char *method, *uri, *query, *script, *content_type, *cookie, *authorization;
    const uint8_t *body;
    size_t body_len;
    const pr_var *vars;
    size_t vars_len;
    int profile, proto_num;
    void *stream;
    int diagnostic_mode;
} pr_request;
typedef struct {
    uint8_t *body, *headers;
    size_t body_len, body_cap, headers_len, headers_cap;
    int status, failed;
    uint64_t startup_ns, execute_ns, shutdown_ns, diagnostic_count, execution_failed;
} pr_response;
int pr_init(const char *ini, const char *binary, int inline_persistent, const char *extra_ini);
void pr_shutdown(void);
void pr_thread_init(void);
void pr_thread_shutdown(void);
int pr_execute(const pr_request *request, pr_response *response);
int pr_execute_deploy(const pr_request *req, pr_response *res, int action, int *ready);
void pr_free(pr_response *response);
int pr_persistent_execute(const pr_request *request,pr_response *response,const char *bootstrap,uint64_t generation);
int pr_auto_execute(const pr_request *request,pr_response *response,uint64_t generation,int *lifecycle_observed);
void pr_persistent_shutdown(void);
#endif
