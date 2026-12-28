# Frozen release benchmark evidence (exact candidate)

Core `94bfb2e3c7aabfb1c1f5734f1cc2419aa1bdbd44`, PHP 8.5.14. [CI 52237442682](https://github.com/Tensekai/Tensekai/actions/runs/52237442682): 36/36 jobs successful; four counterbalanced repetitions, C64, two CPUs pinned to server (load CPU 2; database CPU 3), direct native loopback HTTP; each attempted response validated. RPS is successful-response throughput; latency includes failed attempts. NoSQL means no database access; delays are additional test latency, not absolute database latency. These are matched measurements per job; **do not compare absolute RPS between unrelated jobs**. All primary matrix rows, including losses, are listed with the distinct service configurations. Kage+ is enabled on the frozen binary with the documented, owner-approved performance-only exception; no security exception. Raw summaries and job identifiers in [run-52237442682.json](run-52237442682.json).

Classic: 14/14 wins. Isekai: 48/50 wins. Tensekai validated 5,649,115 measured requests in the primary matrix, zero errors (including warmup). Additional Classic/Isekai paired adapter and PHP jobs validated 4,572,349 requests with zero errors. Comparator failures and warmup failures retained in raw evidence. 🟢 highest RPS, 🔴 not highest; ⚠ comparator had failed requests/warmup errors. Rounded RPS; classification uses unrounded numbers.

## Classic

| Framework | Workload | Added DB latency | tensekai | nginx-fpm | apache-fpm | franken-classic |
|---|---|---|---:|---:|---:|---:|
| laravel | mysql Read user | 5 ms | 🟢 159 | 98 | 95 | 99 |
| laravel | mysql Search | 5 ms | 🟢 160 | 96 | 98 | 97 |
| laravel | mysql CRUD | 5 ms | 🟢 59 | 48 | 48 ⚠ | 48 |
| laravel | No SQL | — | 🟢 362 | 355 | 342 | 307 |
| laravel | postgres Read user | 5 ms | 🟢 98 | 65 | 64 | 64 |
| laravel | postgres Search | 5 ms | 🟢 98 | 65 | 64 | 63 |
| laravel | postgres CRUD | 5 ms | 🟢 40 | 33 | 33 ⚠ | 33 |
| symfony | mysql Read user | 5 ms | 🟢 343 | 146 | 145 | 144 |
| symfony | mysql Search | 5 ms | 🟢 336 | 145 | 143 | 142 |
| symfony | mysql CRUD | 5 ms | 🟢 74 | 57 | 57 ⚠ | 57 |
| symfony | No SQL | — | 🟢 3,028 | 2,629 | 2,286 | 2,713 |
| symfony | postgres Read user | 5 ms | 🟢 339 | 113 | 114 | 112 |
| symfony | postgres Search | 5 ms | 🟢 333 | 112 | 113 | 112 |
| symfony | postgres CRUD | 5 ms | 🟢 104 | 65 | 64 | 63 |

## Isekai

| Framework | Workload | Added DB latency | tensekai | franken-worker |
|---|---|---|---:|---:|
| laravel | mysql Read user | 0.5 ms | 🔴 1,567 | 2,150 |
| laravel | mysql Search | 0.5 ms | 🔴 2,060 | 2,127 |
| laravel | mysql CRUD | 0.5 ms | 🟢 1,337 | 566 |
| laravel | mysql Read user | 1 ms | 🟢 1,483 | 1,429 |
| laravel | mysql Search | 1 ms | 🟢 1,925 | 1,405 |
| laravel | mysql CRUD | 1 ms | 🟢 1,206 | 306 |
| laravel | mysql Read user | 2 ms | 🟢 1,344 | 842 |
| laravel | mysql Search | 2 ms | 🟢 1,746 | 830 |
| laravel | mysql CRUD | 2 ms | 🟢 1,088 | 177 |
| laravel | mysql Read user | 5 ms | 🟢 1,427 | 366 |
| laravel | mysql Search | 5 ms | 🟢 1,774 | 365 |
| laravel | mysql CRUD | 5 ms | 🟢 849 | 75 |
| laravel | No SQL | — | 🟢 9,767 | 3,454 |
| laravel | postgres Read user | 0.5 ms | 🟢 1,826 | 1,586 |
| laravel | postgres Search | 0.5 ms | 🟢 2,307 | 1,497 |
| laravel | postgres CRUD | 0.5 ms | 🟢 1,413 | 448 |
| laravel | postgres Read user | 1 ms | 🟢 1,266 | 1,016 |
| laravel | postgres Search | 1 ms | 🟢 1,657 | 982 |
| laravel | postgres CRUD | 1 ms | 🟢 863 | 159 |
| laravel | postgres Read user | 2 ms | 🟢 1,037 | 565 |
| laravel | postgres Search | 2 ms | 🟢 1,348 | 554 |
| laravel | postgres CRUD | 2 ms | 🟢 867 | 130 |
| laravel | postgres Read user | 5 ms | 🟢 1,484 | 249 |
| laravel | postgres Search | 5 ms | 🟢 1,567 | 248 |
| laravel | postgres CRUD | 5 ms | 🟢 671 | 55 |
| symfony | mysql Read user | 0.5 ms | 🟢 4,142 | 1,240 |
| symfony | mysql Search | 0.5 ms | 🟢 3,711 | 1,177 |
| symfony | mysql CRUD | 0.5 ms | 🟢 1,880 | 488 |
| symfony | mysql Read user | 1 ms | 🟢 2,703 | 695 |
| symfony | mysql Search | 1 ms | 🟢 2,536 | 680 |
| symfony | mysql CRUD | 1 ms | 🟢 1,139 | 199 |
| symfony | mysql Read user | 2 ms | 🟢 4,211 | 374 |
| symfony | mysql Search | 2 ms | 🟢 3,694 | 370 |
| symfony | mysql CRUD | 2 ms | 🟢 1,773 | 145 |
| symfony | mysql Read user | 5 ms | 🟢 3,166 | 154 |
| symfony | mysql Search | 5 ms | 🟢 2,899 | 151 |
| symfony | mysql CRUD | 5 ms | 🟢 1,069 | 59 |
| symfony | No SQL | — | 🟢 26,966 | 10,601 |
| symfony | postgres Read user | 0.5 ms | 🟢 2,524 | 175 |
| symfony | postgres Search | 0.5 ms | 🟢 2,364 | 157 |
| symfony | postgres CRUD | 0.5 ms | 🟢 1,477 | 145 |
| symfony | postgres Read user | 1 ms | 🟢 2,588 | 194 |
| symfony | postgres Search | 1 ms | 🟢 2,475 | 175 |
| symfony | postgres CRUD | 1 ms | 🟢 1,682 | 153 |
| symfony | postgres Read user | 2 ms | 🟢 4,591 | 210 |
| symfony | postgres Search | 2 ms | 🟢 4,311 | 197 |
| symfony | postgres CRUD | 2 ms | 🟢 2,980 | 129 |
| symfony | postgres Read user | 5 ms | 🟢 3,031 | 113 |
| symfony | postgres Search | 5 ms | 🟢 2,887 | 113 |
| symfony | postgres CRUD | 5 ms | 🟢 1,606 | 64 |

## Official Maseki adapter: paired on the same runtime

| Framework | Workload | Classic RPS | Isekai RPS | Speedup | Classic PSS MiB | Isekai PSS MiB |
|---|---|---:|---:|---:|---:|---:|
| laravel | mysql +5 ms Read user | 146 | 1,088 | 7.44× | 79.3 | 492.4 |
| laravel | mysql +5 ms Search | 148 | 1,457 | 9.83× | 79.8 | 497.2 |
| laravel | mysql +5 ms CRUD | 57 | 800 | 14.12× | 80.1 | 499.9 |
| laravel | No SQL | 405 | 8,046 | 19.84× | 75.0 | 467.0 |
| laravel | postgres +5 ms Read user | 92 | 1,346 | 14.69× | 79.8 | 503.9 |
| laravel | postgres +5 ms Search | 93 | 1,473 | 15.87× | 80.1 | 505.7 |
| laravel | postgres +5 ms CRUD | 40 | 649 | 16.14× | 80.3 | 506.5 |
| symfony | mysql +5 ms Read user | 349 | 2,725 | 7.81× | 60.0 | 342.6 |
| symfony | mysql +5 ms Search | 342 | 2,521 | 7.37× | 60.2 | 345.3 |
| symfony | mysql +5 ms CRUD | 74 | 1,018 | 13.85× | 60.5 | 346.9 |
| symfony | No SQL | 1,531 | 9,788 | 6.39× | 58.0 | 329.1 |
| symfony | postgres +5 ms Read user | 363 | 3,094 | 8.52× | 60.4 | 341.6 |
| symfony | postgres +5 ms Search | 359 | 2,975 | 8.28× | 60.8 | 343.6 |
| symfony | postgres +5 ms CRUD | 109 | 1,708 | 15.65× | 60.9 | 344.2 |

## Pure PHP: paired on the same runtime

| Workload | Classic RPS | Isekai RPS | Speedup |
|---|---:|---:|---:|
| mysql5  | 387 | 3,686 | 9.52× |
| nosql  | 29,237 | 28,446 | 0.97× |
| pg5 /sql | 194 | 3,088 | 15.90× |
| pg5 /repeat | 129 | 2,073 | 16.04× |

The additional runtime comparisons completed in [CI 52241407212](https://github.com/Tensekai/Tensekai/actions/runs/52241407212); they ran on separate matched jobs. The README lists the RoadRunner subset separately. Other configurations are outside the named leaderboard; this evidence does not establish universal superiority. The old high-throughput probe and this matrix use different runner/workload profiles; neither is substituted for the other.

[Supplemental RoadRunner comparison numeric summaries](run-52241407212-roadrunner.json).
