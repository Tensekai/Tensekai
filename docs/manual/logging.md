# Logging and metrics

[Manual index](README.md) · [Configuration](configuration.md)

Verified source [b1bba37](https://github.com/Tensekai/Tensekai/commit/b1bba37d9350904089614b6f02e933f1285f6145), [regression + original baseline](https://github.com/Tensekai/Tensekai/actions/runs/48669949931), [CLI](https://github.com/Tensekai/Tensekai/actions/runs/48669949796), [artifact](https://github.com/Tensekai/Tensekai/actions/runs/48669949931/artifacts/16467910682).

Optional, per worker generation; omit the entire logging table to retain the original uninstrumented request path and PHP diagnostic behavior. Master audit is independent. No mandatory collector or network service.

| Key | Default | Valid values / meaning |
|---|---|---|
| logging.directory | required | Existing private worker-owned directory outside app root; config-relative or absolute |
| logging.access_log | true | bool; false requires metrics=true |
| logging.metrics | false | bool, private Unix socket |
| logging.queue_capacity | 4096 | 64–65536 events |
| logging.max_file_mib | 32 | 1–1024 MiB per JSONL file |
| logging.keep_files | 4 | 1–32 per generation |
| logging.history_files | 16 | 0–1024 closed files across generations |
| logging.slow_ms | 0 | 0–3600000 ms; zero disables slow flag |
| logging.redact_php_diagnostics | true | bool; suppress raw request SAPI diagnostic stderr when enabled |
| master audit_log | false | bool, optional structured stderr events |

## Setup

Create a dedicated directory outside the application root, owned by the actual satellite UID, mode 0700; administrator-controlled parent directories. Do not share it between tenants. Example (replace paths and user with deployed values):

```sh
install -d -m 0700 -o siteuser /var/log/tensekai/example-site
```

```toml
[logging]
directory = "/var/log/tensekai/example-site"
access_log = true
metrics = true
queue_capacity = 4096
max_file_mib = 32
keep_files = 4
history_files = 16
slow_ms = 1000
redact_php_diagnostics = true
```

Restart or activate an approved worker revision. Validation rejects unsafe directory ownership/mode, invalid ranges or both outputs disabled. Socket pathname must fit the OS Unix socket length limit.

## Request records and IDs

Bounded nonblocking queue and dedicated writer thread; no file I/O in the HTTP path. JSONL access records contain ts_unix_ms, request_id, method (standard or OTHER), peer_ip, effective_ip, transport, status (nullable if cancelled before response), body_bytes, duration_us, outcome (complete/cancelled/body_error), slow. No URL/path/query, headers, credentials, cookies or bodies. IP addresses may be personal data; restrict access and apply retention appropriate to the deployment.

IDs are a random 128-bit generation prefix and monotonic counter. Inbound X-Request-ID removed; response X-Request-ID and PHP TENSEKAI_REQUEST_ID provided. IDs identify the current request, not a distributed trace. Effective IP is the validated client identity (also on ACL/rate rejection); null if unavailable or malformed. Actual transport is not inferred from client headers. Worker-served ACME uses actual peer, no token. Bytes represent body frames yielded, not wire delivery; duration ends at body completion/drop, not network acknowledgment. HEAD/1xx/204/304 completed with zero bytes. Slow flag uses duration including body handling. Runtime events use kind=runtime, fixed event code, timestamp, nullable request ID and count: worker_started, worker_stopped, php_execution_failed, persistent_generation_unavailable, php_diagnostic.

## Rotation, retention and failures

Exclusive 0600 files access-PID-random-index.jsonl in pinned private directory. Rotate before size cap, keep at most configured generation file count, prune closed exact-name files across generations on startup/rotation, newest mtime first, excluding active locked files. Directory flock coordinates creation and pruning. Up to 4096 entries scanned; only regular same-UID private single-link files eligible; no symlinks or unrelated files. A contended maintenance lock defers pruning; current live files excluded from history limit. Retention is not an exact total disk quota, especially across generation overlap or after crashes. Stale metric sockets need operator cleanup. Not tamper-proof against same UID; no guaranteed delivery. Queue overflow drops events and increments counters; disk/rotation failure disables writer and records failure/drop counters, HTTP continues. Startup failures can reject activation. Graceful shutdown joins writer after worker shutdown; stalled filesystem may delay drain. No fsync guarantee.

## PHP diagnostics

With logging enabled, default redact_php_diagnostics=true counts request-scoped SAPI log_message calls and records one fixed php_diagnostic event per request with count; no raw message stored in structured output or printed by that callback. False additionally retains original raw stderr output. Runtime execution failures counted separately. This does not sanitize PHP file logs, user output, direct native stderr, startup/persistent bootstrap or existing master diagnostics. Use protected PHP INI and application logging policies. Never use this as a comprehensive secret-redaction guarantee.

## Metrics

Set access_log=false with metrics=true to collect counters and request IDs without JSONL or writer thread. One private Unix socket m-PID-random.sock mode 0600 per generation, accessible to worker UID/root; not a public HTTP route. Select live socket, e.g.:

```sh
curl --unix-socket /var/log/tensekai/example-site/m-PID-RANDOM.sock http://localhost/metrics
```

Socket example placeholder must be replaced. Only GET /metrics HTTP/1.0 or 1.1, 4096-byte request cap, 16 concurrent scrapes, 2s deadline. No public listener; use separately authorized local collection. Removed at graceful runtime drop, crash can leave stale file. Fixed-cardinality Prometheus counters (prefix tensekai_): requests_started_total, requests_finished_total, requests_cancelled_total, response_body_errors_total, response_body_bytes_total, log_records_dropped_total, log_write_errors_total, slow_requests_total, runtime_failures_total, php_diagnostics_total, responses_total{class="2xx|3xx|4xx|5xx"}. Gauges requests_active and native_admission_used. Histogram request_duration_seconds with buckets 0.001,0.005,0.01,0.025,0.05,0.1,0.25,1,5,30,+Inf, count and sum. Nontransactional atomic snapshot, counters reset across generations; no per-IP/path/ID labels.

## Master audit

Top-level master TOML:

```toml
audit_log = true
```

Structured TENSEKAI_AUDIT JSON lines on stderr, external protected collector/rotation (e.g. journald). Supervisor queue 1024, separate writer, dropped-record summary on exit. Lifecycle, worker start/exit/restart, catalog and deployment accepted/rejected events include configured site, PID, generation, success where applicable. Supported management commands with MASTER_TOML first argument log fixed command and result (not arguments or secrets); invalid/unreadable config cannot opt in, offline commands excluded. Master HTTP policy events log known site, actual peer, status, elapsed microseconds, write success, fixed code acme_challenge/https_redirect/invalid_policy_request; no path/query/token. Application handoff not duplicated. Unknown/unclassified host, pre-HTTP TCP/TLS failure, timed-out policies and standalone challenge responder outside scope. Existing raw diagnostics not changed. Blocked stderr can delay shutdown; external retention required.

## Verification and rollback

Sources [telemetry](../../src/telemetry.rs), [metrics](../../src/metrics.rs), [native bridge](../../native/bridge.c), [master audit](../../master/src/audit.rs), [ingress](../../master/src/http_ingress.rs). Tests [telemetry](../../tests/telemetry.py), [TLS handoff](../../tests/handoff_tls.py), [dual ingress](../../tests/dual_public_ingress.py), native Rust unit tests. Individual behavior tests passed; illustrative combined example source-reviewed, not executed verbatim. Restore prior approved worker/master config to disable; existing logs remain until retention/explicit administrator cleanup. If log writer fails inspect disk space, permissions and metrics; restart only after fixing cause.

Fixed original PHP baseline 4f446dc7006d7b8d6c10e1817e3bbeecc186c3db:

| Workload | RPS | p95 | p99 |
|---|---:|---:|---:|
| /ping C25 | -2.340% | +9.188% | +14.439% |
| /ping C100 | -2.220% | +1.537% | -1.464% |
| /route/172/999999 C25 | -2.541% | +2.292% | +1.652% |

All automated screens passed. C25 tail latency warrants follow-up measurement; do not reset baseline. Feature-off PHP benchmark, not enabled logging throughput or guarantee of no regression. Feature-on load/soak, operator retention/privacy policy and external collection acceptance remain release work.


### Cross-macroarea correction — atomic master audit framing

[Regression 48693185670](https://github.com/Tensekai/Tensekai/actions/runs/48693185670) compiled and passed TENSEKAI_REVERSE_PROXY_OK, TENSEKAI_REVERSE_PROXY_STREAM_OK and the proxy header unit test, then failed in simultaneous public HTTP/HTTPS routing when a TENSEKAI_AUDIT line could not be parsed as JSON (JSONDecodeError). The raw malformed line was not captured; source review found a concrete framing race: writeln! may issue separate writes for prefix, JSON and newline, and stderr locks only serialize threads within one process, not inherited descriptors or merged stdout. Construct a complete bounded record <= Linux PIPE_BUF and use a single libc write (retry EINTR only; count short/error writes as dropped); same framing for drop summary. Add concurrent pipe stress with 800 records and oversize rejection; retain strict existing integration audit assertions. This removes split audit writes, not a guarantee against external collectors or arbitrary third-party partial diagnostic writes, disk failure or loss. CLI passed. Re-run full functional checkpoint because the failure was managed integration; no benchmark and no new proxy feature in this correction. Prior Logging sign-off remains historical; this correction is documented and requires verification.
