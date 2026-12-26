# Reverse proxy HTTP/HTTPS, SSE and WebSocket

[Manual index](README.md) · [Configuration](configuration.md)

Verified source [effdaf6](https://github.com/Tensekai/Tensekai/commit/effdaf6400a153ad8d131f9521265b0779a5b807), [full regression and paired benchmark](https://github.com/Tensekai/Tensekai/actions/runs/48729861944), [public CLI](https://github.com/Tensekai/Tensekai/actions/runs/48729861925), [raw results](https://github.com/Tensekai/Tensekai/actions/runs/48729861944/artifacts/16494790895).

Optional worker configuration; omit [proxy] entirely to retain the normal PHP/static path. Up to 32 routes per worker. Optional grouped upstreams are documented in [load balancing](load-balancing.md); up to 64 total endpoints including single routes. Restart or activate a protected approved worker revision to change config; old and new generations have independent admission and connection pools. This is a native HTTP reverse proxy, not a forward proxy, FastCGI gateway, Node runtime, standalone load-balancing service or WAF.

| Key in [proxy] | Default | Range / meaning |
|---|---|---|
| allowed_remote | [] | Up to 32 unique explicit nonloopback IP:port endpoints; TLS required |
| max_inflight | 32 | 1–128 concurrent proxy requests/tunnels per generation |
| connect_timeout_ms | 3000 | 100–10000; includes TCP and TLS |
| timeout_ms | 30000 | 1000–300000; >= connect timeout |
| max_request_mib | 8 | 1–16 MiB |
| max_response_mib | 256 | 1–1024 MiB |
| pool_idle_per_route | 0 | 0–8 idle HTTP/1.1 connections per route |
| pool_idle_timeout_ms | 15000 | 1000–60000; reap about once per second |

| Key in [[proxy.routes]] | Default | Range / meaning |
|---|---|---|
| prefix | required | Unique normalized slash-terminated ASCII prefix, <=512 bytes |
| address | required for single endpoint | Literal IP:port; bracket IPv6; see endpoint restrictions |
| host | required for single endpoint | DNS/IPv4 name, <=253 bytes, each label <=63 bytes |
| tls | false | Verified upstream TLS when true |
| ca_file | absent | Required with TLS; protected PEM trust roots |
| forward_authorization | false | Also subject to PHP/Madosho.rules forwarding policy |
| stream_upload | false | Opt-in bounded streaming, otherwise buffered |
| sse_max_duration_ms | absent | 1000–3600000, opt-in extended SSE lifetime |
| sse_idle_timeout_ms | 15000 when enabled | 100–120000, <= SSE lifetime |
| websocket_max_duration_ms | absent | 1000–86400000, opt-in HTTP/1.1 upgrade |
| websocket_idle_timeout_ms | 30000 when enabled | 100–300000, <= WebSocket lifetime |
| websocket_origins | [] | Up to 32 unique exact HTTP(S) origins, <=512 bytes each |

## Local application and hybrid site

```toml
[server]
listen = "127.0.0.1:8080"

[application]
root = "/var/www/example"

[php]
entrypoints = []

[proxy]
max_inflight = 32
pool_idle_per_route = 4

[[proxy.routes]]
prefix = "/"
address = "127.0.0.1:3000"
host = "backend.example"
stream_upload = true
```

Create the application root and public directory, provision the upstream independently and use actual site listener/Host configuration. For managed sites retain the supervisor's approved listener, tenant and transport settings. An empty PHP entrypoints list starts without Zend or native database pools. For a mixed PHP/static site keep approved PHP entrypoints and choose e.g. /api/ for proxy traffic. Longest matching prefix wins; /api/ does not match /api or /apix/. Matching uses the normalized path after Madosho.rules and hotlink checks. Original encoded path and query forwarded unless rewritten; rewrites accept unambiguous ASCII URI-safe paths and explicit rewritten query, never client authority. No prefix stripping, URL redirect following or automatic retry. Upstream ordinary responses bypass the PHP response cache and are not recompressed.

## Remote TLS

```toml
[proxy]
allowed_remote = ["192.0.2.10:443"]

[[proxy.routes]]
prefix = "/remote/"
address = "192.0.2.10:443"
host = "backend.example"
tls = true
ca_file = "/etc/tensekai/upstream-ca.pem"
```

192.0.2.10 is a documentation address, not a real service. Only administrator-pinned literal destinations, never DNS resolution, inbound Host or arbitrary URLs. Loopback ports >=1024; nonloopback exact allowlist with TLS, port 443 or >=1024; no endpoint using worker listener port. Reject IPv4 unspecified, loopback as remote, link-local and >=224 first octet; IPv6 only global-unicast prefix 2000::/3 or ULA fc00::/7 without scope/flow. IPv4-mapped IPv6 not accepted as remote. Private networks can be deliberately approved, so deploy tenant network isolation and firewall egress rules as defense in depth; do not assume this is a host-wide SSRF firewall. No client-selected destination, DNS rebinding or redirect follow. Host configured independently of IP, used as TLS server identity and upstream HTTP Host with nondefault port. TLS uses only explicit PEM roots (max 256 KiB, 64 certificates), no insecure mode or automatic public trust store. CA outside app root, regular non-group/world-writable file owned by root or worker, isolated master requires protected root-owned CA and ancestors. Certificate/hostname verification remains mandatory.

## Headers, authorization and admission

Site access, trusted identity, rate/request limits, Basic Auth, Madosho.rules and hotlink run before proxy. Strip incoming hop-by-hop and Connection-nominated headers, Forwarded/X-Forwarded-*, CF-*, X-Real-IP, True-Client-IP, X-Request-ID and internal delivery headers; reconstruct Host, X-Forwarded-For/Proto from validated identity/scheme, optional generated telemetry request ID. Strip ordinary Sec-WebSocket-* unless valid dedicated handshake. Reject malformed nominated headers or nominations of Host, Content-Length, Transfer-Encoding, Authorization or Cookie. Authorization only when route opts in AND existing forwarding policy permits; Basic Auth consumes credentials. Ordinary cookies/headers forwarded; upstream must be trusted for these data. Response hop-by-hop/nominated/internal delivery headers removed; preserve ordinary status, application body, duplicate Set-Cookie. Existing response policy/custom server errors apply; application error bodies not replaced. No arbitrary CONNECT, TRACE or Expect; unsupported upgrades rejected. Proxy admission is nonblocking and separate from PHP admission. Existing site request lease follows response; upgraded tunnel retains lease as well. HTTP response bandwidth and WebSocket configuration cannot coexist (validation rejects), because tunnel traffic is not HTTP body pacing.

## Body streaming and pooling

Known oversized Content-Length/size hint rejected before upstream connection (413; client writing concurrently may see connection close). Buffered default reads at most configured MiB; stream_upload forwards bounded body frames with backpressure, no full-body buffering, discards trailers. Streaming unknown-length overflow may deliver a partial body before rejection; never promise rollback. Early upstream response may precede full upload; incomplete connections not reused. Admission 503; upload timeout 408 when detected in upload, upstream failure 502, connection/header deadline 504; timeout/error or byte limit after headers aborts response stream rather than sending another status. Ordinary absolute deadline covers body, connect, headers and download. Body sizes are application bytes, not network framing. HTTP/1.1 upstream, fresh TCP/TLS by default. Optional idle pool isolated by route, site and generation, <=64*8 idle plus <=128 admitted requests; only complete HTTP/1.1 request/response without Connection: close is returned. Cancel/error/deadline drops connection, expired/closed sender replaced only before sending. Never replay after send_request, even GET. Idle reaper runs roughly every second. No automatic retries or redirect following.

## SSE

```toml
[[proxy.routes]]
prefix = "/events/"
address = "127.0.0.1:3000"
host = "backend.example"
sse_max_duration_ms = 3600000
sse_idle_timeout_ms = 30000
```

Only GET 200 text/event-stream (including parameters) receives extended response lifetime after headers, initial header/connect deadline unchanged. Stream immediately, no-store, remove Expires, no pooled connection reuse; response byte cap still applies. Reset idle timer on nonempty data; slow downstream/backpressure can count toward deadline. Client/app manages Last-Event-ID and reconnect; no buffering full stream.

## WebSocket

```toml
[[proxy.routes]]
prefix = "/ws/"
address = "127.0.0.1:3000"
host = "backend.example"
websocket_max_duration_ms = 3600000
websocket_idle_timeout_ms = 30000
websocket_origins = ["https://example.com"]
```

HTTP/1.1 GET version-13 upgrade only, no body, verify key, exact upstream 101/Upgrade/Connection/accept and selected offered protocol; no extension negotiation (offers stripped, unsolicited extensions rejected). Present Origin must exactly match configured serialized origin, no trailing slash; empty list rejects any present Origin, missing allowed for nonbrowser clients. Origin is not authentication. Dedicated fresh HTTP or TLS upstream connection, never pool or retry. Opaque bidirectional bounded 8 KiB buffers, activity watchdog and absolute lifetime, retain proxy permit and site request lease until tunnel exit. Non-101 upstream handshake becomes 502; client reconnects on idle/total deadline or deployment/shutdown. No frame-level enforcement, compression, HTTP/2 extended CONNECT, tunnel bandwidth pacing or guarantee of WebSocket session migration. Logging measures HTTP 101 handshake, not full upgraded tunnel traffic.

## Verify, troubleshoot and rollback

Use the deployed internal runtime's --check-config with approved config before activation. Test local upstream and CA/hostname first; check route prefix, listener conflict, allowlist, worker UID, egress, origin and deadlines. Verify new revision before removing old; restore previously accepted config if needed. Do not disable TLS verification to resolve 502. Server-generated errors intentionally omit raw upstream details. Relevant sources [proxy](../../src/reverse_proxy.rs), [routing](../../src/main.rs), [config](../../src/config.rs), [master](../../master/src/supervisor.rs). Automated tests [HTTP and remote TLS](../../tests/reverse_proxy.py), [streaming/pool/SSE](../../tests/reverse_proxy_stream.py), [WebSocket](../../tests/reverse_proxy_websocket.py), [managed dual ingress](../../tests/dual_public_ingress.py). All passed, including negative handshake and absolute lifetime, isolated deployments and real pinned nonloopback TLS on runner. Examples source-reviewed, not executed verbatim. Managed HTTP(S) proxy exercised; managed WebSocket-specific soak/acceptance and feature-on throughput remain release work.

## Closing benchmark

Fixed original commit 4f446dc7006d7b8d6c10e1817e3bbeecc186c3db, unchanged fixtures, paired screen. Earlier candidate 09ee2dc failed ping C25; proxy future was isolated behind a boxed future created only on matching route, Upgrade lookup avoided when not needed. Current exact candidate:

| Workload | RPS | p95 | p99 |
|---|---:|---:|---:|
| /ping C25 | -0.559% | -3.977% | -13.028% |
| /ping C100 | -0.491% | +0.809% | +0.855% |
| /route/172/999999 C25 | -0.696% | +0.736% | +1.646% |

All automated gates passed (RPS >=95%, p95 <=110%; p99 recorded). This is the feature-off direct uncached PHP screen, not a proxy load test or proof of causation for prior variation. [Previous failed results](https://github.com/Tensekai/Tensekai/actions/runs/48700251626/artifacts/16480333703) retained. No production readiness claim.
