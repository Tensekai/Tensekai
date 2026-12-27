# Madosho — application configuration

Reference for the qualified unified runtime. Source of truth: src/observer_scope.rs, src/admission_watch.rs, src/config.rs, src/main.rs and src/app_fleet.rs.

Place the exact file named Madosho (uppercase M, no extension) in the private application root, not under the public document root. Admission resolves the approved PHP entrypoint and its application ownership boundary; nested applications can have a separate Madosho. Never derive application configuration from a request header.

## Complete current application key set

| Key | Type / default | Meaning and restrictions |
|---|---|---|
| isekai | optional boolean, omitted means no explicit opt-in | true requests Isekai; false requests Classic. An installed eligible Maseki and valid guarded entrypoint are still required; application code is never replayed if it already executed. |
| kage | optional boolean, defaults true when admitted | Enable Kage's shared read-only restoration source. Only allowed with explicit isekai=true. Proven identical read-only baseline pages are shared; private writable memory is not shared. Writable world state stays private. |
| kage_plus | optional boolean, defaults true when Kage is enabled | Kage+ additionally uses one sealed zero backing object for full verified-zero source runs and reclaims verified-zero live pages before arming tracking. Set kage_plus=false for legacy Kage without disabling shared baseline pages. Requires isekai=true; kage=false disables both. No per-request reclamation. |
| streaming_routes | string array, default [] | Up to 64 distinct exact absolute URI paths, only with isekai=true when nonempty. No query, wildcard, encoded alias, double slash, dot traversal or trailing slash (except /). Max 1024 ASCII characters per path; letters/digits and / _ - . ~. |
| observer.extra_files | string array, default [] | Up to 64 distinct approved relative file paths in the authorized observer scope, only with isekai=true when nonempty. Extra source files watched for generation refresh; not HTTP endpoints. Paths max 1024 characters, max 32 components, no empty/./../Madosho/generation-marker components, backslashes or control characters; must be regular owned files within allowed observer scope, not symlinks/hardlinks. |

The observer table rejects unknown keys; application admission recognizes the explicit allowed Madosho key set. Invalid/ambiguous declarations must never silently authorize a snapshot. Old historical mode syntax is not the recommended public API and will be removed during nomenclature cleanup.

## Minimal examples

Classic:
```toml
isekai = false
```

Isekai:
```toml
isekai = true
```

Isekai with explicit streaming and observer paths:
```toml
isekai = true
kage = true
streaming_routes = ["/events", "/reports/download"]

[observer]
extra_files = ["config/shared.php", "routes/api.php"]
```

Only named Isekai routes may commit dynamic PHP streaming. An undeclared streaming response is rejected before its streaming callback runs, not replayed. Classic SSE and dynamic streaming require no declaration. Static files, including byte-range download requests, are served by Rust and do not invoke the PHP adapter.

## Worker settings that interact with Madosho

Configure the server in its separate TOML file: application.root/public, server.php_threads, server.max_inflight, php.ini and restore verification. Typical Isekai application:
```toml
[server]
php_threads = 4
max_inflight = 128

[application]
root = "/srv/site"
public = "public"

[php]
ini = "/etc/tensekai/php.ini"
restore_verify_interval = 1024
restore_verify_step = 1
```

The actual production registered path accepts 1–4 owner threads and 2–32 prewarmed worlds per owner; default width 32, and admission must cover owner count × world count. Set threads explicitly on machines with more than four available CPUs. To explicitly select a topology, current parser requires php.persistent=true with [php.isekai], count 2–32, prewarm equal to count, max_inflight exactly threads × count; use Madosho for actual admission. Adaptive legacy flags do not imply dynamic production pool resizing. The supplementary complete-byte verification defaults to interval 1024 and step 1; interval >0, step 0..interval. Setting step=0 disables the additional samples, not mandatory restoration.

Never infer isolation mode from a raw URL or a request header. Apache-style routing directives are a separate configuration grammar, not keys to place in this TOML file. See [TOML configuration](configuration.md), [runtime glossary](runtime-glossary.md), and [PHP/database reference](php-databases.md).
