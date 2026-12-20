# PostgreSQL support

PHrunner's embedded PHP build already enables `--with-pdo-pgsql --with-pgsql` and links libpq. No extra PHP extension installation is needed on that build; the OS must supply the appropriate libpq shared library (Ubuntu: libpq5).

```php
$pdo = new PDO(
    'pgsql:host=127.0.0.1;port=5432;dbname=myapp;sslmode=require',
    getenv('DB_USERNAME'),
    getenv('DB_PASSWORD'),
    [PDO::ATTR_ERRMODE => PDO::ERRMODE_EXCEPTION, PDO::ATTR_EMULATE_PREPARES => false]
);
```

For remote deployments use certificate verification (`sslmode=verify-full` and trusted CA), not just encryption. Standard PostgreSQL access is direct libpq, not the PHrunner MySQL transport. Do not set MySQL interception variables to enable PostgreSQL.

The release candidate CI starts disposable PostgreSQL and checks extension presence, PDO native prepared CRUD, pg_query_params, abandoned transaction rollback, session-variable isolation and concurrent requests. These integration tests passed in v0.3 CI 47487105802. The independent tokio-postgres internal pool is implemented; an additional experimental libpq pool now supports transparent exact-profile PDO/pgsql reuse, as documented below. An external PgBouncer service can be used with standard libpq DSNs; choose pooling mode compatible with application transactions/prepared statements, and validate it separately. Do not claim equivalent PostgreSQL speed gains from MySQL benchmarks.

## Native Rust session pool

`src/postgres.rs` adds a bounded, exclusive lease API, numeric loopback-only connection target, separate ROLLBACK and DISCARD ALL before returning a healthy lease, and mandatory disposal on dropped/uncertain leases. The CI regression covers backend PID reuse, temporary tables, prepared statements, advisory locks, failed transactions, checkout deadline, and concurrent requests. This is an internal native service, **not connected to PDO_PGSQL or libpq**; existing PHP applications still use standard direct PDO. Protocol integration requires its own correctness/security gate. The native pool regression passed in v0.3 CI 47487105802; no transparent PDO performance or production claim.

## Application-accessible session pooling (v0.4 candidate)

Use [deployment/pgbouncer.ini.example](../deployment/pgbouncer.ini.example) with a separately installed PgBouncer, a dedicated PostgreSQL account, protected auth file (readable only by the pooler), and a private loopback listener. Store real credentials outside the repository. Change the application DSN port to 6432 (Laravel DB_PORT=6432); standard PDO and pgsql drivers stay unchanged. The candidate CI exercises actual pooled backend reuse, abandoned transaction rollback, temporary tables, prepared statements, advisory locks, wrong-password rejection and concurrency through embedded PHP. Session pooling preserves session semantics until disconnect; do not use persistent PDO client connections if you expect release at each PHP request. This is external PgBouncer, not an in-process Rust/libpq adapter. No private DB or credentials are used. See https://www.pgbouncer.org/config for authentication and deployment options. Avoid cross-tenant credential sharing and validate TLS separately for non-loopback DB links.


## Official Classic in-process libpq session pool (explicit connection profile)

An alternative to external PgBouncer: Rust owns a bounded registry of exclusive physical libpq handles; the original embedded PDO_PGSQL/pgsql drivers still execute all queries. This is distinct from the tokio-postgres internal service above. No PHP wrapper, DSN alias, SQL replay or libpq protocol emulation. Only synchronous PQconnectdb with a matching parsed connection profile is pooled; asynchronous connect APIs and unrelated DSNs continue to use stock libpq. Requires trusted loopback PostgreSQL with UTF8, explicit plaintext opt-in and password authentication (e.g. SCRAM-SHA-256 in pg_hba.conf). A backend authenticated without using the supplied password is refused by the pool. Nonmatching direct connections still follow stock libpq and server authentication policy. No remote/TLS pooling claim.

