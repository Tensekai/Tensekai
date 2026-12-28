# PHP runtime, INI, extensions and native database pools

[Manual index](README.md) · [Madosho](madosho.md) · [Configuration](configuration.md) · [Tuning](tuning.md)

## Classic and Isekai

Classic is the default: embedded Zend ZTS runs the ordinary PHP request lifecycle, with OPcache as configured. No PHP-FPM is required. Native physical SQL connection pooling is independent of whether PHP application contexts persist.

Isekai uses the same runtime and an eligible official Maseki, with a registered neutral bootstrap and per-request handler. Place Madosho in the private application root and enable isekai; the real guarded Composer entrypoint is required. Tensei restores mutable per-request state before reuse; SQL scheduling can suspend a Fiber only for eligible waits. User requests are never replayed in Classic after dispatch. Explicit dynamic streaming routes, sessions and uploaded files are qualified within the tested release scope.

Laravel and Symfony packages live independently, not in the core repository. The framework-free PHP Maseki is also a separate public v0.3.0 Composer package. PHP 8.5.14 is the default stable runtime; exact tested PHP and framework combinations are listed in the respective qualification records. Other framework/extension combinations require their own tests. Use Classic where an application is not eligible.

The stable runtime uses TENSEKAI_ database environment settings. The immutable first checkpoint has its own matching historical documentation; the new namespace is not an alias. The tables below describe the qualified stable configuration; consult the exact release limits. Do not enable legacy experimental callback flags or set internal startup flags just to enter Isekai. Do not claim future names are accepted before that release.

## INI and modules

