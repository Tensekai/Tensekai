# Tensekai Native: standalone Rust modules callable from PHP

**Status: approved design, not implemented.** Owner decision 2026-12-23: Tensekai Native (not Isekai Native or Tensekai Native). It is a separate, optional subsystem available to both Classic and ISEKAI; it is not another PHP execution mode. Implement as its own macroarea after the current PHP performance qualification, without changing the accepted PHP hot path or weakening isolation. The explicit `tensekai native compile <module>` interface and mode-specific wait semantics below supersede all older names and deployment/build statements. All code examples below specify the target SDK; they are not claims of existing functionality.


## Authoritative implementation contract — 2026-12-23

### 1. Developer workflow: source is permanent, compile is explicit

The site author writes ordinary Rust source in a private project directory (never under a public document root):

```text
<site-root>/
  native/
    analytics/
      Cargo.toml
      Cargo.lock
      src/
        lib.rs
        ...
  public/
    index.php
  ...
```

```bash
cd <site-root>
tensekai native compile analytics
tensekai native status analytics
```

Resolve `analytics` against the authorized site's private `native/` directory, not the caller's arbitrary paths. Reject invalid module identifiers, ambiguous site context, symlinks/traversal and unauthorized callers. A compile command snapshots the source, uses a pinned Cargo toolchain/lockfile in a separate constrained builder, validates exports, ABI/protocol and permissions, generates PHP wrappers, then health-checks and atomically activates the immutable candidate module generation. Never alter or remove the original source/project files. Do not trigger compilation on PHP deploy, hot deploy, service restart, source upload, observer event, first request or method invocation. Source changes mark SOURCE_CHANGED / NEEDS_COMPILE. A failed compile leaves the last healthy version and compatible wrappers active. Explicit disable/revoke overrides restart recovery. Native compiled outputs and caches are private per site and generation, outside document roots.

Persist and expose last successful compilation time (UTC ISO-8601 plus local display), last attempted compilation time/result, duration, source fingerprint for active build vs current source, artifact digest, active generation, SDK/protocol version, activation time, dirty status and sanitized failure details. Log start, completion/failure, activation/rollback, module/site and correlation ID. Example CLI output format:

```text
analytics  ACTIVE
Last compiled: 2026-12-23T14:00:00Z (2026-12-23 23:00 JST)
Active generation: <id>   Source: <digest>   Artifact: <digest>
Current source: unchanged | NEEDS_COMPILE
Last attempt: success | failed (<timestamp>)
```

Only successful compilation updates last-successful compile time; activation failure is separately visible. Status, CLI logs and Panel render the same durable records. No production credentials in build logs. The Panel may expose a Compile button invoking the same authenticated command path, not a shell terminal.

### 2. Export Rust functions and generate real PHP classes

Target SDK (illustrative Rust signature, not executable before SDK implementation):

```rust
#[tensekai::export]
pub fn calculate(values: Vec<f64>) -> f64 {
    values.iter().sum()
}
```

The module name `analytics` maps to a canonical PHP namespace/class `Tensekai\Native\Analytics`. An exported function maps to a real typed static method, not magic __callStatic. Derive deterministic names with validated collisions and explicit aliases where needed. Only annotated/manifest-approved exports are callable, not every function in lib.rs. Support ordinary modules/submodules/dependencies via Cargo. Generate wrappers and DTOs from actual export signatures and publish their contract, schema hash and generation identity. Example consumer:

```php
use Tensekai\Native\Analytics;

$result = Analytics::calculate([1.0, 2.0, 3.0]);
```

Generated wrapper concept:

```php
namespace Tensekai\Native;

final class Analytics
{
    /** @param list<float> $values */
    public static function calculate(array $values): float
    {
        return NativeRuntime::call(
            'analytics', 'calculate', [$values]
        );
    }
}
```

