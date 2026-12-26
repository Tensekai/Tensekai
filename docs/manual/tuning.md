# Performance and memory tuning

[Manual index](README.md) · [TOML reference](configuration.md) · [Madosho](madosho.md)

Start with the reference configuration used for the unified release candidate, then vary one setting at a time. All benchmarks must compare the same application, runtime revision, runner, CPU quota, concurrency, database, response checks and network delay. RPS alone cannot establish safety or customer-visible performance.

## Select the mode first

**Classic** is the right default for unadapted applications, legacy PHP, WordPress and heterogeneous shared hosting. PHP request initialization and shutdown occur on every request. It generally has a lower persistent memory footprint; native SQL pools may still be used independently.

**Isekai** is suitable for qualified Maseki applications with expensive bootstrap or overlapping I/O. A world contains a private context and an available Fiber. Ordinary synchronous work takes the direct path; eligible I/O suspends only that Fiber. Tensei restores the world after every request, including cancellation. Kage reduces duplication of identical read-only snapshot pages, not all private working memory.

## Recommended reference starting points

| Available logical CPUs / budget | Classic starting point | Isekai starting point |
|---|---|---|
| 1 | 1 PHP thread, 128 in-flight default unless measured lower is desirable | 1 thread × 32 worlds; in-flight >= 32 |
| 2 | 2 threads | 2 × 32 worlds; in-flight >= 64 |
| 4 | 4 threads | 4 × 32 worlds; in-flight >= 128 |
| >4 | Start with effective CPU allocation; benchmark up/down, max 128 parser | Current registered snapshot profile caps owners at 4. Do not configure >4 owners or infer horizontal scaling. |

Logical CPU count is not a physical core count; take account of cgroup/VM quotas, DB traffic and Rust networking work. Classic's parser default uses available parallelism (fallback 4, max 128). If unspecified, normal max_inflight is max(128, threads × 4). This does not create that many PHP threads.

```toml
[server]
php_threads = 4
max_inflight = 128

[php]
restore_verify_interval = 1024
restore_verify_step = 1
```

This is a fragment of a worker TOML; the required application table and a suitable PHP INI still need configuring. The same reference uses the private Madosho `isekai = true` for admitted Isekai only. In current Classic, nondefault restore sampling values are rejected when no admitted snapshot/fleet exists. Use the defaults in mixed-site shared configuration unless qualified.

## Trade-offs and combinations

| Setting | Increasing it can help when... | Costs / restrictions |
|---|---|---|
| server.php_threads | CPU-bound requests can use idle CPU | More schedulable PHP work, stacks, caches and Isekai worlds; CPU oversubscription raises contention/p99. Classic 1–128; admitted Isekai 1–4. |
| server.max_inflight | Bursty clients need bounded queue room | Excess queued work increases tail latency and buffered memory. Reference Isekai requires >= threads × worlds. Explicit legacy isekai table requires equality. Never use queue growth to hide saturation. |
| php.isekai.count | I/O-bound work can overlap more waits | Parser 1–32; actual registered snapshot requires 2–32. All worlds are prewarmed. Explicit table still requires the legacy `php.persistent=true` parser contract; use default 32 for normal Madosho admission until the public sizing interface is cleaned up and qualified. |
| php.isekai.prewarm | Full preparation avoids delay when a world is first used | Registered snapshot requires prewarm equal to count. Lower values are not a supported production optimization. |
| php.isekai.adaptive | Historical prototype only | No promise of dynamic world resizing or automatic shrink. |
| php.restore_verify_interval / step | More complete verification samples can reveal latent corruption sooner | Additional verification has CPU cost. Positive interval, step 0..interval. Default 1 / 1024; step=22 checks 22 within each interval. Zero disables supplementary verification only; mandatory restore remains. Never trade away required isolation. |
| Madosho kage | Identical read-only baseline pages can be shared | Default true in admitted Isekai. Savings vary by app and world count; private heap/state remains. No universal RAM reduction guarantee. |
| Madosho streaming_routes | Explicit SSE/download routes need streaming | Slow clients can occupy streams/Fibers and resources longer; keep ordinary JSON APIs buffered, do not enable by request header. |
| Madosho observer.extra_files | Additional approved configuration affects bootstrap | Expands watched scope and can trigger more generation rebuilds. Observe source, not logs, uploads or unrelated tenants. |
| Native SQL pool sizes | Reusing physical connections reduces connection overhead; enough capacity avoids waiting | Per-process budgets, DB max connections, lease resets and overlapping deployment generations. Oversized pools can saturate DB memory/CPU. Treat MySQL and PG budgets separately but add them for total connection demand. |
| PHP INI / OPcache / JIT | CPU-heavy PHP may benefit from compilation | More memory for compiled code; JIT benefit depends on application. Verify identical INI for comparisons. Don't turn off validation or rely on stale code for benchmarks. |
| HTTP/TLS/static/cache/log settings | Match actual traffic and latency requirements | Buffers, compression and logging consume CPU/memory; do not benchmark cache hits as application execution. Keep auth and resource limits intact. |

RAM must be measured as both RSS and PSS (shared pages are counted differently). Record peak and steady state, including PHP heaps, JIT/OPcache, prewarmed worlds, buffers, native DB pools and generation overlap. 4 × 32 worlds means 128 *contexts*, not 128 cores, not 128 new PHP processes, and not a guarantee of 128 simultaneous runnable requests. A multi-application site can allocate separate owners/process resources for each admitted application. The experimental multiprocess scaling and Blueprint projects are not defaults.

## Practical tuning sequence

1. Set actual CPU and memory limits and choose Classic or Isekai first.
2. Run fixed-duration warm tests with validated neutral bootstrap, cold start and hot reload separately. Never execute a real side-effecting route just to warm the app.
3. Sweep owner threads; keep world count at the qualified default for Isekai. For each setting, record RPS, CPU/response, p95/p99, errors, RSS/PSS and queue saturation.
4. Tune native pool limits with real SQL workloads and realistic DB delay, at identical DB budget. Connection acquisition and queries are different paths. See [database configuration](php-databases.md).
5. Test declared streaming independently, including backpressure and disconnect. Keep standard routes unchanged.
6. Retest isolation, resets, cancellation, multi-app boundaries and reload before accepting a changed default. Compare to the frozen release checkpoint, not just the preceding change.

## Evidence from the checkpoint

See [benchmark methodology and results](benchmarks.md). Results belong to specific tested binaries and runners. A previously measured Reactor+FIFO profile won most delayed SQL workloads with no general claim of lower RAM; its scheduling benefit increases when actual I/O waits allow other worlds to progress. Near-zero added delay is useful diagnostics, not a promised production result.
