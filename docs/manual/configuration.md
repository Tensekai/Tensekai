# TOML configuration reference

[Manual index](README.md) · Sources: src/config.rs, master/src/supervisor.rs, master/src/cgroup.rs, master/src/observer.rs, master/src/acme_policy.rs, src/edge.rs. Unknown keys rejected by the current schemas. Use exact names; no speculative keys. Paths resolved relative to the containing config unless noted. Inline tables must be on one line in the currently used TOML parser.

**Kamisho (神書)** names the protected server-wide Kami configuration. The published v0.3.0 packages use `/etc/tensekai/master.toml`. This is distinct from each worker's TOML configuration, each application's private `Madosho` (no extension), and optional `Madosho.rules` HTTP rules. Follow the filenames of the installed package.

## Worker / standalone TOML

| Key | Type and default | Rules |
|---|---|---|
| server | table, optional | Defaults below |
| server.listen | socket string, 127.0.0.1:8080 | Nonzero loopback for standalone; managed public endpoint matches master |
| server.php_threads | integer, available CPU count capped 128 (fallback 4) | 1–128; static-only does not start PHP threads |
| server.max_inflight | integer, max(128, threads*4) normally | threads–4096; explicit php.isekai table defaults to threads × count and requires exact equality; registered snapshot default width 32 requires at least threads × width |
| server.hosts | string array, [] | Up to 128 valid DNS/IPv4 names; managed explicit nonempty exact allowlist |
| server.tls | optional table | certificate + private_key required if present |
| server.tls.certificate | path | PEM, regular file outside application root |
| server.tls.private_key | path | PEM, regular file outside application root |
| server.tls.reject_expired | bool false | Opt-in reject new TLS handshakes outside loaded leaf validity, disables TLS resumption/early data (candidate) |
| application | required table | |
| application.root | required path | Existing private app directory |
| application.public | path, "public" | Resolved from app root; strict child directory |
| application.observer_root | optional path, application root | Canonical tenant directory containing the application root; config-relative, not the filesystem root. |
| php | table, optional | |
| php.ini | path, "php.ini" | Required existing file outside app root when entrypoints exist |
| php.entrypoints | optional string array | Omitted: automatic regular public PHP discovery (up to 4096 scripts, depth 32, bounded directory scan, no hidden/vendor/node_modules/symlink paths). Explicit: up to 128 normalized existing .php paths; authoritative allowlist. |
| php.application_roots | optional table | Map a nested URL mount to a distinct private root relative to application.root. Requires its approved index.php and rejects roots in the public directory. |
| php.forward_authorization | bool, true | Admin forwarding policy |
| php.runtime_id | optional string | Managed deploy revision runtime override; not runtime installer in standalone |
| php.extensions | string array, [] | Catalog module selection, max 128 unique lowercase names; managed only |
| php.required_extensions | string array, [] | Zend startup presence gate, max 128 unique lowercase names |
| php.locked_ini | string array, [] | Managed INI readback names, max 128, ASCII alnum/underscore/dot |
| php.persistent | bool, false | Experimental callback mode, single /index.php |
| php.persistent_bootstrap | optional path | Legacy separate private PHP bootstrap, relative to app root; conflicts with persistent=true |
| php.persistent_auto | bool, false | Legacy automatic registration experiment. Requires PHP entrypoints; conflicts with explicit persistent or persistent_bootstrap. Do not use for normal Madosho admission. |
| php.persistent_watch_exclude | optional path array | Up to 128 relative normalized paths, <=1024 bytes each; excludes cannot cover public/index.php or generation marker. Default excludes .git, node_modules, storage/logs, storage/framework/cache, storage/framework/sessions, storage/framework/views, public/uploads, routing error log. Do not hide deployed application source. See persistent_watch.rs. |
| php.restore_verify_interval | positive integer, 1024 | Supplementary complete-byte verification period; mandatory restore always executes. Non-default values rejected outside registered snapshot/fleet or restricted owner diagnostics. |
| php.restore_verify_step | integer, 1 | Additional checks per interval, 0 through interval. Zero disables supplementary sampling only. |
| php.isekai.count | integer, 32 when table supplied | Parser 1–32; registered production Isekai requires 2–32 prewarmed worlds. Explicit table requires persistent=true, 1–4 owners and no automatic/alternate bootstrap. |
| php.isekai.prewarm | optional integer, defaults count | Parser 0..count; production requires exactly count. |
| php.isekai.adaptive | bool, true | Historical experimental selection; not a promise of dynamic production world resizing. Use default registered admission; see [tuning](tuning.md). |