`NativeRuntime` is the proposed generic first-party Native client; implementation and type checks must not rely on PHP coercion alone. Register generated real PHP wrappers through a deterministic PSR-4/Composer autoloadable package or SDK bootstrap, independent of framework. PHP IDEs see real static method signatures, PHPDoc and DTO definitions for autocomplete, type checking and navigation; PHPStan/Psalm must validate an example without fake runtime stubs. A developer can obtain the generated contract locally via the SDK/explicit compile or export it from a remote authorized site; no compiler is required in VS Code simply to use already-generated wrappers. Keep generated files separate from user code and never overwrite manual classes. Publish/retain wrappers and active module contract coherently; no mismatched schema dispatch. Incompatible signature changes require explicit contract activation and appropriate application generation refresh/drain (old Isekai PHP classes cannot be redefined in a live Zend context). Validate version/hash per call, keep prior generation for already-admitted in-flight calls, fail closed with actionable error on mismatch. No silent reflection fallback to arbitrary Rust symbols.

### 3. Separate execution subsystem, same PHP call in Classic and ISEKAI

Use a long-lived supervised Rust Native worker per site/module generation (bounded worker pool where useful). It is separate from Zend-owned PHP Classic and ISEKAI execution, with its own CPU/memory/concurrency limits and no relink of the web server for customer modules. Default transport: authenticated, bounded versioned framed local Unix-domain IPC; use typed owned values only, no raw Zend pointers/zvals beyond PHP owner thread. Keep workers warm, avoid fork/start per call. Dedicated native compute threads/pools avoid blocking the ISEKAI owner or saturating web threads; benchmark queue costs and overhead before tuning. Per-site identity, export authorization, capabilities and generation checks are mandatory. Disabled mode starts no Native worker/builder and adds no meaningful request-path overhead.

**Synchronous-looking call, mode-dependent scheduling:**

