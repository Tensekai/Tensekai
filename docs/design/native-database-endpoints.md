# Database endpoint pooling experiment (not a shipped feature)

## Operator and application contract

One logical private host per actual upstream DB instance, using the ordinary engine port when an independent private address is available. For example, an operator may map tensekai-db.internal (hostname chosen by operator) to a MySQL listener on a private interface on port 3306, and PostgreSQL on port 5432. Existing upstream listeners must remain unchanged; fail if the proposed listener conflicts. A satellite does not define a separate named pool or duplicate the application's database credentials.

The application supplies its normal driver DSN, username, password, database and driver options. For PHP, evaluate a host-only alias intercepted by the embedded native path first. The administrator maps the alias to an approved upstream instance. A different host continues to use the ordinary stock driver. A general driver-compatible private protocol endpoint for Go, Node, Python and other clients is a separate experimental transport, not a requirement on the embedded fast path. Its additional handshake/transport cost must be measured.

The current explicitly configured per-profile native pools are retained as an optional existing mechanism. Application-provided credentials do not belong in the administrator's pool configuration or in log/metric labels. Server-side physical resource budgets remain administrator policy, distinct from client connection/retry settings.

## Safety and lifecycle requirements

- Partition physical connection ownership by backend engine and instance, isolated application/satellite scope, exact authenticated identity, database, and all connection options affecting protocol/session semantics. Never lease a physical session to another identity or application scope merely because the host matches.
- Establish upstream authentication before admitting a new identity, reject wrong credentials for both cold and warm requests, and never fall back to direct networking for a reserved pool alias after failure. Use an approved fixed upstream, not application-controlled arbitrary destinations. No publicly exposed broker by default.
- No plaintext credentials in configuration or logs for dynamic identities. Keep transient sensitive material only for the necessary upstream authentication; bound credential/session lifetime. Define and test password rotation, revoked access and generation invalidation; never accept stale credentials after the supported invalidation boundary. Do not replay authentication proofs or use a shared privileged database account.
- Bound the global number of physical sockets (idle + active + pending connect/reset), identity count, waiting requests and resource lifetime. Expire idle identities. Do not accumulate one unconstrained pool for every arbitrary failed login.
- Retain the existing confirmed MySQL reset, schema and collation checks and PostgreSQL rollback/DISCARD ALL lifecycle. Failed reset, unsupported protocol/options, cancellation, disconnect and stale backend must destroy or retire the lease. No replay of application requests.
- For a real wire endpoint, implement protocol-correct authentication over a protected private connection with verified certificates where applicable. Preserve client driver behavior in the qualified modes; don't require clients to disable certificate validation or silently downgrade authentication. Because authentication and transport differ materially from embedded PDO, qualify and document this path independently.
- Kantei: provision tenant-specific DB accounts/grants; phpMyAdmin signs in as the tenant DB account and only shows databases granted to that account. Do not run tenant browsing with a server admin account. One MySQL server can host many distinct logical databases.

## Transparent handshake and warm-session reuse

The default embedded path should feel exactly like a normal database connection: the caller supplies ordinary credentials and changes only the host. The pool automatically creates an internal partition after successful upstream authentication. It must not ask a hosting customer to register pool names, copy credentials into Madosho, or manage tokens. In particular, an application with two database accounts should transparently obtain two distinct internal partitions even in the same satellite; a second application must not inherit the first application's identity or permissions.

Reuse means re-leasing an already-authenticated physical connection, not granting a new caller authentication based on a remembered username or a client-supplied application identifier. Derive application scope from the trusted runtime, compare connection identity and credentials on every logical checkout, and retain the upstream identity and confirmed session reset. No additional upstream login round trip is necessary for a *valid* warm lease with unchanged supported identity and policy generation. New physical sockets require upstream authentication. An application that supplies different credentials must authenticate, not silently receive a cached session.

A password rotation, privilege change or tenant deprovisioning must retire affected sessions. Support explicit operator-driven invalidation and bounded refresh/lifetime, and document the distinction from immediate upstream revocation: a local pool cannot infer arbitrary database-side password changes from a successful ping. Measure the cost of revalidation and never claim instantaneous revocation without evidence. A wire-protocol endpoint for arbitrary clients must perform protocol-correct authentication independently; no authentication bypass or reusable bearer credential for callers.

## Hot deploy and configuration changes

Include the trusted Observer application generation in admission and lease ownership. At a successful generation transition, retire the previous generation's pool partitions, reject new leases from retired partitions, and close their idle sessions. Never return a retiring physical session to the next generation. Ordinary deploys may allow in-flight work to finish under its original isolated generation; explicit account revocation or deprovisioning requires an appropriate immediate retirement policy. The new generation uses the application's current ordinary connection options on its first connection and authenticates new physical sockets upstream. Do not discover or scan arbitrary secret files: use the existing Observer deploy scope/explicit invalidation events and the actual driver connection parameters. Changes outside that scope must be reflected by fresh driver parameters or an operator invalidation signal. Never infer current credentials merely from a request path or app name.

