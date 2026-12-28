# Release candidate benchmark evidence

[Manual index](README.md) · [Tuning](tuning.md)

The following measurements belong to the unified checkpoint package before the startup-only installed CLI lookup correction. They are comparative evidence, not a universal performance guarantee. Each row uses matched runner/workload conditions; do not compare absolute RPS across unrelated hosts. The release package qualification is [CI 51961190056](https://github.com/Tensekai/Tensekai/actions/runs/51961190056). Check its outcome and published release's exact SHA before relying on the build.

- [Final matched comparison jobs](https://github.com/Tensekai/Tensekai/actions/runs/51958136241): comparison jobs completed successfully; separate lifecycle gates included in this run required a retry, so the workflow as a whole is not green.
- [Expanded SQL matrix — 20/20 jobs](https://github.com/Tensekai/Tensekai/actions/runs/51955530998): 160 measurements/cells, zero errors in this matrix, 94 of 96 actual query comparisons at 0.5–5 ms added DB latency won against FrankenPHP Worker. Two 0.5 ms Laravel lookup exceptions remain.
- [Dual native SQL pool isolation and reset](https://github.com/Tensekai/Tensekai/actions/runs/51958598026): same owner and real database sessions, both engines.
- [Reference exact package lifecycle](https://github.com/Tensekai/Tensekai/actions/runs/51955422971): 10/10 green on previous package source.

Representative matched medians, request rates per second; NoSQL means a PHP framework route without SQL, not a NoSQL database engine. PG is PostgreSQL with 5 ms added delay. No cached HTTP response substitution.

| Mode | Framework | Workload | Tensekai RPS | vs Nginx/FPM | vs Apache | vs FrankenPHP |
|---|---|---|---:|---:|---:|---:|
| Classic | Laravel | No SQL | 443.94 | −3.37% | approximately equal | +6.83% |
| Classic | Laravel | PG 5 ms | 93.31 | +53.07% | +52.38% | +54.69% |
| Classic | Symfony | No SQL | 3076.08 | +25.39% | +42.01% | +12.64% |
| Classic | Symfony | PG 5 ms | 336.96 | +214.24% | +217.81% | +224.01% |
| Isekai | Laravel | No SQL | 14952 | — | — | 3.22× Worker |
| Isekai | Symfony | No SQL | 21836 | — | — | 2.27× Worker |
| Isekai | Laravel | PG 5 ms | 764.24 | — | — | 3.10× Worker |
| Isekai | Symfony | PG 5 ms | 783.51 | — | — | 7.17× Worker |

Four repetitions in the matched comparisons, alternating order; inspect run artifacts for latency, CPU, RAM, exact framework/adapter commits, PHP settings and raw rows. Compare Laravel with appropriate Octane integration on the worker competitor. Historical fast probe 22k/36k and subsequent Reactor/FIFO checkpoint are preserved for diagnostic comparisons, not combined with newer machine measurements. The 0 ms added-delay diagnostic rows remain available in artifacts but are not highlighted as representative public benchmarks.

This release candidate does not establish universal superiority or certify all PHP extensions and framework versions. Real deployment verification and independent security review remain separate.