- Classic: the PHP caller/worker waits for the Rust result (blocking from PHP's perspective). The Rust computation runs in the dedicated Native worker, not on the PHP thread. Other Classic workers remain independent; do not invent Fiber semantics for Classic.
- ISEKAI: submit the call and register a request-scoped completion ticket safely with the existing native readiness scheduler. If no immediate result and the caller is eligible for suspension, suspend the current Fiber, retain its context under existing isolation invariants, and let the owner run other ready Fibers. On completion, validate site/module/generation/ticket and resume the original Fiber on its owning thread exactly once; convert the owned result to PHP there. No busy wait, polling sleep, re-entrant Zend call, cross-owner resume, or reuse/reset of suspended context. Reuse proven readiness mechanics without coupling Native workers to PHP database internals. If completion precedes suspension, deliver exactly once without losing wakeups. Unsupported ISEKAI contexts fail explicitly or follow a documented bounded synchronous fallback only when safe; never claim suspension for a blocking path. Cancellation, timeout, process crash, malformed response, saturation and hot generation swaps must yield structured failures and reclaim resources; late results are discarded, no replay after uncertain side effects.
- Same method, return type and exceptions for both; no user-visible scheduler-specific calls or second Laravel application. The synchronous-looking method returns the result before subsequent PHP code continues. A slow native call should suspend only its own ISEKAI Fiber, not the entire owner thread. A Classic request is still occupied until return.

```text
PHP request -> Analytics::calculate(...) -> validated Native bridge
        Classic: wait on bounded IPC reply
        ISEKAI: submit -> park caller Fiber -> run other Fibers
             -> Rust worker replies -> scheduler wakes matching caller
        both: validated typed PHP result / structured exception
```

For longer work exceeding HTTP deadlines, a separate explicit durable jobs interface (submit/status/result/cancel) can return a job ID immediately (e.g., HTTP 202). This is not the same as the direct static method and does not implicitly detach a synchronous call. Use bounded queues/backpressure, deadlines, idempotency keys for effects, ownership, audited cancellations, durable state/recovery. No arbitrary PHP closure teleportation or automatic PHP-to-Rust conversion; the developer writes the Rust implementation. SQL execution time alone does not improve by moving identical queries, but CPU-heavy processing and carefully implemented bulk operations can benefit; prove it with representative workloads.

### 4. Implementation checklist for Sol (Native-only assignment)

1. [ ] Audit existing native worker/supervisor, readiness scheduler and historical Native prototype; reuse verified pieces only, record exact commits, preserve Classic/ISEKAI defaults.
2. [ ] Create isolated Native SDK, manifest, export macros/schema, registry and explicit compile CLI; implement source validation, sandboxed build, durable compile logs/status, last-good activation and rollback. No deployment/restart auto-compile.
3. [ ] Generate genuine typed PHP classes/DTOs and autoload integration; prove IDE/static analysis and PHP invocation on PHP pure, Laravel, Symfony (Ariel privately if later authorized). Check incompatible API changes and generation consistency.
4. [ ] Add persistent site/module Native worker, bounded IPC, capability grants and supervised worker lifecycle independently of PHP mode. Validate argument/return types, exceptions, cancellation/timeouts, overload and crash restart. Do not load arbitrary tenant code in Zend/master.
5. [ ] Wire the same typed bridge into Classic with bounded wait, then into ISEKAI with proven owner-thread Fiber suspend/resume through the existing scheduler. Demonstrate fast parallel request during a deliberately slow native call, cancellation/early completion/races, K128 reset and no cross-request or cross-site leak. Test both modes, scheduler-off behavior, all supported runtime versions.
6. [ ] Verify explicit module compilation/dirty state and restart; compile failure preserves old artifact, repeat compile, rollback, crash during activation, in-flight calls drain, revoke, removed source, schema mismatch and module namespace collision. Include malicious builds and IPC/tenant isolation tests.
7. [ ] Benchmark realistic CPU-heavy analytics (e.g., matching, aggregation), streaming CSV/XLSX and PDF/OCR against equivalent optimized PHP, plus short calls and different input sizes to quantify IPC overhead. Report correctness and total elapsed time including bridge, CPU/RSS, throughput/p95/p99, cold/warm, concurrency, failure/cancel behavior. Separate native compute speed from database delay. Measure disabled-path Classic/ISEKAI against fixed accepted baseline. Never present green CI alone as speedup.
8. [ ] Add optional durable jobs after direct synchronous-looking bridge is qualified; document status/cancel/recovery and transactional/idempotent behavior; no mandatory queue dependency for direct calls.
9. [ ] Document exact user CLI, source example, generated PHP API/autocomplete, Classic vs ISEKAI behavior, logs/status, build/rollback and limits. Run targeted GitHub CI in parallel where independent and final full regressions on one verified runtime. Keep Native feature behind optional site enablement until qualification; security/operational gates below remain mandatory.

No changes to the PHP runtime optimization roadmap or release defaults as part of this documentation decision. Do not run CI for documentation-only changes.

## Project layout and developer workflow

Private satellite root/native/<module>/ is a Cargo package. Default Cargo.toml, Cargo.lock and src/lib.rs, additional src files, modules, tests and assets (OCR models etc.). Cargo custom lib path is permitted only via validated manifest within the staged tree. Allow a single-file scaffold for beginners and precompiled Wasm component + versioned manifest as alternatives. Source and dependency declarations remain editable; never delete original Rust source. Build outputs, dependency cache and binaries live in Tensekai-owned private storage outside document roots; isolate by site/module/generation. No generated executable content served by HTTP. Per-module name/exports, schemas, capabilities, resource quotas and ABI/protocol version declared in manifest. Build via explicit authorized CLI/Panel, using a validated immutable source snapshot; observer only marks dirty, never builds or activates arbitrary HTTP uploads. No automatic rebuild: even approved deployment changes only mark the source dirty until an explicit Build command. Compile only when the operator explicitly invokes the Native compile command (or the equivalent authorized Panel action), validate result, stage, atomically activate, drain active jobs safely, roll back on failed compile/activation; keep prior working artifact and bounded retention. No build or dynamic module load on ordinary HTTP path. No compiler/Wasmtime dependency in base server; separate optional tooling/packages and disabled-path performance gate.

## Typed SDK and developer experience

Ship first-party documented Cargo SDK and scaffolds (`tensekai native init/compile/status/list/call/stubs/disable/rollback`; `compile` is the canonical command, remaining subcommands are proposed). Use explicit annotated exports such as `#[tensekai::export]`, supported scalars/strings/bytes, typed DTOs, arrays, optional/null, Result<T,E>, checked integer widths and documented float/string encoding semantics. Generate versioned contract from actual exports, PHP namespaced typed wrappers/stubs with PHPDoc for DTO shapes, IDE autocomplete and PHPStan/Psalm integration; avoid duplicate loaded stub declarations. Generate wrappers and stubs during successful explicit compile/install and fail incompatible manifest or collisions before activation. Same registry for PHP dynamic call, typed wrapper and CLI. PHP wrong types/count/names/ranges/unknown export, unavailable/disabled module, deadlines, resource limits, invalid result, module domain errors, panic/crash/trap map to explicit structured exceptions and error codes with correlation ID; validate input/output and schema at runtime independent of PHP coercion, no raw pointers/zvals beyond owner thread, bound size/depth. User-facing safe messages; detailed sanitized build diagnostics with module/file/line/column and suggestions only to authorized operator; never expose secrets/host paths or stack traces to HTTP clients. Provide build status and docs (successful and deliberately wrong argument examples, optional parameters, DTOs, error handling, file handles, DB grants, async job status, rollback); examples must compile against released SDK, not pretend pseudo-code works. Use stable backend-neutral typed protocol, no requirement for PHP FFI extension.

## Native file and database workloads

First PoCs: (1) born-digital PDF text extraction and scanned-PDF rendering/OCR with explicitly pinned supported language models/licensed dependencies, warm model reuse, per-job isolated input/output; (2) streaming large CSV via csv, Excel reading via calamine or suitable library (verify actual memory behavior; Excel is not automatically streaming), validation, typed mapping, batched results or DB import; (3) large dataset aggregation using appropriate Rust library. Benchmark PHP alternatives including streaming readers, existing OCR service/CLI, and native database bulk operations, not artificially weak PHP. Compare correctness, total elapsed time, rows/sec, peak RSS, CPU, bridge overhead, cold/warm, errors, concurrency. Avoid copying full input/output through PHP: use scoped opaque file handles or canonical private upload references with validated access, bounded previews and compact result summaries. Jobs larger than HTTP deadline should use durable supervised job API, per-site quotas and polling/cancellation; no hidden background task started by uncontrolled client.

Rust can use SQLx or equivalent standard driver, own DB connections/pool, independent of PHP PDO. Expose optional site-defined named DB profile/alias, e.g. import, via explicit per-module capability; administrator/site owner explicitly maps it to permitted database credentials stored by trusted secret management. Allow same configured endpoint/database/account as PHP only by explicit authorization, preferably dedicated restricted import role and staging tables. Never auto-read .env or wp-config.php, never send password in PHP request args/CLI argv/logs, never share native PHP physical pool handles or pretend Rust transaction is PHP transaction. Deliver only required secret/capability at runtime to isolated worker, never compiler, no global credentials or cross-site profile access. A native worker with granted DB credentials can use them within that account's permissions; enforce least privilege and network restrictions at OS and DB level. Independently cap total DB connections including PHP and Rust. Use parameterized inserts/batches; PostgreSQL COPY or MySQL supported bulk insert where equivalent and safe; do not enable arbitrary server-side file reading or LOCAL INFILE on untrusted input by default. Staging and validated publish/merge, explicit transaction scope, idempotent import job IDs/uniqueness, durable progress, error row counts/bounded sanitized diagnostics, cancel/rollback behavior and no silent replay after uncertain writes. Avoid one massive transaction by default; define all-or-nothing versus resumable semantics explicitly. If Rust returns rows to PHP, bounded chunks and PHP transaction ownership; never mix separate connections in one claimed atomic transaction.

## Runtime, Panel and final security acceptance

Untrusted tenant native code runs only in supervised unprivileged per-site isolated worker with restricted filesystem/network, distinct site identity, OS sandbox/resource controls (evaluate namespaces/seccomp/Landlock/cgroups and supported host prerequisites). No arbitrary tenant .so inside master or Zend satellite; trusted admin-only FFI separate and opt-in. Wasmtime/WASI optional, deny capabilities by default. Explicit grants for individual modules, paths, files, DB aliases, network destinations; no implicit shell/process launch permission. Treat Rust source/dependencies/build scripts/proc macros as arbitrary executable code: separate sandboxed compiler with no production secrets, no shell interpolation, fixed executable and validated argv, pinned lockfile and toolchain, network-deny default or controlled dependency fetch, bounded CPU/RAM/disk/time, safe dependency cache, no host socket or inherited privileged FDs. Never accept source paths, arbitrary commands, library/symbol names or arbitrary URLs from public HTTP callers. A PHP function can dispatch only to installed authorized named exports in its own site, not compile/install/exec. Per-request caller/site binding and app authorization remain separate; PHP business authorization required for sensitive operations.

Panel: site opt-in, secure upload/staging (archive traversal, symlink/hardlink and decompression limits), source tree/manifest validation, review dependencies, exported signatures, capability approval, build logs, status, quotas, disable/activate and rollback. RBAC, CSRF, authenticated admin/deploy channel, audit logs, no arbitrary terminal; enforce capabilities server-side, not UI-only. No access from public web root to native sources or artifacts.

Mandatory final security hardening and continuous testing: malicious source/build scripts/proc macros and dependencies; remote file injection, remote command/shell/argument injection, path traversal/symlink/hardlink/TOCTOU, archive bombs, unsafe dynamic library loading/symbol dispatch, IPC impersonation/malformed frames/replay/cross-tenant request forgery, unauthorized export/privilege escalation, sandbox escape/file/network/secret exfiltration, DB profile and transaction isolation, malicious PDF/image/CSV/XLSX/model input, parser/fuzz tests, crashes/panic/traps, infinite loops/memory/disk/CPU exhaustion, process spawning, timeout/cancellation and child cleanup, concurrent activation/rollback, credential rotation and revocation, disabled-mode no attack path. Dependency SBOM/advisory scans, independent review and documented limitations; fail closed on unsupported sandbox prerequisites. Never promise complete security. No stable release before required correctness, performance, security and operational gates; no new CI for documentation only.

## Explicit module build and restart semantics (owner decision 2026-12-14)

User places complete project in native/<module>/ and invokes the public CLI with only its validated module identifier, e.g. `tensekai native compile analytics`, scoped to the authorized satellite. Resolve native/analytics internally; default Cargo src/lib.rs export entrypoint, optional validated manifest override, never arbitrary path argument. No automatic build or activation on source change, including after restart, regardless of observer or panel; replace earlier optional auto rebuild proposal. Observer marks SOURCE_CHANGED / NEEDS_BUILD only. Panel shows active generation plus source state and build diagnostics; explicit authenticated Compile button uses same API. Successful build validates snapshot, stages immutable artifacts, persists active manifest with source digest, artifact digest, SDK/ABI and capabilities; atomically switch only after health validation and durable metadata (file and parent-directory sync), keep old active artifact and drain safely. Persist active generation separately from current source fingerprint in Tensekai-owned state outside site root. On service/master/satellite restart, verify and reload last active artifact only (or fail closed if missing/corrupt/revoked); never execute or compile modified source implicitly. Dirty status recomputed against last built source manifest on startup, including deletions. Failed build, interrupted build, crash during activation and invalid/missing source preserve last valid approved artifact; explicit disable/revocation overrides restart. Test first build, changed source, failed rebuild, restart while dirty, source deletion, crash before/after durable commit, rollback and cross-site lookup. No code execution in this initial design update.

## Owner decision 2026-12-15
Historical decision: implement Native immediately after the current PHP performance macroarea, including its regression/competitive/application gates, before optional native WebSocket. The 2026-12-23 decision renames the feature Tensekai Native and specifically replaces deployment-time builds with the independent explicit compile command. General multilingual execution platform and Docker replacement are out of scope. Preserve the Rust source/Cargo workflow, typed PHP interface and all isolation/security requirements above.
