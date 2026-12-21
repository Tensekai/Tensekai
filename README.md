<div align="center">
  <h1><img src="branding/tensekai-mark.png" width="176" height="176" alt="Tensekai — three isolated execution layers, orbital streams and segmented targeting ring"><br>TENSEKAI</h1>
  <p><strong>転世界</strong></p>
  <p><strong>Another World. Another Level of Performance.</strong></p>
  <p>Reincarnate · Isolate · Execute</p>

  [![License: MIT](https://img.shields.io/badge/License-MIT-D4A017?style=flat-square)](LICENSE)
  [![Rust](https://img.shields.io/badge/Server-Rust-0F1113?style=flat-square)](https://www.rust-lang.org/)
  [![PHP](https://img.shields.io/badge/Runtime-PHP%20%2F%20Zend-2FB7A7?style=flat-square)](https://www.php.net/)
  [![Status](https://img.shields.io/badge/Status-Pre--release-D4A017?style=flat-square)](docs/STATUS.md)

  [Preview builds](https://github.com/Tensekai/Tensekai/releases) · [Builds and tests](https://github.com/Tensekai/Tensekai/actions) · [Roadmap](ROADMAP.md) · [Brand assets](branding/TENSEKAI.md)
</div>

> **Status: active development / pre-release.** Tensekai is the project’s new public identity. Historical artifacts, executable names and configuration identifiers remain transitional during the migration. No stable production release has been published. Earlier development snapshots, internal identifiers and benchmark artifacts belong to this same project, not to a predecessor product. Packaging and command names are transitional; examples retain actual executable, API and configuration identifiers until the release migration. Independent security review and production acceptance remain outstanding.

## About Tensekai

Tensekai is a general-purpose web server and reverse proxy written in Rust, designed for applications of any technology stack, with optional native PHP execution through the embedded Zend Engine. PHP runs in Zend, not as translated Rust code. Classic request mode preserves the PHP request lifecycle without PHP-FPM; an explicit persistent application adapter is experimental.

This active development branch includes automated-verified isolated master/satellite hosting, HTTP/1.1 and HTTP/2, native TLS/ACME, static HTTP, access policies, logging, reverse proxy, load balancing and protected delivery. HTTP/3/QUIC is under development. No stable or production-ready release claim. See the manual and linked CI for exact verification scope.

Development is AI-assisted under project-owner supervision. Published test and benchmark results are tied to the exact measured source revision; they do not establish production readiness or universal performance superiority.

## The Tensekai concept

**Tensekai (転世界)** is a coined Japanese-inspired name combining the idea of transition (転) with world (世界). The project's developing runtime architecture uses a vocabulary inspired by parallel worlds:

| Concept | Role in the architecture |
|---|---|
| **Tensei** (転生) | Reincarnation and renewal of execution state. |
| **Sekai** (世界) | A PHP fiber together with its execution context. |
| **Isekai** (異世界) | A runtime unit grouping execution worlds. |
| **Kami** (神) | The supervisor that orchestrates runtime units. |
| **Madosho** (魔導書) | The configuration concept, named after a grimoire. |

These names describe the evolving architecture, not a promise that every component is available in the default-branch preview. The classic PHP lifecycle and the experimental persistent runtime remain distinct. Consult the documentation and revision-specific tests before deploying.

## Isekai, explained

These animations illustrate Tensekai’s runtime design. Feature availability depends on the build, adapter and database path; the diagrams are not performance or production-readiness claims.

### 1. Isekai and Tensei: warm bootstrap, isolated requests

<img src="docs/diagrams/isekai-tensei.gif" width="600" alt="An application bootstraps once. Request A runs in a Sekai, Tensei restores the baseline, and Request B starts in the clean context.">

[View the complete storyboard as a still image](docs/diagrams/isekai-tensei.png).

An **Isekai** groups execution worlds. Each **Sekai** is a PHP Fiber plus its execution context. The application bootstrap stays warm; the request runs with its own state. **Tensei** is the renewal step: it restores the clean baseline before a world is reused. Reusing the bootstrap is not the same as reusing the previous request’s state.

### 2. Tokidome: cooperative Fiber scheduling

<img src="docs/diagrams/fiber-scheduler.gif" width="600" alt="Fiber A parks while waiting for database I/O. Fiber B runs on the same worker, then Fiber A resumes when its I/O is ready.">

[View the complete storyboard as a still image](docs/diagrams/fiber-scheduler.png).

When a supported database operation has to wait, the scheduler suspends its Fiber so another ready Fiber can run on the same worker. It resumes the original Fiber when its I/O is ready. This overlaps waiting with useful work; it does not make the query itself cheaper or preempt CPU-bound PHP. The probe-derived candidate has a PostgreSQL suspension and cancellation test; native MySQL pooling is tested separately and does not by itself demonstrate cooperative suspension.

**Naming proposal: Tokidome (時止め)**, literally *stopping time*. Here only the waiting Fiber pauses, not the worker or the whole server. **Tensei** restores a world between requests; **Tokidome** suspends and resumes the same request.

### 3. Native database pool: reuse the connection, reset the session

<img src="docs/diagrams/rust-database-pool.gif" width="600" alt="PHP acquires a ready connection from the Rust pool, runs SQL, then returns the connection after session cleanup for the next request.">

[View the complete storyboard as a still image](docs/diagrams/rust-database-pool.png).

With a supported pool profile, PHP requests a connection through Tensekai’s native bridge. Rust owns and lends the physical MySQL or PostgreSQL connection. When an idle connection is available, the request avoids opening a fresh one. On release, the pool applies the driver’s cleanup policy, including rollback of unfinished transactions where needed, and returns only a clean connection for reuse. A connection that cannot be safely cleaned is discarded. The pool reuses connections, not query results or another request’s database session state.

## Core consolidation

The [canonical core qualification policy](docs/CORE-CONSOLIDATION.md) tracks the transition to a single default branch and artifact. Candidate features are not production defaults until the combined lifecycle and isolation gates pass.

## Current implementation manual

Start with the [current implementation manual](docs/manual/README.md): [SakerFile syntax](docs/manual/sakerfile.md), [TOML configuration](docs/manual/configuration.md), [CLI](docs/manual/cli.md), [PHP and databases](docs/manual/php-databases.md), and [TLS/ACME](docs/manual/tls.md). The manual describes the current candidate; older design notes below retain historical context. See its status labels before deploying.

## Quick start

Linux x86_64, Ubuntu 24.04 or compatible. Download the tarball and checksum from [Releases](https://github.com/StefanoV1989/Phrunner/releases), or unzip the `phrunner-linux-x86_64` artifact from a fully successful [build](https://github.com/StefanoV1989/Phrunner/actions). Verify the tarball checksum and extract.

```sh
sha256sum -c phrunner-linux-x86_64.tar.gz.sha256
tar -xzf phrunner-linux-x86_64.tar.gz
cd phrunner-linux-x86_64
./sakerserver run --config phrunner.toml
```

Visit http://127.0.0.1:8080/ping. The demo is included. Run Composer installation separately for your own application. For dynamic library dependencies see `system-libraries.txt` and run `ldd ./phrunner`. Build from source: see [deployment](docs/DEPLOYMENT.md) and `scripts/build.sh`.

## Configure your application

```toml
[server]
listen = "127.0.0.1:8080"
php_threads = 4
max_inflight = 128
[application]
root = "/srv/sites/myapp"
public = "public"
[php]
ini = "/opt/phrunner/php.ini"
entrypoints = ["/index.php"]
```

`./sakerserver run --config /etc/phrunner/myapp.toml`. Only explicitly approved PHP entrypoints execute; other PHP files are not static assets. Public must be a strict subdirectory of the app root. One application per process. For separate sites use separate loopback ports and service instances. See [service installation example](deployment/README.md). Classic mode remains the default and normal index.php is unchanged.

## Isolated site instances

The v0.3 candidate adds `server.hosts = ["example.com"]` (in the `[server]` table) to reject requests for unknown hosts before PHP/static dispatch, and `phrunner --check-config /etc/phrunner/site.toml` for schema/path validation. This is not a full runtime or certificate check. Use one non-root service per site with a separate loopback port, PHP ini and credentials. See [deployment](deployment/README.md) for an example edge with multiple domains. The host check and extended lifecycle tests passed in CI 47487105802.

## Native virtual host edge (v0.4 candidate)

`phrunner serve --config /etc/phrunner/phrunner.toml` starts the Rust host router without loading Zend. Use [example global configuration](deployment/phrunner-edge.toml) and [systemd unit](deployment/phrunner-edge.service); each backend remains a separate Tensekai service, preferably a separate Unix account. `phrunner check-sites --config PATH` validates routing config; SIGHUP replaces only the host map atomically and retains last-good routes on invalid input. Listener/TLS/limit changes require restart. The edge implements `max_buffered_mib` (default 512, range 24–4096): each admitted request reserves 24 MiB (8 MiB request + 16 MiB response maxima) and retains its reservation while the owned request/response payload remains referenced. Effective admitted concurrency is at most min(max_inflight, floor(max_buffered_mib/24)); excess work receives 503. This is a conservative payload budget, not a bound on total process RSS or HTTP/TLS/kernel buffers. Slow-client admission, disconnect recovery, full response and aggregate budget passed in [CI #47](https://github.com/StefanoV1989/Phrunner/actions/runs/47547083774). Unknown hosts are rejected. Both upstream and listener are loopback-only. The current edge buffers request/response, does not support WebSocket upgrades, CONNECT or SSE, and is not a public production gateway. [v0.4 CI 47543018616](https://github.com/StefanoV1989/Phrunner/actions/runs/47543018616) passed routing, isolated backend processes, forwarding, unknown host rejection, invalid/valid route reload and upstream failure checks. Backend service lifecycle is administered by systemd, not automatically spawned by the edge.

## Development workflow and hot deployment

**Deploy PHP application code, not a newly compiled server.** Classic mode supports atomic source updates with timestamp revalidation; persistent mode supports worker generation recycling and can use externally orchestrated rolling deployment without recompiling Tensekai. Managed generation replacement and rollback have automated coverage; application-specific persistent-state safety and production deployment acceptance remain separate. See [hot deployment contract and CI/CD guidance](docs/HOT-DEPLOY.md).

Tensekai is not PHP-FPM internally: it embeds the PHP/Zend runtime in Rust instead of forwarding FastCGI requests. Classic mode deliberately preserves the familiar full-request PHP lifecycle. Each PHP request starts and shuts down independently; the next request sees newly deployed PHP source when OPcache timestamp revalidation is enabled (the supplied php.ini uses `opcache.validate_timestamps=1` and `opcache.revalidate_freq=0`). Use atomic file replacement or an atomic deployment procedure. Immutable OPcache settings require a restart/cache invalidation. Native resources, extensions and process-wide state still require normal operational monitoring.

Persistent mode is explicitly different. Put only stable worker initialization (Composer autoload, framework boot and immutable configuration) in `phrunner_run_once`. Put request construction, authentication, middleware, routing, controllers, models, response generation **and the necessary per-request cleanup** inside `phrunner_on_request`. Framework-specific cleanup belongs in a `finally` block after dispatch, including rollback/disconnection of outstanding database leases and clearing mutable request-scoped state. Returning a response does not automatically reset arbitrary application globals, singletons or static properties. No second entrypoint or changes to framework vendor code are required for the documented synthetic Laravel example. The compatibility helper runs the same callbacks once per request on ordinary PHP/FPM.

Adding the optional callback adapter to an application is not sufficient to activate persistent mode: set `php.persistent = true`, create the private generation marker and restart/replace the instance. The portable helper keeps the same entrypoint compatible with classic PHP. A live worker cannot safely replace already loaded PHP classes/functions or its bootstrapped objects merely because a file changed on disk. Restart the instance after persistent-mode source/vendor/config deployment. The generation marker recycles worker state, not necessarily the process-wide OPcache. Normal file-based hot deployment applies to classic mode, not arbitrary persistent application changes. Never assume persistent mode has FPM's isolation or leak characteristics. Use classic mode when the application cannot implement and validate request cleanup.

## Optional callback API — PHP without a framework

Enable explicitly with [php] persistent = true and entrypoints = ["/index.php"] in Tensekai's TOML configuration. Create the private .phrunner-generation marker in the application root. Copy [the portable helper](compat/phrunner.php) outside the public directory.

~~~php
<?php
require_once __DIR__.'/../phrunner.php';

// Once per worker in persistent callback mode; once per request on ordinary PHP.
$routes = phrunner_run_once(fn() => ['/' => 'Hello from PHP!']);

phrunner_on_request(static function (array $request) use ($routes): array {
    $path = parse_url($request['uri'], PHP_URL_PATH);
    return [
        'status' => isset($routes[$path]) ? 200 : 404,
        'headers' => ['Content-Type: text/plain; charset=utf-8'],
        'body' => $routes[$path] ?? 'Not found',
    ];
});
~~~

Same index under PHP-FPM or Apache. Only immutable state belongs in the once callback. The request callback must clean up mutable application state; no arbitrary SAPI output, native sessions, multipart uploads or streaming. Planned rotation every 10,000 callbacks; invalid result recycles. Restart after deployment. [Contract](docs/PERSISTENT-CALLBACK-EXPERIMENT.md).

### Framework adapters

Experimental opt-in [Laravel and Symfony adapters](adapters/php/README.md) keep normal framework entrypoints on other servers. For example, after Composer autoload:

~~~php
if (\Saker\Callback\Laravel::serve(
    fn() => require __DIR__.'/../bootstrap/app.php', warm: true
)) return;
// Original Laravel entrypoint.
~~~

Symfony has the corresponding Symfony::serve factory. Ariel integration is developed privately, not on its main branch. Warm mode needs audited application cleanup. The current adapter candidates are not production certified; benchmark correctness and reuse gates are mandatory. Native HTTP generic rollback remains experimental and paused. Historical [Laravel fixture](examples/laravel/index.php) remains available.

## Verified benchmark — Laravel 12.75.0 (v0.3, full saturation sweep)

[Public benchmark run 47542384518](https://github.com/StefanoV1989/Phrunner/actions/runs/47542384518) completed all three worker-budget jobs (8, 16, 32) and the summary, 648 measurements total. Exact v0.3 candidate binary from [green CI](https://github.com/StefanoV1989/Phrunner/actions/runs/47487105802), four shared logical CPUs per job, C25/C50/C100, two opposite-order rounds, tracing JIT verified, no response cache. Ordinary Laravel, native single-index API, identical application and DB; Tensekai uses its native MySQL pool. The table reports the best observed persistent result per endpoint in the corrected 32-worker job, with other runtimes matched at the same concurrency. It is not a universal maximum.

| Endpoint | C | FPM | FPM keepalive | FrankenPHP classic | Tensekai classic | Tensekai persistent | Persistent / FPM keepalive | Persistent RAM MiB |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Ping | 100 | 1836.82 | 1881.77 | 1758.77 | 1962.51 | 11148.36 | 5.924x | 246.7 |
| Route | 100 | 1801.69 | 1853.58 | 1743.35 | 1926.85 | 10334.05 | 5.575x | 345.7 |
| Middleware | 100 | 1809.76 | 1855.40 | 1713.41 | 1903.93 | 9903.53 | 5.338x | 212.8 |
| User | 100 | 784.19 | 781.88 | 758.69 | 811.24 | 1915.32 | 2.450x | 325.6 |
| Search | 25 | 699.19 | 716.11 | 618.37 | 661.09 | 1182.90 | 1.652x | 331.9 |
| CRUD | 50 | 944.96 | 956.46 | 913.31 | 1004.66 | 1771.11 | 1.852x | 373.7 |

Values are median RPS; RAM is raw container cgroup usage, not peak PHP heap. The FPM keepalive arm still has substantial tail-latency spikes at several high-concurrency settings, despite passing validation. Standard FPM is shown separately. FrankenPHP here is classic mode, not a worker-mode comparison. All arms use equal configured worker budgets, but four shared logical CPUs are not 32 physical cores. Results from separate jobs/hosts are not paired. The earlier [32-worker run](https://github.com/StefanoV1989/Phrunner/actions/runs/47529647811/job/145703746491) is historical, not the corrected complete sweep. Reproduction sources and full artifacts: [benchmark sources](https://github.com/StefanoV1989/Phrunner/tree/3c7961b4be980a3f5a87261100f214a545f0e3c2/benchmark-preflight) and [completed summary job](https://github.com/StefanoV1989/Phrunner/actions/runs/47542384518/job/145749070068). These are v0.3 numbers, not a measurement of the v0.4 edge.

Earlier [v0.2 native inline benchmark](https://github.com/StefanoV1989/Phrunner/actions/runs/47486831819) and [historical separate-bootstrap benchmark](https://github.com/StefanoV1989/Phrunner/actions/runs/47456557442) remain available.

## Optional native TLS

Configure PEM files outside the application root:

```toml
[server.tls]
certificate = "/etc/phrunner/tls/fullchain.pem"
private_key = "/etc/phrunner/tls/key.pem"
```

The same instance accepts HTTPS directly, using rustls. The classic PHP SAPI reports HTTPS and the request scheme from the actual transport, not a forwarded header. Standalone is loopback-only; isolated managed public ingress and certificate automation have separate automated coverage. Production hardening and independent review remain gates. TLS was verified in [v0.2 CI](https://github.com/StefanoV1989/Phrunner/actions/runs/47478205906).

## Databases

Native MySQL and PostgreSQL pooling is opt-in and configured per satellite process, not globally. Indexed mode supports multiple exact local connection profiles per engine with independent credentials, size and idle limits; nonmatching connections use the ordinary PHP driver. Both engines may be configured together. Legacy one-profile settings remain supported separately. Native remote TLS pooling is not implemented. Database grants must enforce tenant isolation; the pool does not act as a database authorization boundary. See the [database manual](docs/manual/php-databases.md) for per-site configuration.

- MySQL: stock PDO/MySQLi; experimental opt-in native Rust/mysqlnd pool, with physical session reset, discard on uncertainty and no write replay. See [protocol and constraints](docs/MYSQL-PROTOCOL.md).
- PostgreSQL: embedded stock `pdo_pgsql` and `pgsql` extensions, using libpq. Direct PDO DSNs are unchanged. The release candidate adds real PostgreSQL integration tests; the v0.2 candidate adds a bounded Rust-native session pool with explicit ROLLBACK/DISCARD ALL; the v0.4 candidate provides an optional PgBouncer session-pooling configuration for ordinary PDO/pgsql; the separate tokio-postgres service is not wired to libpq. An additional opt-in, in-process libpq session pool uses a Rust exclusive-lease registry with ordinary PDO/pgsql calls for one exact loopback connection profile; [CI #50](https://github.com/StefanoV1989/Phrunner/actions/runs/47597272732) passed authentication, reset/isolation, saturation, backend failure recovery and 336 matched database samples on experimental commit `8578348`. Combined v0.4 integration validation and final security review are pending. See [PostgreSQL](docs/POSTGRESQL.md).
- SQLite: stock PHP extensions. Other trusted ABI-matched ZTS extensions may be configured explicitly; no arbitrary extension auto-loading.

## Release scope

[Current status](docs/STATUS.md) · [Roadmap](ROADMAP.md) · [SAPI](docs/SAPI-COMPATIBILITY.md) · [Architecture](docs/PERSISTENT-RUNTIME-DESIGN.md).

MIT licensed. Developed with AI assistance and developer supervision. No private framework source is included. Security and compatibility claims are limited to tests actually performed.

## Matched MySQL / PostgreSQL benchmark (experimental libpq pool)

**All four arms use classic PHP request mode**, not the persistent application callback, not PDO persistent connections and not an HTTP response cache. Only native database connections are reused in the pooled arms. OPcache is enabled; JIT is disabled by the supplied ini. Benchmark runs on four available logical CPUs, not 16 or 32 physical cores. [Full methodology, reproduction links and all 42 median result rows](docs/DATABASE-BENCHMARK.md).

[CI #50](https://github.com/StefanoV1989/Phrunner/actions/runs/47597272732/job/145917096281), commit `8578348d6cc9bcdb1933005e11b1c32abf495767`: same runner, classic PHP, native prepared statements, 100 authors and 10,000 posts, two opposite-order passes, 336 measured samples. At 16 PHP workers and C50:

| Endpoint | MySQL direct RPS | MySQL pooled RPS | PostgreSQL direct RPS | PostgreSQL pooled RPS | PG pool/direct | PG/MySQL pooled |
|---|---:|---:|---:|---:|---:|---:|
| User | 8933.69 | 13824.29 | 392.71 | 17915.22 | 45.619x | 1.296x |
| Search | 6732.84 | 9787.43 | 366.62 | 9995.59 | 27.264x | 1.021x |
| CRUD | 2776.78 | 2973.97 | 368.33 | 6004.17 | 16.301x | 2.019x |

These are fixture-specific medians, not Laravel application throughput or universal database rankings. PostgreSQL uses INSERT RETURNING; engines retain distinct cache, durability and authentication defaults. Direct PostgreSQL reconnects and authenticates on every request; its low baseline is not an engine-only comparison. Both pools use standard PHP query APIs. The measured revision predates the combined edge integration. See [benchmark source](benchmarks/db_matched.py) and run artifacts for all worker/concurrency combinations, latency, CPU and RSS. No public deployment claim.


## Verified native HTTP cache benchmark (experimental native cache)

The [100-sample matched CI run #21](https://github.com/StefanoV1989/Phrunner/actions/runs/47638188042/job/146046165400) compared cache enabled and disabled on the same release binary ([source](https://github.com/StefanoV1989/Phrunner/tree/2c4d876503c4385f3de2cec4a74162c2519c9138)). PHP 8.5.13 ZTS classic request lifecycle, AMD EPYC 7763 hosted runner with **4 available logical CPUs**, 32 configured PHP threads and 100 concurrent HTTP/1.1 loopback connections for the following subset. SQLite read-only fixture: 10,000 posts, indexed join returning 25 records. Median of two opposite-order passes, four-second measurements after one-second warmup. Hit rate measured from actual Age headers; response status and body markers validated.

| Workload | Cache OFF RPS | Cache ON RPS | Ratio | Measured hits | OFF p95 | ON p95 |
|---|---:|---:|---:|---:|---:|---:|
| Minimal PHP response | 25,944.42 | 73,850.96 | 2.847x | 100% | 7.524 ms | 2.810 ms |
| Database search | 8,998.48 | 72,591.82 | 8.067x | 100% | 17.505 ms | 2.850 ms |
| Mixed anonymous/authenticated | 9,032.90 | 40,601.22 | 4.495x | 90.01% | 17.543 ms | 5.686 ms |
| Authorization bypass | 9,008.36 | 8,927.18 | 0.991x | 0% | 17.548 ms | 17.463 ms |
| Unique URL / cache churn | 8,984.18 | 8,185.93 | 0.911x | 0% | 17.687 ms | 18.336 ms |

Database search runtime CPU consumption: 3.715 versus 2.440 core-equivalents. RSS at measurement end: 76.176 versus 75.865 MiB; not peak memory or a bound on RSS. Cache churn is a real cost; exclude high-cardinality or freshness-critical endpoints using NoCache. Cache defaults off and requires explicitly public responses. These are native PHP/SQLite fixture results, not Laravel, Laravel Rust, remote database, production network or 32-core results. No claim of superiority to another framework or of zero overhead. Safety CI independently verified original credential veto, private response veto, TTL, invalidation epochs, invalid policy and process isolation. See raw samples and environment in run artifact http-cache-benchmark. Optimization candidate [CI #22](https://github.com/StefanoV1989/Phrunner/actions/runs/47640321245) is a separate same-runner A/B comparison against this baseline; results are reported separately below.


### Cache optimization: matched follow-up

[CI #22, 240 successful samples](https://github.com/StefanoV1989/Phrunner/actions/runs/47640321245/job/146052983068), optimized source [f8667c8](https://github.com/StefanoV1989/Phrunner/tree/f8667c8516426472e3f4dd19d9c552a9d77bbb3c). Same runner, same PHP/SQLite fixture and SDK for baseline/optimized binaries, two reversed-order passes. 32 PHP threads, 100 concurrent HTTP connections:

| Workload | Optimized OFF RPS | Optimized ON RPS | ON/OFF | Baseline ON RPS | Optimized/baseline ON |
|---|---:|---:|---:|---:|---:|
| Minimal PHP | 55,397.30 | 169,831.58 | 3.066x | 158,332.85 | 1.073x |
| Database search | 12,350.27 | 165,191.32 | 13.376x | 153,738.84 | 1.074x |
| Mixed (90% hits) | 12,348.23 | 81,818.42 | 6.626x | 79,094.23 | 1.034x |
| Authorization bypass | 12,322.07 | 12,074.91 | 0.980x | 12,289.01 | 0.983x |
| Unique URL | 12,300.31 | 11,407.08 | 0.927x | 11,571.89 | 0.986x |
| NoCache unique URL | 12,319.44 | 12,035.01 | 0.977x | 12,377.36 | 0.972x |

The runner differs from #21; do not compare absolute RPS across runs. Hits improved, but unique-URL misses did not improve meaningfully against the original implementation, and several bypass workloads were slightly slower. Cache remains explicitly opt-in and public only; no automatic header-driven route selection and no private authenticated cache. #24 validated those final semantics; the performance results above are from the earlier optimization revision, not a benchmark of the later feature set. Use explicit route exclusions when appropriate. No claims comparing to other runtimes/frameworks.


### Stable release benchmark policy

The definitive comparative benchmark table will be published with the stable release and linked to its exact measured source commit, release tag, binary checksums and raw results. Existing numbers retain their original attribution; no final comparative results are claimed yet. See [release benchmark requirements](docs/RELEASE-BENCHMARKS.md).


## Public PHP CLI (candidate)

One command, `sakerserver ...`. Use `sakerserver --help` for the current command list. The complete package includes the native runtime and PHP-free management binary; the launcher execs the chosen binary once at startup. `sakerserver versions MASTER_TOML` lists locally registered committed runtime identities, not remote versions. No public saker-master command is needed. Internal binary names remain for service/test compatibility. Regression screening uses the original fixed paired reference `4f446dc7006d7b8d6c10e1817e3bbeecc186c3db` in every run; see [release benchmark requirements](docs/RELEASE-BENCHMARKS.md).


### Managed certificate rotation (candidate)

See [TLS rotation](docs/TLS-ROTATION.md) for the administrative `sakerserver tls rotate` command. Uses existing isolated hot-deploy generations, not per-request certificate checks. Native ACME issuance and scheduled renewal are implemented candidates; configurable ARI is under CI and real CA lifecycle validation remains open. See [current TLS manual](docs/manual/tls.md).


### Native database multi-pool (automated verification complete)

Indexed per-satellite profiles now support multiple MySQL and PostgreSQL pools in the same PHP process, lazy physical connections and bounded aggregate configured capacity. See the [database manual](docs/manual/php-databases.md). Full functional regression and the unchanged fixed-baseline benchmark retry passed; operational acceptance remains pending. See [STATUS](docs/STATUS.md) for both performance outcomes.

### WordPress support

WordPress runs in Classic mode as an ordinary PHP application; no Tensekai WordPress adapter is required or supported. Earlier ISEKAI adapter experiments are retired and are not a deployment recommendation.
