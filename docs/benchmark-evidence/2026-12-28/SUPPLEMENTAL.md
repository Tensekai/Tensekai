# Supplemental v0.3.0 runs — complete evidence, not a leaderboard

[CI 52241407212](https://github.com/Tensekai/Tensekai/actions/runs/52241407212), exact core 94bfb2e3c7aabfb1c1f5734f1cc2419aa1bdbd44. Five jobs, 46 server/path medians, four repetitions each (184 samples). Three jobs include RoadRunner; two separate jobs measure Cairo database-session reset. Unlike the primary table, these are supplementary diagnostics of distinct lifecycle and reset contracts. They do not establish equal functionality or security. The public headline is a selection of primary matched comparisons; these measurements are preserved for transparency. No comparisons between separate jobs.

## none; job 161551493607

[Source job](https://github.com/Tensekai/Tensekai/actions/runs/52241407212/job/161551493607) · 0 ms artificial added DB delay · C64 · service CPUs 0,1 · 4 repetitions.

Direct loopback HTTP, official warm framework integrations, stock in-memory routes for all arms; distinct isolation contracts

| Server | Path | Median RPS | p95 ms | p99 ms | PSS MiB | CPU µs/response | Errors |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| tensekai | `/probe?bench=1` | 16480.68 | 4.19 | 4.85 | 469.79 | 121.31 | 0 |
| franken-worker | `/probe?bench=1` | 5078.53 | 19.87 | 23.73 | 149.13 | 389.04 | 0 |
| cairo-fibers | `/probe?bench=1` | 15703.02 | 7.96 | 10.20 | 210.30 | 126.95 | 0 |
| roadrunner | `/probe?bench=1` | 2604.58 | 27.64 | 30.19 | 372.65 | 763.42 | 0 |

## mysql; job 161551493611

[Source job](https://github.com/Tensekai/Tensekai/actions/runs/52241407212/job/161551493611) · 5 ms artificial added DB delay · C64 · service CPUs 0,1 · 4 repetitions.

Direct loopback HTTP, official warm framework integrations, stock in-memory routes for all arms; distinct isolation contracts

| Server | Path | Median RPS | p95 ms | p99 ms | PSS MiB | CPU µs/response | Errors |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| tensekai | `/db/user` | 1589.61 | 48.85 | 53.30 | 506.85 | 1251.44 | 0 |
| tensekai | `/db/search` | 1888.28 | 40.61 | 44.58 | 508.69 | 998.61 | 0 |
| tensekai | `/db/crud` | 874.17 | 77.70 | 81.13 | 509.52 | 1540.43 | 0 |
| franken-worker | `/db/user` | 365.49 | 178.67 | 180.84 | 154.52 | 887.00 | 0 |
| franken-worker | `/db/search` | 361.78 | 180.39 | 182.63 | 154.51 | 897.25 | 0 |
| franken-worker | `/db/crud` | 75.63 | 849.96 | 851.15 | 154.60 | 1545.89 | 0 |
| cairo-fibers | `/db/user` | 3998.10 | 21.29 | 23.91 | 222.70 | 487.45 | 0 |
| cairo-fibers | `/db/search` | 4624.64 | 16.39 | 18.15 | 222.90 | 395.87 | 0 |
| cairo-fibers | `/db/crud` | 1185.68 | 55.65 | 59.00 | 223.29 | 854.88 | 0 |
| roadrunner | `/db/user` | 356.12 | 182.01 | 182.91 | 385.79 | 1078.13 | 0 |
| roadrunner | `/db/search` | 353.71 | 183.61 | 185.09 | 387.28 | 1056.68 | 0 |
| roadrunner | `/db/crud` | 75.02 | 856.61 | 858.76 | 387.39 | 2215.17 | 0 |

## postgres; job 161551493345

[Source job](https://github.com/Tensekai/Tensekai/actions/runs/52241407212/job/161551493345) · 5 ms artificial added DB delay · C64 · service CPUs 0,1 · 4 repetitions.

Direct loopback HTTP, official warm framework integrations, stock in-memory routes for all arms; distinct isolation contracts

| Server | Path | Median RPS | p95 ms | p99 ms | PSS MiB | CPU µs/response | Errors |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| tensekai | `/db/user` | 1255.37 | 61.24 | 72.39 | 507.51 | 1554.36 | 0 |
| tensekai | `/db/search` | 1429.56 | 51.32 | 58.95 | 508.97 | 1246.21 | 0 |
| tensekai | `/db/crud` | 641.47 | 106.11 | 115.51 | 509.26 | 1832.00 | 0 |
| franken-worker | `/db/user` | 238.27 | 276.73 | 281.95 | 150.54 | 1295.38 | 0 |
| franken-worker | `/db/search` | 234.75 | 277.47 | 284.35 | 151.39 | 1315.17 | 0 |
| franken-worker | `/db/crud` | 54.12 | 1187.47 | 1189.03 | 151.42 | 1759.45 | 0 |
| cairo-fibers | `/db/user` | 4222.38 | 23.98 | 28.41 | 220.02 | 472.80 | 0 |
| cairo-fibers | `/db/search` | 4424.77 | 19.35 | 25.05 | 220.57 | 401.31 | 0 |
| cairo-fibers | `/db/crud` | 1885.25 | 36.93 | 43.30 | 221.08 | 616.29 | 0 |
| roadrunner | `/db/user` | 229.69 | 285.08 | 292.44 | 382.07 | 2229.81 | 0 |
| roadrunner | `/db/search` | 227.64 | 288.38 | 299.49 | 383.45 | 2148.04 | 0 |
| roadrunner | `/db/crud` | 53.42 | 1205.07 | 1206.90 | 383.58 | 3113.46 | 0 |

## mysql; job 161551493622

[Source job](https://github.com/Tensekai/Tensekai/actions/runs/52241407212/job/161551493622) · 5 ms artificial added DB delay · C64 · service CPUs 0,1 · 4 repetitions.

Direct loopback HTTP, stock warm routes; Cairo pool max 16 per owner with default reset off and explicit full reset on; DB statement evidence; distinct runtime isolation contracts

| Server | Path | Median RPS | p95 ms | p99 ms | PSS MiB | CPU µs/response | Errors |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| tensekai | `/db/user` | 1368.81 | 53.74 | 58.06 | 499.97 | 1459.05 | 0 |
| tensekai | `/db/search` | 1728.01 | 44.23 | 48.53 | 504.98 | 1153.86 | 0 |
| tensekai | `/db/crud` | 829.85 | 86.62 | 109.24 | 506.64 | 1802.43 | 0 |
| cairo-fibers | `/db/user` | 3785.59 | 22.52 | 25.99 | 221.28 | 525.28 | 0 |
| cairo-fibers | `/db/search` | 4886.53 | 15.31 | 17.18 | 221.56 | 388.16 | 0 |
| cairo-fibers | `/db/crud` | 1155.77 | 60.19 | 86.31 | 221.90 | 777.44 | 0 |
| cairo-reset | `/db/user` | 1527.30 | 46.36 | 51.62 | 245.90 | 1076.61 | 0 |
| cairo-reset | `/db/search` | 1602.92 | 43.24 | 49.78 | 247.09 | 911.55 | 0 |
| cairo-reset | `/db/crud` | 766.48 | 90.94 | 109.57 | 248.26 | 1277.15 | 0 |

## postgres; job 161551493678

[Source job](https://github.com/Tensekai/Tensekai/actions/runs/52241407212/job/161551493678) · 5 ms artificial added DB delay · C64 · service CPUs 0,1 · 4 repetitions.

Direct loopback HTTP, stock warm routes; Cairo pool max 16 per owner with default reset off and explicit full reset on; DB statement evidence; distinct runtime isolation contracts

| Server | Path | Median RPS | p95 ms | p99 ms | PSS MiB | CPU µs/response | Errors |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| tensekai | `/db/user` | 1020.03 | 73.98 | 79.97 | 504.80 | 1947.16 | 0 |
| tensekai | `/db/search` | 1282.40 | 57.96 | 62.52 | 506.74 | 1511.65 | 0 |
| tensekai | `/db/crud` | 617.65 | 109.72 | 114.76 | 507.35 | 2270.16 | 0 |
| cairo-fibers | `/db/user` | 2739.65 | 36.01 | 38.76 | 218.79 | 729.42 | 0 |
| cairo-fibers | `/db/search` | 3253.57 | 29.58 | 38.95 | 219.55 | 581.88 | 0 |
| cairo-fibers | `/db/crud` | 1710.86 | 40.97 | 45.34 | 219.88 | 1020.82 | 0 |
| cairo-reset | `/db/user` | 2397.92 | 33.04 | 36.77 | 220.17 | 833.25 | 0 |
| cairo-reset | `/db/search` | 2546.02 | 30.04 | 33.46 | 221.35 | 717.12 | 0 |
| cairo-reset | `/db/crud` | 1345.36 | 51.92 | 56.26 | 221.88 | 1031.47 | 0 |


[Full machine-readable summaries and original RPS samples](run-52241407212-complete.json). The original CI logs provide database evidence and detailed samples.