Each site chooses its INI outside app root; startup does not automatically discover arbitrary PHP_INI_SCAN_DIR files. Store explicit user overrides separately from effective generated INI. Capture differences against exact old defaults, migrate supported directives against target runtime inventory and locked admin policy, stage and approve immutable revision. Removed or unsupported keys reported/blocked rather than silently treated as safe. Required module and selected catalog extension gates verify startup; no arbitrary native module executes as root. Built-in extensions cannot be unloaded by a checkbox; ordinary approved shared modules supported, Zend-extension gate and full common-module packaging remain future. See [configuration](configuration.md), [CLI](cli.md), [PHP config migration](https://github.com/Tensekai/Tensekai/blob/v0.3.0-rc.1/docs/PHP-CONFIG-MIGRATION.md), [extension reference](https://github.com/Tensekai/Tensekai/blob/v0.3.0-rc.1/docs/EXTENSIONS.md). Avoid treating narrow INI readback as proof of every directive's semantic behavior.

## MySQL experimental native pool

Stock PDO/MySQLi remain available. The legacy native mysqlnd interception uses one exact configured loopback endpoint/account/schema per process; indexed mode supports multiple profiles (see below), physical lease/reset/discard; no application SQL replay. The default native physical path requires direct handshake, legacy actor alternative is explicit. No remote/TLS/native persistent PDO claim. Other profiles use stock mysqlnd; matching unsupported options or acquisition failure fail closed. See [MYSQL-PROTOCOL.md](https://github.com/Tensekai/Tensekai/blob/v0.3.0-rc.1/docs/MYSQL-PROTOCOL.md) for limitations.

Example environment (place secrets through administrator-protected configuration, never commit them):

```sh
export TENSEKAI_NATIVE_MYSQL=1
export TENSEKAI_PROXY_UPSTREAM=127.0.0.1:3306
export TENSEKAI_PROXY_USER=shop
export TENSEKAI_PROXY_DB=shop
export TENSEKAI_PROXY_PASSWORD='<secret>'
export TENSEKAI_PROXY_UPSTREAM_PASSWORD='<secret>'
export TENSEKAI_PROXY_MAX=16
tensekai run --config /etc/tensekai/shop.toml
```

Use same ordinary PDO DSN and credentials as configured. Native pool max 1–64, username/database 1–64 bytes, nonempty passwords <=1024 bytes, numeric loopback socket nonzero. No secret logging. Master [sites.env] can carry the exact TENSEKAI_ string values in root-private master config. Documented native options:

| Variable | Behavior |
|---|---|
| TENSEKAI_NATIVE_MYSQL=1 | Explicit opt-in |
| TENSEKAI_NATIVE_LEGACY_HANDSHAKE=1 | Legacy synthetic handshake/actor |
| TENSEKAI_NATIVE_PHYSICAL=0/1 | Explicit actor/physical override; defaults to physical with direct handshake |
| TENSEKAI_NATIVE_BATCH_RESET=1 | Experimental MySQL 8.4 batch restoration; mandatory reset still required |
| TENSEKAI_PROXY_PROFILE=1 | Sampled aggregate diagnostics |
| TENSEKAI_EXPERIMENTAL_MYSQL_PROXY=1 | Separate older TCP proxy opt-in |
| TENSEKAI_PROXY_LISTEN | Required only for older TCP proxy, distinct loopback socket |

For separate TCP proxy use internal tensekai-runtime mysql-proxy and documented proxy settings; not the standard direct native deployment. No silent retry of writes, session reset required, discard uncertain connections. Pool size is per process, not global tenant/database cap.

## PostgreSQL

Ordinary PDO_PGSQL/pgsql uses libpq, direct connection by default. Optional legacy native Rust-owned libpq session pool for one exact loopback connection profile (indexed mode below supports multiple):

```sh
export TENSEKAI_PG_POOL_DSN='host=127.0.0.1 port=5432 dbname=shop user=shop password=<secret> sslmode=disable connect_timeout=5'
export TENSEKAI_PG_POOL_SIZE=16
tensekai run --config /etc/tensekai/shop.toml
```

Application uses matching standard PDO DSN with sslmode=disable, timeout 5 and same credentials. Require explicit trusted local plaintext profile and password authentication; unrelated profiles remain direct, matching failures do not silently bypass. Do not use persistent PDO or pg_pconnect. Reset/discard on uncertainty; no SQL replay. For remote direct libpq use verified TLS and appropriate trusted CA; native loopback pool is not remote TLS pooling. Separate internal tokio-postgres service is not wired to PDO. External PgBouncer is optional, see [POSTGRESQL.md](https://github.com/Tensekai/Tensekai/blob/v0.3.0-rc.1/docs/POSTGRESQL.md) for exact behavior, configuration and verified checkpoint; example in deployment/pgbouncer.ini.example. Other database engines not covered.

Performance profiling TENSEKAI_SAPI_PROFILE=1 is opt-in diagnostics only; benchmark without profiler and without response cache for comparative baseline. See [release benchmarks](https://github.com/Tensekai/Tensekai/blob/v0.3.0-rc.1/docs/RELEASE-BENCHMARKS.md).


## Per-satellite database pool ownership (current implementation)

The managed master launches each satellite with `env_clear().envs(&site.env)`; each site has its own process and native pools. Configure separate settings in the root-private master TOML under the existing site's `[sites.env]` table (not in global environment or public application files). All values are strings. Example fragment for one existing site, replace secret placeholders with separately provisioned credentials:

```toml
[sites.env]
TENSEKAI_NATIVE_MYSQL = "1"
TENSEKAI_PROXY_UPSTREAM = "127.0.0.1:3306"
TENSEKAI_PROXY_USER = "tenant_a"
TENSEKAI_PROXY_DB = "tenant_a"
TENSEKAI_PROXY_PASSWORD = "<secret>"
TENSEKAI_PROXY_UPSTREAM_PASSWORD = "<secret>"
TENSEKAI_PROXY_MAX = "16"
TENSEKAI_PG_POOL_DSN = "host=127.0.0.1 port=5432 dbname=tenant_a user=tenant_a password=<secret> sslmode=disable connect_timeout=5"
TENSEKAI_PG_POOL_SIZE = "8"
```

Each site's configuration can enable either, both or neither pool. Credentials and physical sessions are not shared across sites. A replacement generation starts its own pools; overlapping generations can temporarily consume the sum of their connection limits. Legacy mode has one native profile per engine per process; indexed mode supports multiple profiles per engine. Nonmatching DSNs remain direct driver connections; native remote TLS pooling is not supported. Database users/roles and grants must enforce access to only the authorized databases; pooling is not an outbound-connection ACL and cannot prevent an application from using additional valid credentials. Keep the master config private; do not delegate root-managed credentials or unrestricted configuration edits to tenants. Per-site network isolation and aggregate connection quotas are distinct hosting controls. Changes to site.env require master configuration restart. Source-reviewed configuration example, not a new integration test or production certification.



## Native Database Multi-Pool — automated verification complete

Per-process opt-in indexed profiles under root-private master [sites.env]: TENSEKAI_DB_POOL_MAX_TOTAL (1–256), TENSEKAI_MYSQL_POOL_COUNT / TENSEKAI_PG_POOL_COUNT (0–16 each). Contiguous 1-based profile keys: NAME unique across engines, MAX (MySQL 1–64 / PG 1–256), optional IDLE_SECONDS 1–3600 default60. MySQL UPSTREAM numeric loopback, USER, DB, PASSWORD, optional RSA_PUBLIC_KEY PEM for caching_sha2_password cold auth. PG DSN exact supported libpq fields (explicit loopback, port, dbname, user, password, sslmode=disable, connect_timeout 2–10). Sum of all MAX values must fit aggregate budget; slots include leased, idle and reset/connection creation. New mode lazy; legacy single-profile env still accepted separately, never mixed. Exact matching picks native pool; nonmatching profile uses stock driver; no silent fallback on matching auth/acquisition failures. No DB SQL grants/provisioning in server. Aggregate bound is per generation, not a master-wide shared quota: overlapping old/new generations may temporarily use both budgets; reserve database capacity accordingly. Root-private site.env changes require master restart. DB role grants remain the real authorization boundary. Separate tenants should use separate satellites. Both engines retain original loopback/protocol restrictions; remote TLS, arbitrary DSN options, persistent PDO handles, cross-host pooling remain outside scope.

Final gate adds real MySQL 8.4 and PostgreSQL 17 disposable service tests, legacy MySQL and PG fixtures, multi-pool fixture through isolated master with cold RSA authentication (no priming), simultaneous profiles, direct unmatched profile, wrong password, actual DB grants, per-profile saturation/reset/idle reaping, deployment and shutdown, plus original full regression and fixed PHP benchmark. Functional regression and unchanged paired benchmark retry passed; benchmark remains direct uncached PHP regression, enabled-pool throughput measurement still separate. Kantei database provisioning and quotas remain future work.

### Indexed profiles: configuration example

Use the existing site's root-private `[sites.env]` table. Do not combine these keys with legacy singleton pool settings. Example with two MySQL profiles and one PostgreSQL profile, for pre-provisioned local accounts:

```toml
[sites.env]
TENSEKAI_DB_POOL_MAX_TOTAL = "20"
TENSEKAI_MYSQL_POOL_COUNT = "2"
TENSEKAI_PG_POOL_COUNT = "1"

TENSEKAI_MYSQL_POOL_1_NAME = "orders"
TENSEKAI_MYSQL_POOL_1_UPSTREAM = "127.0.0.1:3306"
TENSEKAI_MYSQL_POOL_1_USER = "orders"
TENSEKAI_MYSQL_POOL_1_DB = "orders"
TENSEKAI_MYSQL_POOL_1_PASSWORD = "<secret>"
TENSEKAI_MYSQL_POOL_1_MAX = "8"
TENSEKAI_MYSQL_POOL_1_IDLE_SECONDS = "60"

TENSEKAI_MYSQL_POOL_2_NAME = "reporting"
TENSEKAI_MYSQL_POOL_2_UPSTREAM = "127.0.0.1:3306"
TENSEKAI_MYSQL_POOL_2_USER = "reporting"
TENSEKAI_MYSQL_POOL_2_DB = "reporting"
TENSEKAI_MYSQL_POOL_2_PASSWORD = "<secret>"
TENSEKAI_MYSQL_POOL_2_MAX = "4"

TENSEKAI_PG_POOL_1_NAME = "analytics"
TENSEKAI_PG_POOL_1_DSN = "host=127.0.0.1 port=5432 dbname=analytics user=analytics password=<secret> sslmode=disable connect_timeout=5"
TENSEKAI_PG_POOL_1_MAX = "8"
```

For MySQL cold caching_sha2_password authentication, add the corresponding `TENSEKAI_MYSQL_POOL_N_RSA_PUBLIC_KEY` as the trusted server's actual PEM public key, represented as a TOML multiline string. Without it, cold full authentication is not guaranteed (fast authentication only). Never obtain the trusted key from an unverified network peer. Use ordinary matching PDO DSNs, e.g. `mysql:host=127.0.0.1;port=3306;dbname=orders;charset=utf8mb4` with the orders credentials. For PostgreSQL use matching host, port, database, credentials and sslmode=disable. No PHP API changes or profile-name DSN syntax. Do not use persistent PDO handles. Unknown/mismatched profiles go direct only when the identity does not match a configured pool; matching authentication or acquisition failures do not bypass the pool. Each profile creates physical connections lazily. The configured maximum includes idle and leased slots; a reload can temporarily double a site's generation budget. Keep actual credentials private, provision engine grants separately, restart the master to apply site.env changes, and reserve database capacity for overlapping generations.

Verified with [real DB acceptance](https://github.com/Tensekai/Tensekai/actions/runs/48807389624) and [fixed baseline retry](https://github.com/Tensekai/Tensekai/actions/runs/48816590225); production acceptance remains separate. The example is illustrative, not a separately executed fixture.

### Connection keep-alive, idle eviction and warm capacity

Source: src/db_profiles.rs, native MySQL and libpq pool implementations. These are **per physical connection profile** and are independent of the PHP world count. Use the exact current checkpoint prefix `TENSEKAI_MYSQL_POOL_N_` or `TENSEKAI_PG_POOL_N_` for indexed profiles; legacy single-profile keys use `TENSEKAI_NATIVE_MYSQL_` or `TENSEKAI_NATIVE_PG_`.

| Suffix | Default | Range and effect |
|---|---|---|
| IDLE_SECONDS | 60 (indexed) | 1–3600; idle physical eviction threshold |
| KEEPALIVE_SECONDS | 30 | 0–3600; 0 disables background keep-alive and requires WARM=0 |
| KEEPALIVE_WARM | 1 if enabled, otherwise 0 | 0..MAX, bounded minimum warm capacity; does not expand MAX |
| KEEPALIVE_TIMEOUT_MS | 2000 | 10–10000, <= interval in milliseconds when enabled |

Profile NAME is unique across engines, 1–48 ASCII alphanumeric/underscore/hyphen. Indexed profile keys must be contiguous and recognized; MAX values sum to <= aggregate budget. Unknown indexed fields or mixing legacy and indexed config fails startup. The idle checkout guard discards an uncertain/closed physical connection rather than handing it to a user. Keep-alive may reduce cold connection latency but creates background network/database work and can hold warm memory; it does not prove a connection will remain healthy. Always reset leases, never retry writes automatically, preserve DB grants. Tune against actual traffic, connection cap and deployment overlap.

The same owner can use both MySQL and PostgreSQL: [dual pool checkpoint evidence](https://github.com/Tensekai/Tensekai/actions/runs/51958598026). See [tuning](tuning.md) for the CPU/memory/latency trade-offs.