Extension and locked lists require PHP entrypoints. Classic supports normal PHP; normal registered Isekai is declared by Madosho and qualifying Maseki, without a manual generation marker. Legacy callback mode has a different private-marker contract; see [PHP guide](php-databases.md). TLS settings for first pending managed ACME site differ: omit server.tls initially while server.listen remains primary HTTPS endpoint.

## Kami / supervisor TOML

**Sekai (世界)** is the managed hosting space configured by each `[[sites]]` table. The existing TOML keys remain unchanged. In isolated hosting mode, independent Sekai have distinct Unix UID/GID, worker config and resource groups; multiple domains and applications may exist inside one Sekai. The request-level Isekai is a different boundary.

| Key | Type / default | Meaning |
|---|---|---|
| listen | required socket | Primary endpoint |
| http_listen | optional socket | Secondary HTTP, distinct port, public TLS primary required |
| tls | bool, false | Primary TLS |
| public_tls | bool, false | Opt-in public TLS descriptor handoff |
| public_http | bool, false | Opt-in public single HTTP handoff; incompatible with public_tls/tls |
| isolate_users | bool, false | Root-controlled distinct UID/GID workers |
| restart_workers | bool, false | Bounded supervised restart attempts |
| cgroup_parent | optional path | Dedicated delegated cgroup v2 directory, cpu/memory/pids controllers enabled |
| sites | required array of tables | 1–64 sites, <=256 hosts total |
| runtimes | map, {} | Runtime catalog |
| catalog_marker | optional path | Protected live catalog marker; isolated mode |
| acme_renewal | optional table | Global policy; see below |
| audit_log | bool, false | Structured master audit events |
| http3 | bool, false | Requires isolated public TLS, cgroup parent, concrete listen IP; see HTTP/3 |
| tls_notifications | optional table | Protected event queue and optional delivery hook |
| process_state_dir | optional absolute path | Root-owned 0700 existing state directory; isolated root/cgroups required |

Single-listener mode omit site.transport. Dual-listener mode requires site.transport exactly http, https or both. Public handoff requires isolated cgroups, catalog runtime and hot deploy for every site; privileged listener port must be 80 for HTTP or 443 for HTTPS, nonprivileged test ports permitted. ACME scheduling/issuance specifically requires standard ports 80 and 443.

### Each [[sites]]

| Key | Type / default | Rules |
|---|---|---|
| hosts | required string array | 1–128 exact names, globally unique case-insensitively |
| transport | optional string | http / https / both in dual mode only |
| runtime | path, absent by default | Direct executable; mutually exclusive with runtime_id |
| runtime_id | optional string | Registered runtime, required for public handoff |
| config | required path | Existing worker TOML; deploy marker selects accepted revision |
| uid, gid | optional integers | Required isolated mode, distinct per site, >=1000, not 65534 or u32::MAX |
| env | string map, {} | Admin-controlled documented database/profiling keys and TENSEKAI_APP_*; private runtime, CI, snapshot and handoff flags rejected |
| limits | optional table | Required with cgroup_parent |
| deploy | optional table | Protected hot-deploy marker and resource reserve |
| persist_madosho_rules | bool, false | Durable protected rules, isolated cgroups required |
| validate_portable_ini | bool, false | Managed portable INI guard, isolated catalog site |
| redirect_https | bool, false | TLS-only site dual HTTP policy; not both |
| acme_webroot | optional absolute path | Unique protected challenge root with .well-known/acme-challenge |
| initial_tls | bool, false | Dual both + ACME root; permits first revision without TLS; no downgrade after activation |
| acme_email | optional string | Enroll managed ACME; standard ports, catalog/deploy required |
| acme_renewal | optional table | Per-site overrides; no enrollment by itself |
| acme_fallback | optional table | Manual-primary / standby policy; see below |
| shared_downloads | bool, false | Shared site download broker; isolated cgroups required |
| processes | array of tables, [] | Managed foreground processes; command and limits required, auto_start false; see process manager |

### Resource and generation limits