Application retry count and persistent-connection preferences are client/driver behavior, not an upstream MySQL setting. Preserve supported semantics; server-wide physical connection limits, idle expiry and admission remain infrastructure policy. Benchmark unchanged warm generations separately from the cold first request immediately after a deployment, including concurrency and resource accounting across generation transitions. Include a same-host credential change, database change and supported connection-option change in MySQL and PostgreSQL fixtures, and verify that a retired generation never becomes reusable.

## Admission, fixtures and measurements

Run isolated CI services using disposable credentials only. Test two independently provisioned users/databases in one backend with alternating requests within a satellite, and separately across satellites; verify actual identity, schema, data and privileges. Test cold and warm wrong credentials, password change/revocation with explicit invalidation, no shared session variables, tables or transactions after reuse, streaming/cancellation, capacity and many invalid identities. No weakening of admission or reset.

Paired benchmark on same runner: ordinary direct host vs embedded alias vs optional protocol endpoint; same client, upstream instance, SQL queries, response verification, concurrency, connection lifetime and physical cap. Measure no-added-delay and realistic 5ms added database latency, RPS/p95/p99, errors, PSS, connection creation/reuse and reset counts. Run MySQL and PostgreSQL separately. A transport-only relay baseline is not evidence of pooling. Keep the existing release behavior until qualified; publish no universal performance or security claims.

## Current engineering order

1. Implement and validate the embedded dynamic alias per backend, initially explicit opt-in. Shared physical-capacity and bounded authenticated identity registry.
2. **Qualify Classic first**, separately for MySQL and PostgreSQL. Compare the automatic embedded pool with the current configured native pool and stock direct connections on the same runner, with identical queries, verified responses, capacity and concurrency. Keep the current configured-profile mode intact. Reject promotion if there is a material regression (target no more than 1%, confirmed by repeated paired measurements) or any loss of isolation/reset correctness. Only after Classic passes, qualify Isekai with the same methodology and multiple applications.
3. Evaluate the private wire endpoint separately with non-PHP clients and appropriate authentication; choose the default only after matched measurements.
4. Document only actually supported connection modes, deploy configuration, scope and recovery. Kantei provisioner remains separate.


## Standalone Classic qualification — 29 December 2026

The combined experimental runtime has passed the stated one-percent approximate throughput gate against a separately built pristine pre-feature binary, using the same PHP SDK and release build settings within each run. This is not a published release or a multi-satellite qualification.

| Scenario | Pristine RPS | Automatic RPS | Change | Evidence |
|---|---:|---:|---:|---|
| MySQL, no added delay | 11158.24 | 11185.28 | +0.242% | [52391483643](https://github.com/Tensekai/Tensekai/actions/runs/52391483643) |
| MySQL, 5 ms added delay | 390.80 | 390.82 | +0.004% | same run |
| PostgreSQL, no added delay | 7277.85 | 7221.40 | -0.776% | [52386462544](https://github.com/Tensekai/Tensekai/actions/runs/52386462544) |
| PostgreSQL, 5 ms added delay | 193.04 | 192.92 | -0.063% | same run |
| No database, both enabled | 24096.87 | 24337.80 | +1.000% | [52386462526](https://github.com/Tensekai/Tensekai/actions/runs/52386462526) |
| No database, both disabled | 24096.87 | 24361.57 | +1.098% | same run |

Each database run has 64 trials (eight repeats of each of four modes at each latency), with actual response checking, two capped database identities, per-entrypoint scopes, confirmed session cleanup, and observed deployment generation changes. The dual-engine run includes actual simultaneous PDO connections, two local entrypoints, and 18 balanced ping trials. Runner performance varies: compare only within each row's paired run. All three runs use the same integrated runtime source after the PostgreSQL ownership correction (runtime checkpoint `ad171e945193138498ebbb2d22193ee0667d6806`; later commits change documentation and workflow triggers only). The final three benchmark runs verified 7,571,232 responses with zero bad responses, in addition to the functional checks. The worst measured throughput regression against pristine was 0.776%, and against the current configured pool was 0.696%. These are paired medians, not a statistical guarantee for all workloads. No customer workload or real satellite hosting test is represented by these synthetic numbers.

### Managed-hosting qualification still required

Keep the standalone guard until a separate supervisor integration is qualified. The ordinary managed worker environment currently excludes the experimental runtime settings. The managed configuration must supply a trusted operator policy, not accept the database endpoint or capacity from the PHP application. Reserve physical capacity at the supervisor across sites and overlapping deployment generations (including idle, active, pending and retiring sessions), with bounded per-engine assignments before starting children. Do not multiply each worker's current maximum by the number of satellites or grant unrestricted settings via application environment. Keep the site process/identity boundary and admit only scope-qualified requests. Tie application generation to the managed deployment contract. Verify the documented hot-deploy behavior with two actual distinct managed sites, a safe failed start and recovery, existing static-pool behavior, credential/config rotation, resource bounds and paired performance. If the old and automatic mechanisms cannot share a proven budget, keep them mutually exclusive. Separately qualify fiber-local scope and interruption behavior before enabling Isekai. A generic wire proxy, TLS policies and unsupported driver variants are not provided by the current PDO alias experiment.
