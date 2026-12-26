# HTTP access, resource limits and response policies

[Manual index](README.md) · [Configuration reference](configuration.md)

Verified at [1df1382](https://github.com/Tensekai/Tensekai/commit/1df1382d81e01fcbc0d1c850e55e2c8a7f137b56), [full regression and benchmark](https://github.com/Tensekai/Tensekai/actions/runs/48528011462), [public CLI](https://github.com/Tensekai/Tensekai/actions/runs/48528011437) and [raw performance artifact](https://github.com/Tensekai/Tensekai/actions/runs/48528011462/artifacts/16395604626). Automated feature gate passed; not a stable production release.

Optional administrator-owned worker TOML settings below are inactive if omitted, except built-in browser error presentation. Restart or publish an approved immutable worker revision to change them. They apply per site/process generation, not across independent sites or overlapping old/new revisions. No Redis or external service required.

| Worker key | Type / default | Scope and valid values |
|---|---|---|
| access.allow, access.deny | string arrays, [] | Up to 256 canonical IPv4/IPv6 CIDRs or addresses each; deny wins |
| access.trusted_proxies | string array, [] | Up to 256 CIDRs/addresses, no /0 |
| access.forwarded | enum, off | off, x_forwarded_for, cloudflare; non-off requires trusted proxies |
| access.forwarded_scheme | bool, false | Requires trusted identity mode |
| access.rate.requests_per_second | integer, required in table | 1–100000, per effective IP |
| access.rate.burst | integer, required in table | 1–100000 |
| access.rate.max_clients | integer, 16384 | 64–262144, multiple of 64 |
| access.connections.max_total | integer, required in table | 1–65536 live TCP sockets per generation |
| access.connections.max_per_ip | integer, 0 | 0–max_total; 0 disables per-socket-peer limit |
| access.requests.max_total | integer, required in table | 1–65536 active HTTP requests per generation |
| access.requests.max_per_ip | integer, 0 | 0–max_total; per effective client IP |
| server.http2_max_streams | optional integer, omitted | 1–1024 concurrent streams per connection |
| access.basic_auth.realm | string, required | 1–128 printable ASCII, excluding quote and backslash |
| access.basic_auth.max_verifications | integer, 4 | 1–16 concurrent password checks |
| access.basic_auth.users | table, required | 1–128 usernames, each 1–128 ASCII nonspace/no colon, Argon2id PHC values |
| access.hotlink.prefixes | string array, required | 1–32 unique canonical slash-terminated prefixes |
| access.hotlink.allowed_hosts | string array, required | 1–128 exact case-insensitive DNS/IPv4 names, no wildcard |
| access.hotlink.allow_missing | bool, false | Allow absent Referer |
| access.bandwidth.bytes_per_second | integer, required | 1024–1073741824 per response body |
| response.headers | string map, {} | Up to 32 supported headers, values <=4096 bytes |
| response.routes | array of tables, [] | Up to 32 unique canonical slash-terminated prefixes and header maps |
| response.errors | string-to-path map, {} | Up to 16 entries; allowed codes 403/404/405/406/413/429/500/502/503/504 |

## IP access and trusted reverse proxies

Deny wins over allow. Nonempty allow requires a match; empty allow otherwise permits. IPv4-mapped peers normalize to IPv4; use ordinary IPv4 CIDRs for ranges. CIDRs must be canonical network addresses. Socket peer is the default identity; client-supplied forwarding headers cannot establish trust. Configure narrow trusted proxy CIDRs and ensure the proxy appends the observed sender or overwrites client-provided values, and restrict origin reachability independently.

X-Forwarded-For mode accepts exactly one consolidated header (<=2048 bytes, <=32 plain IP addresses), walks right-to-left to the first untrusted hop, and rejects missing/invalid/duplicate/nominated headers and all-trusted chains. Cloudflare mode accepts one plain CF-Connecting-IP from configured direct peers only; maintain the provider CIDRs yourself. Forwarded scheme, when enabled, accepts one strict X-Forwarded-Proto http/https after trusted identity validation. Untrusted claims ignored. Invalid trusted forwarding returns 400, ACL denial 403. PHP REMOTE_ADDR becomes effective IP; REMOTE_PORT=0 for forwarded identity; REQUEST_SCHEME/HTTPS reflect effective scheme. Active identity policy suppresses raw forwarding headers in CGI. Scheme does not establish actual TLS or authorize Basic Auth.

```toml
[access]
allow = ["192.0.2.0/24", "2001:db8::/32"]
deny = ["192.0.2.15"]
trusted_proxies = ["10.0.0.10"]
forwarded = "x_forwarded_for"
forwarded_scheme = true
```

Use actual administrator-controlled proxy addresses, not the illustrative networks. Direct deployment can omit the last three keys. Access runs before Madosho.rules, PHP and cache. Reserved ACME HTTP-01 responder remains exempt from HTTP policy. 

## Rate, TCP and HTTP limits

```toml
[server]
http2_max_streams = 64

[access.rate]
requests_per_second = 20
burst = 40
max_clients = 16384

[access.connections]
max_total = 1024
max_per_ip = 32

[access.requests]
max_total = 256
max_per_ip = 16
```

Rate is a token bucket, 64 randomized shards with bounded per-shard capacity; idle entries cleaned at capacity once/sec after max(60s, burst/rate). Exhausted bucket 429 Retry-After:1; contended/full shard 503, no active-client eviction or queue. State resets on generation change. TCP limits use actual socket peer, not forwarded IP. One lease follows accepted socket through TLS, keepalive and H2; shared across dual HTTP/HTTPS ports of same worker. Rejection closes new socket before TLS/HTTP; master classification has separate existing bounds. HTTP request limit uses effective IP, includes H2 streams and holds lease until final response body ends/drops; excess 429 Retry-After:1. Does not guarantee kernel buffers drained or replace native PHP admission after disconnect. 

Explicit HTTP/2 cap advertises SETTINGS_MAX_CONCURRENT_STREAMS and enables bounded Hyper H1/H2 serving (4096 connection tasks per worker, 30s H1 header timeout and graceful drain up to 30s). Direct TLS then uses native bounded handshake listener. Omitted setting retains existing serving path. All limits are independent and local to a process generation; no distributed quota.

## Basic Authentication

Site-wide only, actual TLS required (plaintext 403 without challenge), not a forwarded HTTPS claim. Applies before rewrite/static/cache/PHP, reserved ACME exception. Missing/wrong credentials return 401 with WWW-Authenticate, duplicated/nominated Authorization 400, saturated verifier 503. Uses bounded blocking Argon2id verification, unknown-user dummy check. Authorization consumed and not forwarded to PHP; no credential logging. Internal PHP response cache disabled for protected site and successful authenticated responses private,no-store. No path-specific Basic Auth.

Use a unique strong password and generate a PHC hash offline with Argon2id v19, m=19456 KiB, t=2, p=1, 32-byte output and encoded salt 16–64 characters. Example with PHP CLI if Argon2id is available (read password without shell history and protect output):

```sh
php -r '$p = rtrim(fgets(STDIN), "\r\n"); echo password_hash($p, PASSWORD_ARGON2ID, ["memory_cost"=>19456,"time_cost"=>2,"threads"=>1]), PHP_EOL;'
```

```toml
[access.basic_auth]
realm = "Private"
max_verifications = 4
[access.basic_auth.users]
admin = "<REPLACE_WITH_ARGON2ID_PHC_HASH>"
```

Placeholder is intentionally invalid; do not use it as a password. Protect worker config and backups; root-owned, readable only by necessary worker group for isolated hosting. Remove the table only if the site should become publicly accessible. Change password through approved config revision.

## Headers and errors

```toml
[response.headers]
X-Frame-Options = "DENY"
Strict-Transport-Security = "max-age=31536000"

[response.errors]
"404" = "/etc/tensekai/errors/404.html"

[[response.routes]]
prefix = "/assets/"
[response.routes.headers]
Access-Control-Allow-Origin = "https://example.com"
```

Site headers first, then matching original normalized URL prefix maps shortest to longest. Prefixes canonical slash-terminated ASCII paths, <=512 chars, letters/digits/slash/underscore/hyphen. Supported headers: Content-Security-Policy, Content-Security-Policy-Report-Only, Referrer-Policy, Permissions-Policy, X-Frame-Options, X-Content-Type-Options (nosniff only), Strict-Transport-Security (actual TLS only), Cross-Origin-Opener-Policy, Cross-Origin-Resource-Policy, Cross-Origin-Embedder-Policy, Access-Control-Allow-Origin (exact HTTP(S) origin or *), Access-Control-Allow-Methods, Access-Control-Allow-Headers, Access-Control-Expose-Headers, Access-Control-Max-Age, Cache-Control (no-store or private, no-store only). No automatic CORS preflight/credential enablement; existing credentialed CORS origin not widened. Reserved framing, Set-Cookie, hop-by-hop and arbitrary fields rejected. Cannot weaken existing no-store. Original application response stored before decoration; no auth bypass.

Custom error files must be UTF-8 HTML regular files, 1–65536 bytes, outside application root, root/worker-owned, not group/world writable, read once at startup; relative paths use config directory. Preserve original status and relevant protocol headers, HEAD length, no-store/nosniff/CSP. No PHP execution; application-generated errors and cached PHP responses are never replaced, unknown Host and ACME reserved response unaffected. Configured custom template takes priority. For explicit positive text/html Accept, built-in server errors (400,401,403,404,405,408,413,429,500,502,503,504) render the approved Tensekai mark and neutral text without reflected paths or version; otherwise retain prior text/empty body. No official PHP logo bundled pending asset/license review. Browser and non-browser server errors get no-store/Vary: Accept where built-in policy applies. Application error status/body preserved.

## Hotlink protection and bandwidth

```toml
[access.hotlink]
prefixes = ["/assets/"]
allowed_hosts = ["example.com"]
allow_missing = true

[access.bandwidth]
bytes_per_second = 1048576
```

Original and rewritten paths checked for hotlink policy. Referer must be one valid HTTP(S) absolute URL with exact allowed hostname (port ignored); duplicates, nominated header, malformed or unlisted host rejected 403. Header is forgeable, privacy tools may remove it. Not authentication and not protection for arbitrary internal targets. Matched successful static/PHP responses private,no-store and skip PHP cache. Scope narrowly to public assets.

Bandwidth is per response encoded body bytes, not aggregate per IP/site and not wire/header accounting. Demand-driven pacing, first chunk immediate, quantum <=16 KiB or 0.1s, no producer queue or accumulating credit; independent streams multiply rate. Preserves length, HEAD and trailers. Kernel buffers and scheduler affect actual network throughput; choose compatible stream timeout.

## Troubleshooting and rollback

Check configuration before activating; unknown keys, invalid ranges, untrusted /0, malformed hashes or inaccessible template files fail startup. Check proxy configuration on 400, ACL/Referer/TLS on 403, credentials on 401, rate/request caps on 429, verifier or state capacity on 503. TCP cap can cause connection reset without HTTP status. Roll back by restoring last approved config; generation-local counters reset. Do not disable security policies merely to pass tests or expose a private application directory.

## Verification

Sources: [access](../../src/access.rs), [connection limit](../../src/connection_limit.rs), [request limit](../../src/request_limit.rs), [HTTP/2](../../src/http2_limit.rs), [auth](../../src/basic_auth.rs), [response](../../src/response_policy.rs), [errors](../../src/error_pages.rs), [hotlink](../../src/hotlink.rs), [bandwidth](../../src/bandwidth.rs). Integration tests: [access](../../tests/access_policy.py), [TCP](../../tests/connection_limit.py), [auth/cache/concurrency](../../tests/http_access_extended.py), [headers/errors](../../tests/response_policy.py), [hotlink/pacing](../../tests/hotlink_bandwidth.py), [managed TLS](../../tests/handoff_tls.py), [dual ingress](../../tests/dual_public_ingress.py). Individual behaviors tested; combined examples and hash-generation example source-reviewed, not independently executed verbatim.

Fixed original uncached PHP baseline `4f446dc7006d7b8d6c10e1817e3bbeecc186c3db`:

| Workload | RPS | p95 | p99 |
|---|---:|---:|---:|
| /ping C25 | -1.911% | -2.788% | -11.561% |
| /ping C100 | -0.011% | -1.638% | -0.982% |
| /route/172/999999 C25 | -0.086% | +0.649% | +2.279% |

All gates passed. This is a feature-off direct PHP regression screen, not enabled-policy throughput, aggregate bandwidth or attack-load validation. Dedicated feature-on performance, soak and security audit remain final release work.