Resource limits [sites.limits]: `cpu_millis` 10–128000 (1000 ≈ one logical CPU quota); `memory_mib` 64–1048576; `pids_max` 16–4096. All required if limits configured. [sites.deploy]: required `marker` path, `generation_memory_mib` 64 to half site memory and `generation_pids_max` 16 to half site PID budget. Reserve permits simultaneous active and candidate generations. Root-owned protected directory, root-private marker containing only local .toml basename, immutable revisions. Never re-use an old revision filename with changed contents. Master keeps .MARKER.last-good. Site config/private key mode 0640 root:site-group is a suitable convention; root master and marker 0600. Protected parent directories must not be group/world writable.

Additional [sites.deploy] settings (optional):

| Key | Type/default | Purpose / constraints |
|---|---|---|
| require_k128 | bool, false | Require the protected K128 profile; immutable release validation and all 32 contexts prewarmed per owner. Retirement deadline becomes 60 s rather than ordinary 10 s. |
| source_root | path, absent | Enable automatic immutable source deployment; requires require_k128=true, unique canonical absolute source directory separate from release store. |
| source_observer_root | path, absent | Wider protected canonical absolute ancestor of source_root; distinct from source_root and release store. Requires source_root. |
| source_owner_uid | optional integer | Authorized source owner (default site UID), >=1000, not 65534 or u32::MAX; requires source_root. |

Use the protected managed source deployment workflow, not arbitrary request-driven reload. Do not combine these keys with unqualified public/mixed Isekai profiles. Reserve enough CPU, memory, PIDs and DB connections for overlapping generations.

### Runtime catalog and packages

```toml
[runtimes.php85]
binary = "/opt/tensekai/runtimes/8.5.13/runtime"
php_version = "8.5.13"
```

Each runtime requires binary and exact php_version. Optional package table: manifest canonical absolute path named manifest.toml and sha256 trusted lowercase hex digest. Manifest schema=1 has php_version, architecture, binary_sha256, defaults_sha256 and adjacent runtime/defaults.ini. Schema=2 adds cli_sha256 and matching adjacent php-cli; the catalog CLI pin must match the package. Verify trusted digest independently; hash is not a signature.

