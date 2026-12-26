# Load balancing — verified

[Manual index](README.md) · [Reverse proxy](proxy.md) · [Configuration](configuration.md)

Verified source [f117c48](https://github.com/Tensekai/Tensekai/commit/f117c48246075a6c37b5cee7084a1a4bec4eee89), [full regression and paired benchmark](https://github.com/Tensekai/Tensekai/actions/runs/48733312500), [CLI](https://github.com/Tensekai/Tensekai/actions/runs/48733312535), [raw results](https://github.com/Tensekai/Tensekai/actions/runs/48733312500/artifacts/16495114513).

Load balancing is optional within a proxy route. Single-endpoint address/host/tls/ca_file configuration remains supported and must not be mixed with a group. Longest normalized prefix and existing access/rewrite/authorization policies apply before proxy forwarding. All group members obey the same pinned destination and CA constraints documented in the proxy manual; configure approved services and network isolation independently.

| Group-only key in [[proxy.routes]] | Default | Meaning |
|---|---|---|
| upstreams | absent | 2–8 endpoint tables; <=64 total endpoints per worker including single routes |
| balance | round_robin | round_robin or weighted_round_robin |
| max_fails | 2 | 1–10 consecutive observed upstream failures |
| fail_timeout_ms | 10000 | 100–300000 ms quarantine |
| failure_statuses | [] | unique subset of 502, 503, 504; count without retry |

| Key in [[proxy.routes.upstreams]] | Default | Meaning |
|---|---|---|
| address | required | unique literal SocketAddr within group |
| host | required | DNS/IPv4 name for HTTP Host and TLS verification |
| tls | false | verified TLS; mandatory for remote endpoint |
| ca_file | absent | protected PEM trust roots, required for TLS |
| weight | 1 | 1–100; must be 1 for round_robin |

```toml
[proxy]
pool_idle_per_route = 2

[[proxy.routes]]
prefix = "/api/"
balance = "weighted_round_robin"
max_fails = 2
fail_timeout_ms = 10000
failure_statuses = [502, 503, 504]

[[proxy.routes.upstreams]]
address = "127.0.0.1:3000"
host = "backend.example"
weight = 3

[[proxy.routes.upstreams]]
address = "127.0.0.1:3001"
host = "backend.example"
weight = 1
```

Provision both backends before starting. The example assumes an existing valid worker configuration. Smooth weighted round robin selects roughly 75/25 percent with healthy members, not a guarantee of equal latency or CPU load. No cookie/IP stickiness, active probing or retry; applications should share session state when needed. Each request/SSE stream/WebSocket tunnel stays with its selected member. Health selection and pool state are private to the route, worker and generation, reset on restart or approved deployment. Pool idle bound applies per endpoint (up to 64*8 idle across routes), global admission unchanged. No DNS discovery or client-selected destination.

## Passive recovery and errors

Connection/TLS/HTTP header failures count toward max_fails, except uncertain client upload failures before completion. Configured response statuses count and are forwarded unchanged for ordinary HTTP. Successful valid headers reset consecutive failures; WebSocket health is determined at handshake (non-101 becomes existing 502; refusal not in configured status list generally counts as reachable; invalid 101/protocol errors count as failure). Body errors, downstream cancellation and idle/total tunnel termination after headers do not count. A member crossing threshold is excluded for fail_timeout_ms; after expiry one half-open request tries a fresh connection. Cancelled/invalid client attempts release probe without counting; stale outcomes cannot reverse quarantine. When all members unavailable, HTTP 503 with Retry-After: 1; retry hint is not guaranteed recovery time. A failed request is never replayed to another member, even if failure occurred before sending. A POST may already have committed when upstream drops before response. Preserve application idempotency and reconcile uncertain writes. Configured failure-status connections are not returned to pool; half-open ordinary requests clear idle sockets and connect fresh. Existing proxy timeout/body/security checks remain unchanged.

Validate candidate config with internal runtime --check-config, then restart or activate approved revision. Managed supervisor validates nested CA paths including ancestors. Restore previous accepted revision for rollback. Examples reviewed against source, not executed verbatim. See [selector](../../src/load_balance.rs), [proxy](../../src/reverse_proxy.rs), [integration](../../tests/load_balancing.py) and [managed deployments](../../tests/dual_public_ingress.py). Tests cover equal/weighted distribution, quarantine/recovery, route isolation, no replay after committed write, invalid configs and five managed ingress variants. Existing SSE/WS single-route regression passed; dedicated grouped stream soak and feature-on throughput still needed before release.

## Closing benchmark

Immutable original baseline 4f446dc7006d7b8d6c10e1817e3bbeecc186c3db. All direct uncached PHP regression gates passed. This is not a load-balanced feature-on throughput measurement.

| Workload | RPS | p95 | p99 |
|---|---:|---:|---:|
| /ping C25 | -1.180% | -1.203% | -5.993% |
| /ping C100 | +0.573% | -0.355% | -1.400% |
| /route/172/999999 C25 | -0.869% | +0.893% | +1.634% |