For Classic with a matching administrator-supplied profile, this is the recommended native path. The matched Laravel Classic benchmark [50571193220](https://github.com/Tensekai/adapter-laravel/actions/runs/50571193220) verified physical reuse and confirmed reset with zero errors; measured 234 to 822 requests/s on PostgreSQL User and 230 to 797 on CRUD at 64 clients. Do not silently invent a profile or disable direct connections for nonmatching DSNs. The existing Classic CI checks isolation and recovery; a relative direct-versus-pooled latency floor additionally detects loss of the demonstrated acquisition advantage.

Configure at process startup using a protected service environment (the password below is a placeholder, not a command-line credential):

```text
PHRUNNER_PG_POOL_DSN=host=127.0.0.1 port=5432 dbname=myapp user=myapp password=<secret> sslmode=disable connect_timeout=5
PHRUNNER_PG_POOL_SIZE=16
```

The application uses its ordinary PDO DSN with sslmode=disable and PDO::ATTR_TIMEOUT=5 and the same credentials. All parsed connection options must match exactly; the initial scope is one explicit profile per process. Invalid opt-in configuration rejects PHP server startup. Never use PHP persistent PDO/pg_pconnect together with this pool: a physical lease remains checked out until libpq finish. Nonmatching profiles are direct connections, not subject to the pool cap, and direct DB access remains an OS/admin policy. Pool exhaustion fails connection creation after a bounded wait; no fallback on matching acquisition failure. Configuration and credentials are fixed until process restart; rotate/revoke via restart and drain. No secrets or SQL in pool stats. Keep environment and app code trusted, no runtime mutations to libpq defaults. Dynamically loaded extensions are outside the verified interception scope.

On finish, detach the application notice processor, reject uncertain/pipeline/active states, roll back if required, issue DISCARD ALL separately with a bounded deadline, restore client settings and verify healthy idle state. Drop uncertain, traced, explicitly reconnected or custom-receiver handles. Idle handles are exclusive and expire on checkout after 60 seconds. No guarantee against arbitrary extension/FFI activity or external cancellation handles; review before production. Pool size is per process, not a global DB connection limit.

Candidate CI adds a real PDO/pgsql regression (physical PID reuse, prepared statements, rollback, temporary tables, advisory locks, LISTEN cleanup, separate handles, bad password, saturation, direct nonmatching profile, terminated backend and drain), followed by matched direct/pooled MySQL and PostgreSQL benchmarks using the same fixture (100 authors, 10000 posts, user/search/CRUD; 4/8/16/32 worker budgets, 336 measured samples, same runner). PostgreSQL uses INSERT RETURNING to obtain the generated ID in the insert operation. Engine defaults differ; compare within each DB before interpreting cross-engine throughput. No performance numbers or production claim before logs pass.

CI #48 compiled and passed the direct PDO, internal Rust pool and external PgBouncer checks, but stopped at wrong-password rejection in the new native test; benchmark was skipped. The disposable PostgreSQL host-network listener may have matched initdb's default loopback trust rule. Require explicit SCRAM host authentication and independently verify correct/wrong passwords through stock psql before running the pool tests; retain the original negative regression and refuse passwordless pooled backends. Root cause not confirmed until retry passes.

CI #49 confirmed independent SCRAM authentication and passed the earlier wrong-password, isolation, nested saturation and concurrent reuse assertions, but failed the first request after pg_terminate_backend. Idle libpq status alone is insufficient to establish transport health; the candidate now rejects any unexpected socket readiness before leasing or retaining a reset idle connection. The regression waits for confirmed backend termination rather than sleeping. No SQL replay: a failure occurring after checkout remains a client-visible error, with uncertain connections discarded. Retry pending.

CI #50 passed idle recovery and all native PDO/pgsql checks (`created=2 reused=209 reset=211 discarded=1 saturated=1 drained=true`, intentional saturation/discard) and all 336 matched measurements. [Combined candidate CI #52](https://github.com/StefanoV1989/Phrunner/actions/runs/47604236653) is validating merge f4ddc87; final audit remains open. See README for exact benchmark context and results.

See [matched database benchmark](DATABASE-BENCHMARK.md) for the complete 336-sample methodology and all 42 summarized rows. Every arm uses classic PHP, no persistent PDO or application callback, and no response cache. Deployment behavior is documented in [HOT-DEPLOY.md](HOT-DEPLOY.md).