| Key in runtimes.ID | Type/default | Rules |
|---|---|---|
| binary | path, required | Protected native HTTP runtime |
| php_version | string, required | Exact version |
| package | optional table | Isolated catalog; manifest and sha256 required |
| cli | optional table | Isolated catalog; binary and sha256 required; different from HTTP runtime |
| extensions | map, {} | Up to 128 approved shared modules, dependency validation |
| isekai_owner | optional table | Historical separate owner pin, not normal registered Isekai admission; isolated catalog, binary/sha256/protocol=wordpress-frontend-v1 required. Do not infer WordPress Isekai support. |

 Each [runtimes.ID.extensions.NAME] requires path, version, sha256; requires defaults to [] module dependencies. Extension paths are protected approved .so files, dependency closure checked, no arbitrary tenant loading. Live catalog revisions retain previous identities and use root-private marker, structure [runtimes.ID] as above. See [CLI](cli.md), [extensions](https://github.com/Tensekai/Tensekai/blob/v0.3.0-rc.1/docs/EXTENSIONS.md), [runtime architecture](https://github.com/Tensekai/Tensekai/blob/v0.3.0-rc.1/docs/MULTI-PHP.md).

### ACME renewal policy (candidate under CI)

```toml
acme_renewal = { enabled = true, strategy = "ari", percent = 67 }
```

At root or inside [[sites]] before its child tables. enabled defaults true at both levels, effective global AND site; global false vetoes site true. strategy = "ari" (default) or "percent"; site overrides global. percent = integer 50–90, default 67 of elapsed certificate lifetime, site overrides global. Only acme_email enrolled sites are included in periodic renewal. Explicit administrator issuance remains available; no automatic enrollment of manual certs. [TLS guide](tls.md).

### Full dual public candidate example

Not an install script. Create/protect all paths, cgroups, users, markers and actual DNS first; run in a test environment. Master TOML:

```toml
listen = "0.0.0.0:443"
http_listen = "0.0.0.0:80"
tls = true
public_tls = true
isolate_users = true
restart_workers = true
cgroup_parent = "/sys/fs/cgroup/tensekai"
acme_renewal = { enabled = true, strategy = "ari", percent = 67 }

[runtimes.php85]
binary = "/opt/tensekai/runtimes/8.5.13/runtime"
php_version = "8.5.13"

[[sites]]
hosts = ["shop.example.com"]
transport = "both"
initial_tls = true
runtime_id = "php85"
config = "/etc/tensekai/shop/site-v1.toml"
uid = 12001
gid = 12001
persist_madosho_rules = true
acme_webroot = "/var/lib/tensekai/acme/shop"
acme_email = "admin@example.com"
acme_renewal = { strategy = "percent", percent = 75 }

[sites.limits]
cpu_millis = 2000
memory_mib = 1024
pids_max = 128

[sites.deploy]
marker = "/etc/tensekai/shop/active.marker"
generation_memory_mib = 512
generation_pids_max = 64
```

First worker TOML site-v1.toml:

```toml
[server]
listen = "0.0.0.0:443"
hosts = ["shop.example.com"]
php_threads = 4
max_inflight = 128

[application]
root = "/srv/sites/shop"
public = "public"

[php]
ini = "/etc/tensekai/shop/php.ini"
entrypoints = ["/index.php"]
```

Marker contains site-v1.toml. Omit server.tls only for explicit initial_tls pending mode. After issuance reconcile publishes TLS fields and a new immutable revision. Manual TLS site: remove initial_tls and acme_email, add [server.tls] to worker, set transport="https" and optionally redirect_https=true on site. Keep challenge root only when ACME is actually required. To add managed standby failover for a manual primary, use the separate acme_fallback policy below. For an HTTP-only site under dual master use transport="http", worker listen matching port 80, no TLS/redirect/ACME.

## Legacy buffered edge TOML

Used by tensekai serve, not host. `listen` required loopback socket; `max_inflight` default 128, 1–4096; `max_buffered_mib` default 512, 24–4096; optional [tls] certificate/private_key; [[sites]] hosts array, upstream loopback socket. Max 256 sites. Example in deployment/tensekai-runtime-edge.toml. SIGHUP reloads host routes only. No WebSockets/SSE/CONNECT. 8 MiB request/16 MiB response budget; each request reserves 24 MiB. Separate from descriptor-handoff supervisor.

## Standalone ACME challenge responder

tensekai tls challenge-serve uses separate TOML: required listen socket, [hosts] hostname-to-protected-webroot map, optional public_http=false and redirect_https=false. Dedicated reserved HTTP-01 path only; prefer unified ingress for ordinary hosting. See [TLS reference](https://github.com/Tensekai/Tensekai/blob/v0.3.0-rc.1/docs/TLS-ROTATION.md).

Database environment settings are listed in [PHP and databases](php-databases.md); internal TENSEKAI_HANDOFF*, PUBLIC_*_HANDOFF, DUAL_* and other reserved startup flags are not operator parameters. Never set them to bypass security. The sections below list the implemented schema. Experimental or reserved values are not supported production controls.

### Renewal retry/status candidate

No new TOML keys in this checkpoint. Retry delays and expiry journal thresholds are fixed as described in [TLS](tls.md), subject to the effective automatic-renewal policy. Offline `--status` does not mutate config/state. Future alert delivery and configurable retry settings, if added, must be documented here with exact keys and defaults.

Issued-material recovery candidate adds no user-facing TOML keys; protected internal receipt state is managed by the ACME client. See [TLS guide](tls.md) for validation and recovery constraints.

Native CA Retry-After candidate adds no TOML keys; per-lineage production and staging CA-imposed deadlines are protected internal state, separate from the local retry interval and ARI polling. See [TLS](tls.md).

### Manual-primary and standby failover

Optional `[sites.acme_fallback]` table; absent means disabled. Requires isolated dual public TLS:443/HTTP:80 site with catalog and deploy marker, protected unique ACME webroot, DNS aliases, no `initial_tls` or ordinary `acme_email`. Place table after site-level keys and before/alongside `[sites.deploy]` and `[sites.limits]`. Current fields:

| Key | Type/default | Meaning |
|---|---|---|
| email | required string | ACME contact reserved for native standby issuance |
| primary_certificate | required absolute path | Immutable protected manual fullchain |
| primary_private_key | required absolute path | Root-private matching key |
| standby_certificate | optional absolute path | Administrator-provisioned standby PEM; optional pair |
| standby_private_key | optional absolute path | Required together with standby_certificate; separate private key |
| trust_ca | optional absolute path | Admin-approved trust bundle for both pre-provisioned pairs; default system CA bundle |
| prepare_days | integer 14 | 1–30 days before primary expires; preparation lead time |
| activation_margin_minutes | integer 75 | 5–1440, cannot exceed preparation lead time; advance switching window |
| auto_restore | bool true | Restore valid configured primary while standby is active; if standby unusable and primary valid, restore even if false |

All paths root-owned, canonical, non-symlink and protected; private keys root-only. Keep paths immutable, upload new cert/key under new names and change root config explicitly. See [TLS](tls.md) for selection and CLI.

Omit both standby paths for native standby management. Global/site acme_renewal.enabled vetoes native standby issuance, not local selection; strategy and percent apply to native standby lifetime. The separate local failover selector may use the example timer after explicit administrator setup. Default 75-minute margin and five-minute example cadence are best-effort, not a deadline.

Optional worker `[server.tls] reject_expired = true` (candidate) applies only to worker TLS, including direct and managed dual transport; default false preserves prior behavior. Boolean only; absent TLS table is still required for initial pending mode. Change via approved immutable worker revision/hot deploy or restart; certificate rotation preserves existing setting. Strict guard uses leaf interval and system clock at certificate resolution, disables TLS resumption and early data; no per-request check, no forced termination of established sessions. Does not configure legacy edge or replace chain/revocation policy. See TLS.

### TLS notifications (candidate)

Optional top-level `[tls_notifications]` table (absent disables). `directory` required absolute canonical path to dedicated pre-created root-owned 0700 directory with root-owned non-group/world-writable ancestors. `hook` optional absolute canonical root-owned executable, no setuid/setgid or group/world write; all ancestors protected. Use one dedicated directory per master. Omit hook to queue without delivery. Read by root administrative commands each invocation, no worker restart required, no tenant delegation. Queue errors logged without blocking certificate operations. See TLS and deployment README for limits and hook contract.

## Static HTTP options — verified

| Worker key | Type / default | Valid range and effect |
|---|---|---|
| static.cache_max_age | integer, 0 | 0–31536000 seconds; non-HTML approved assets, HTML always revalidates |
| static.max_file_mib | integer, 1024 | 1–16384 MiB; source and chosen sidecar cap |
| static.stream_timeout_seconds | integer, 900 | 30–3600 seconds; checked on stream demand and read |
| static.gzip | boolean, false | Enable gzip negotiation for eligible static files |
| static.brotli | boolean, false | Enable Brotli negotiation for eligible static files |
| static.precompressed | boolean, true | Prefer eligible fresh sibling .gz/.br for enabled encodings |
| static.index_files | string array, ["index.html"] | 0–16 unique safe HTML basenames (.html/.htm), ordered; empty disables static index |
| static.directory_redirect | boolean, false | GET/HEAD slash redirect for real directories, not rewritten requests |
| static.directory_listing_prefixes | string array, [] | Up to 32 unique canonical ASCII slash-terminated URL prefixes; SPA fallback also works outside mounted PHP applications when there is no root PHP front controller |
| static.spa_prefixes | string array, [] | Up to 32 unique canonical ASCII slash-terminated URL prefixes; PHP-free sites only |
| static.spa_index | string, "/index.html" | Canonical public HTML path |
| static.mime_types | table, {} | Up to 64 new extensions (lowercase alphanumeric, 1–24 characters), lowercase type/subtype <=127 characters; no parameters or built-in overrides |

See [Static HTTP](static-http.md) for exact precedence, examples, limitations, verification and rollback. Verified development candidate [72ac727](https://github.com/Tensekai/Tensekai/commit/72ac727f1009447b08ce58e02f03d8a21c56ffcd), [full CI and performance gate](https://github.com/Tensekai/Tensekai/actions/runs/48510100156), [public CLI](https://github.com/Tensekai/Tensekai/actions/runs/48510100197). All three static integration suites passed. [Raw benchmark data](https://github.com/Tensekai/Tensekai/actions/runs/48510100156/artifacts/16386062655). This verifies the automated macroarea, not production readiness or dedicated compression throughput.

## HTTP access, response and resource limits — verified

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

Verified at [1df1382](https://github.com/Tensekai/Tensekai/commit/1df1382d81e01fcbc0d1c850e55e2c8a7f137b56), [full regression and benchmark](https://github.com/Tensekai/Tensekai/actions/runs/48528011462), [public CLI](https://github.com/Tensekai/Tensekai/actions/runs/48528011437) and [raw performance artifact](https://github.com/Tensekai/Tensekai/actions/runs/48528011462/artifacts/16395604626). Automated feature gate passed; not a stable production release.

See [HTTP access guide](access.md) for exact behavior, precedence, supported headers, security, examples and rollback.


## Logging and metrics — verified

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

Verified source [b1bba37](https://github.com/Tensekai/Tensekai/commit/b1bba37d9350904089614b6f02e933f1285f6145), [regression + original baseline](https://github.com/Tensekai/Tensekai/actions/runs/48669949931), [CLI](https://github.com/Tensekai/Tensekai/actions/runs/48669949796), [artifact](https://github.com/Tensekai/Tensekai/actions/runs/48669949931/artifacts/16467910682).

See [logging manual](logging.md) for events, metrics names, examples, retention, privacy, failure handling and rollback.


## Reverse proxy — verified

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
| address | required | Literal IP:port; bracket IPv6; see endpoint restrictions |
| host | required | DNS/IPv4 name, <=253 bytes, each label <=63 bytes |
| tls | false | Verified upstream TLS when true |
| ca_file | absent | Required with TLS; protected PEM trust roots |
| forward_authorization | false | Also subject to PHP/Madosho.rules forwarding policy |
| stream_upload | false | Opt-in bounded streaming, otherwise buffered |
| sse_max_duration_ms | absent | 1000–3600000, opt-in extended SSE lifetime |
| sse_idle_timeout_ms | 15000 when enabled | 100–120000, <= SSE lifetime |
| websocket_max_duration_ms | absent | 1000–86400000, opt-in HTTP/1.1 upgrade |
| websocket_idle_timeout_ms | 30000 when enabled | 100–300000, <= WebSocket lifetime |
| websocket_origins | [] | Up to 32 unique exact HTTP(S) origins, <=512 bytes each |

Verified source [effdaf6](https://github.com/Tensekai/Tensekai/commit/effdaf6400a153ad8d131f9521265b0779a5b807), [full regression and paired benchmark](https://github.com/Tensekai/Tensekai/actions/runs/48729861944), [public CLI](https://github.com/Tensekai/Tensekai/actions/runs/48729861925), [raw results](https://github.com/Tensekai/Tensekai/actions/runs/48729861944/artifacts/16494790895).

See [reverse proxy manual](proxy.md) for endpoint constraints, TLS, precedence, authorization, upload/response limits, SSE, WebSocket, managed deployment, failures and rollback.

## Load balancing — verified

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

Verified source [f117c48](https://github.com/Tensekai/Tensekai/commit/f117c48246075a6c37b5cee7084a1a4bec4eee89), [full regression and paired benchmark](https://github.com/Tensekai/Tensekai/actions/runs/48733312500), [CLI](https://github.com/Tensekai/Tensekai/actions/runs/48733312535), [raw results](https://github.com/Tensekai/Tensekai/actions/runs/48733312500/artifacts/16495114513).

See [load balancing](load-balancing.md) for configuration compatibility, failure/recovery, resource bounds and rollback.


## Protected delivery — verified keys

See [protected delivery](private-delivery.md) for exact PHP signatures and examples. All worker keys are under top-level private_delivery: allow_php bool false, ghost_links bool false (requires allow_php), mappings required table of 1–16 disjoint private roots relative to app, max_file_mib integer 1–16384 default1024, stream_timeout_seconds integer 30–3600 default900, max_inflight integer 1–128 default16, dynamic_spool_mapping optional existing mapping name (requires ghost_links). Master [[sites]].shared_downloads bool false, requires isolate_users and cgroup_parent. Apply via restart/approved worker revision; shared registry setting requires master restart. No CLI additions. Historical candidate notes above superseded by verified manual.


## HTTP/3 configuration

See [HTTP/3 manual](http3.md). Optional master top-level `http3 = true` (default false) requires public_tls, tls, isolate_users, cgroup parent and concrete listen IP. Optional worker `[server.http3]` requires active TLS and explicit DNS hosts; standalone loopback or managed inherited relay. Keys max_connections 1–4096 default128, max_streams 1–128 default32, idle_seconds 5–120 default30, max_header_bytes 4096–65536 default32768. Worker table absent disables H3. Master restart for listener change; approved site revision for worker enable/disable. Same TCP/UDP port; no wildcard/migration/ECH/0-RTT in managed profile. Earlier candidate notes superseded by verified manual.


## Native database multi-pool

Per-process opt-in indexed profiles under root-private master [sites.env]: TENSEKAI_DB_POOL_MAX_TOTAL (1–256), TENSEKAI_MYSQL_POOL_COUNT / TENSEKAI_PG_POOL_COUNT (0–16 each). Contiguous 1-based profile keys: NAME unique across engines, MAX (MySQL 1–64 / PG 1–256), optional IDLE_SECONDS 1–3600 default60; KEEPALIVE_SECONDS 0–3600 default30, KEEPALIVE_WARM 0..MAX default1 when enabled/0 when disabled, KEEPALIVE_TIMEOUT_MS 10–10000 default2000 and <= enabled interval in ms. Profile NAME 1–48 ASCII alphanumeric/underscore/hyphen. MySQL UPSTREAM numeric loopback, USER, DB, PASSWORD, optional RSA_PUBLIC_KEY PEM for caching_sha2_password cold auth. PG DSN exact supported libpq fields (explicit loopback, port, dbname, user, password, sslmode=disable, connect_timeout 2–10). Sum of all MAX values must fit aggregate budget; slots include leased, idle and reset/connection creation. New mode lazy; legacy single-profile env still accepted separately, never mixed. Exact matching picks native pool; nonmatching profile uses stock driver; no silent fallback on matching auth/acquisition failures. No DB SQL grants/provisioning in server. Aggregate bound is per generation, not a master-wide shared quota: overlapping old/new generations may temporarily use both budgets; reserve database capacity accordingly. Root-private site.env changes require master restart. DB role grants remain the real authorization boundary. Separate tenants should use separate Sekai. Both engines retain original loopback/protocol restrictions; remote TLS, arbitrary DSN options, persistent PDO handles, cross-host pooling remain outside scope.

Historical standalone macroarea gate used real MySQL 8.4 and PostgreSQL 17 disposable service tests, legacy MySQL and PG fixtures, multi-pool fixture through isolated master with cold RSA authentication (no priming), simultaneous profiles, direct unmatched profile, wrong password, actual DB grants, per-profile saturation/reset/idle reaping, deployment and shutdown, plus original full regression and fixed PHP benchmark. Functional regression and unchanged paired benchmark retry passed; benchmark remains direct uncached PHP regression, enabled-pool throughput measurement still separate. Kantei database provisioning and quotas remain future work.

See the [indexed configuration example and PDO contract](php-databases.md#indexed-profiles-configuration-example) for exact keys, trusted RSA PEM, migration and limits.

## Optional native Process Manager (verified)

Master top-level process_state_dir: absent disables; absolute canonical root-owned 0700 existing directory, isolated root master and dedicated cgroup v2 parent required. runtimes.ID.cli: optional table, binary and sha256 required, checksum-pinned protected native CLI companion. sites.processes: array of tables, default empty; command and limits required; auto_start defaults false. See [Process Manager](process-manager.md) for complete declarative TOML, health/log/restart policy ranges and defaults, CLI and limitations.

### Mixed frontend and independent PHP mounts

```toml
[application]
root = "/srv/site"
public = "public"
[php]
entrypoints = ["/api/index.php", "/api2/index.php", "/api/admin/index.php"]
application_roots = { "/api" = "apps/api", "/api2" = "apps/api2", "/api/admin" = "apps/admin" }
[static]
spa_prefixes = ["/"]
```

The longest approved mount prefix at a segment boundary handles non-file dynamic URLs. Real public static assets and explicit routing rules retain precedence; unapproved PHP filenames are never executed. The original URI, query, SCRIPT_NAME and PHP_SELF remain available to the selected app. With a private root mapping, the native Classic SAPI supplies `TENSEKAI_APPLICATION_ROOT` as trusted CGI metadata (not an HTTP header). Madosho lives at that private root; otherwise a nested mount uses its own public controller directory's Madosho. Missing or false mode does not inherit the parent's opt-in. Each scope has its own background declaration publication and generation. The observer and administrator-pinned preparation are not proof of ISEKAI readiness; actual native worker qualification and live selection remain separate. Applications in the same Sekai share its trust boundary, not OS-level tenant isolation.

## Madosho application declaration

See [Madosho](madosho.md) for the complete admitted application key set, nested ownership, explicit stream routes, Kage and observer extra files. It is separate from this worker/supervisor TOML and the routing DSL.
