# Stable v0.3.0 benchmark evidence and methodology

[Manual index](README.md) · [Tuning](tuning.md) · [Complete primary results](../benchmark-evidence/2026-12-28/FINAL-MATCHED.md)

The stable release uses core `94bfb2e3c7aabfb1c1f5734f1cc2419aa1bdbd44` and PHP 8.5.14. [Primary CI 52237442682](https://github.com/Tensekai/Tensekai/actions/runs/52237442682) passed 36 jobs, of which 24 are primary comparison jobs; other jobs test gates or paired modes. Compare only within the same job, path, concurrency and framework fixture.

- 14 of 14 Classic rows had the highest median RPS among the named competitors. There are two no-database rows; all 12 SQL rows add 5 ms of artificial database response latency. Comparator errors are retained.
- 48 of 50 Isekai rows had a higher median RPS than FrankenPHP Worker. The two exceptions are Laravel/MySQL read and search at +0.5 ms. This describes median throughput, not reliability or universal superiority.
- Isekai PSS is higher than FrankenPHP Worker in all 50 primary rows (approximately 2.81–3.39×); choose a configuration based on memory, latency and real workload, not RPS alone. PSS is proportional resident memory at measurement end, not peak system RAM.
- C64, four counterbalanced repetitions, two pinned service CPUs, separate load and database CPUs; 3 s warmup and 10 s measured windows plus completion. Native Tensekai and host-network competitor containers; ordinary warm framework integration for each supported persistent server. Added DB delay is not absolute latency. NoSQL here means no database access.
- [Supplemental CI 52241407212](https://github.com/Tensekai/Tensekai/actions/runs/52241407212): three matched Laravel jobs contain seven RoadRunner workloads. Two additional jobs examine Cairo database session reset. These have distinct lifecycle/isolation contracts; do not infer security equivalence or rank unrelated jobs. [Selected published RoadRunner results](../benchmark-evidence/2026-12-28/run-52241407212-roadrunner.json). [Complete supplemental appendix](../benchmark-evidence/2026-12-28/SUPPLEMENTAL.md) includes all 46 measured medians with source jobs and original RPS samples.
- [Kage+ performance decision](../benchmark-evidence/2026-12-28/kage-plus-performance-decision.md): memory savings relative to the internal reference at 128 Isekai, not competitors. Two individual timing blocks missed the strict criterion; exact performance-only exception documented; no security exception.

[Primary machine-readable data](../benchmark-evidence/2026-12-28/run-52237442682.json). RPS counts successful responses; p95 and p99 include failures; CPU time per response and PSS are measured separately. Zero errors observed in the qualified Tensekai tests is not independent security certification.

The [earlier unified candidate](../benchmark-evidence/2026-12-28/historical-unified-candidate.md) is historical, measured with different source/configuration, and must not be combined with v0.3.0 results.
