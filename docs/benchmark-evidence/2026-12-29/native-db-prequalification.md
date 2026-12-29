# Native database pool — internal prequalification evidence

These measurements are not yet release benchmarks. Repeat the agreed comparisons on the exact final, qualified runtime and publish the complete matched evidence. All response validations in these measurements reported zero incorrect responses. NoSQL does not exercise a database connection.

## Classic, standalone PHP, candidate before final integration

Two pinned logical CPUs, four PHP owner threads, C16, eight repeated balanced comparisons per case. The four variants use the same workload and runner for each database. Median RPS, rounded.

| Engine | Injected delay | Direct | Configured | Automatic | Automatic/direct |
|---|---:|---:|---:|---:|---:|
| MySQL | 0 ms | 6305 | 11171 | 11185 | 1.77× |
| MySQL | 5 ms | 157 | 391 | 391 | 2.50× |
| PostgreSQL | 0 ms | 280 | 7272 | 7221 | 25.82× |
| PostgreSQL | 5 ms | 92 | 193 | 193 | 2.09× |

[MySQL Classic](https://github.com/Tensekai/Tensekai/actions/runs/52391483643), [PostgreSQL Classic](https://github.com/Tensekai/Tensekai/actions/runs/52386462544).

## Isekai, registered PHP Maseki, candidate e65f66a

Two pinned logical CPUs, two owners each with 32 Isekai, C64, six balanced permutations, four-second warm-up and 12-second measured interval per trial. Each engine uses its own runner; compare the three modes within each row only. Build provenance and raw latency/PSS/validation records are archived in the CI.

| Engine | Injected delay | Direct | Configured | Automatic | Automatic/direct |
|---|---:|---:|---:|---:|---:|
| MySQL | 0 ms | 2504 | 4213 | 4192 | 1.67× |
| MySQL | 5 ms | 77 | 3419 | 3440 | 44.91× |
| PostgreSQL | 0 ms | 264 | 5939 | 5842 | 22.12× |
| PostgreSQL | 5 ms | 46 | 3073 | 3046 | 66.06× |

[Direct versus native pools CI](https://github.com/Tensekai/Tensekai/actions/runs/52425907452). PostgreSQL 0 ms/C64 automatic was 1.63% below configured in this run; it did not pass the original 1% gate despite outperforming direct. The separate longer confirmation at other borderline conditions passed. Subsequent lock optimizations and final integration must be measured.

The stock direct database path showed zero scheduler wait/suspension events in these trials; eligible native pool paths cooperate with the Isekai scheduler. The pool preserves actual backend identity and permissions, with acknowledged reset before reuse. Throughput gain is workload specific and not an assertion that every PHP request is accelerated by these ratios.

Classic and Isekai tables use different concurrency, so do not compare their absolute RPS across tables. Separate [first connection and warm PDO acquisition timing](https://github.com/Tensekai/Tensekai/actions/runs/52423093867) includes startup, acquisition, query, release and HTTP times; the cold handshake is not excluded from a separate latency measurement.