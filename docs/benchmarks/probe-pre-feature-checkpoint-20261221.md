# Probe-derived ISEKAI pre-feature checkpoint

Source: `b68b25349e93e1c83f4a94c7fe937da0bad2deab`. [Run 50700662144](https://github.com/Tensekai/Tensekai/actions/runs/50700662144) passed all seven jobs. The complete server linked the original C owner into its actual ingress, not a proxy to a second executable. The product and rebuilt control were O2/ThinLTO, **not PGO**; the historic control was the frozen PGO/ThinLTO artifact from run 50618077523. CPU affinity was recorded by the jobs; compare arms only within each job. No response caching. These are checkpoint numbers, not the final release or framework SQL claims.

## Paired framework no-SQL, medians

| Framework | C | Arm | req/s | CPU µs/response | p50 ms | p95 ms | p99 ms |
|---|---:|---|---:|---:|---:|---:|---:|
| laravel | 1 | probe | 3687 | 256.9 | 0.261 | 0.31 | 0.542 |
| laravel | 1 | product | 3475 | 272.8 | 0.276 | 0.332 | 0.597 |
| laravel | 1 | historic | 3985 | 234.2 | 0.24 | 0.29 | 0.578 |
| laravel | 64 | probe | 14702 | 240.7 | 4.334 | 5.57 | 6.674 |
| laravel | 64 | product | 13886 | 255.6 | 4.624 | 6.227 | 7.382 |
| laravel | 64 | historic | 15662 | 223.8 | 4.06 | 5.139 | 6.341 |
| symfony | 1 | probe | 6985 | 128.9 | 0.138 | 0.182 | 0.241 |
| symfony | 1 | product | 6114 | 147.4 | 0.157 | 0.206 | 0.262 |
| symfony | 1 | historic | 7952 | 113.3 | 0.122 | 0.166 | 0.223 |
| symfony | 64 | probe | 33117 | 106.4 | 1.939 | 2.515 | 3.482 |
| symfony | 64 | product | 30694 | 115.5 | 2.085 | 3.024 | 3.794 |
| symfony | 64 | historic | 36714 | 95.4 | 1.747 | 2.226 | 3.143 |

## Plain PHP direct SQL vs Rust pools

All timed responses validated; zero errors. Three paired repetitions; min/max capture dispersion. Pool isolation gates (separate from benchmarks): 4 created, 2,080 reused, 2,084 confirmed resets, zero discards and drained for **each** driver; PostgreSQL also zero saturation. MySQL owner-thread confirmed resets: 2,084. Reuse ratio 99.81%. The no-SQL values differ across independent DB jobs and are not cross-driver controls. They do not imply a PostgreSQL/MySQL engine speed ratio for identical hardware.

| Driver | Route | C | Arm | req/s | min–max | CPU µs/response | p50/p95/p99 ms |
|---|---|---:|---|---:|---|---:|---|
| mysql | `/probe` | 1 | direct | 7623 | 7523–7650 | 119.4 | 0.124/0.153/0.174 |
| mysql | `/probe` | 1 | pool | 7612 | 7579–7655 | 119.8 | 0.123/0.152/0.174 |
| mysql | `/probe` | 64 | direct | 52137 | 51519–53084 | 55.6 | 1.09/2.162/3.037 |
| mysql | `/probe` | 64 | pool | 52026 | 51970–52151 | 55.6 | 1.097/2.185/2.991 |
| mysql | `/__sandbox/pdo` | 1 | direct | 2250 | 2241–2279 | 305.9 | 0.435/0.482/0.507 |
| mysql | `/__sandbox/pdo` | 1 | pool | 3416 | 3392–3438 | 228.4 | 0.285/0.325/0.346 |
| mysql | `/__sandbox/pdo` | 64 | direct | 6282 | 6225–6284 | 291.1 | 10.129/10.837/11.986 |
| mysql | `/__sandbox/pdo` | 64 | pool | 12745 | 12710–12781 | 162.9 | 4.964/5.623/6.158 |
| mysql | `/__sandbox/select-one` | 1 | direct | 1691 | 1681–1734 | 380.4 | 0.571/0.647/0.671 |
| mysql | `/__sandbox/select-one` | 1 | pool | 2303 | 2296–2319 | 325.2 | 0.425/0.482/0.502 |
| mysql | `/__sandbox/select-one` | 64 | direct | 4533 | 4498–4536 | 381.3 | 14.039/14.941/16.477 |
| mysql | `/__sandbox/select-one` | 64 | pool | 7759 | 7759–7768 | 264.2 | 8.165/8.977/9.924 |
| mysql | `/__sandbox/user?id=123` | 1 | direct | 1576 | 1573–1588 | 385.9 | 0.615/0.697/0.719 |
| mysql | `/__sandbox/user?id=123` | 1 | pool | 2048 | 2026–2050 | 338.9 | 0.477/0.54/0.56 |
| mysql | `/__sandbox/user?id=123` | 64 | direct | 4134 | 4125–4142 | 397.4 | 15.402/16.304/17.895 |
| mysql | `/__sandbox/user?id=123` | 64 | pool | 6614 | 6587–6648 | 290.1 | 9.596/10.463/11.358 |
| mysql | `/__sandbox/search?search=user01` | 1 | direct | 1156 | 1148–1173 | 396.9 | 0.843/0.93/0.995 |
| mysql | `/__sandbox/search?search=user01` | 1 | pool | 1390 | 1377–1398 | 353.8 | 0.705/0.771/0.821 |
| mysql | `/__sandbox/search?search=user01` | 64 | direct | 2828 | 2781–2839 | 403.2 | 22.677/24.59/26.24 |
| mysql | `/__sandbox/search?search=user01` | 64 | pool | 3725 | 3697–3726 | 313.0 | 16.932/18.856/20.358 |
| pgsql | `/probe` | 1 | direct | 17862 | 17209–18979 | 53.9 | 0.055/0.09/0.109 |
| pgsql | `/probe` | 1 | pool | 18119 | 18099–18650 | 53.0 | 0.052/0.09/0.11 |
| pgsql | `/probe` | 64 | direct | 101712 | 95872–101933 | 30.2 | 0.58/1.092/1.601 |
| pgsql | `/probe` | 64 | pool | 101632 | 100499–102311 | 30.3 | 0.581/1.081/1.566 |
| pgsql | `/__sandbox/pdo` | 1 | direct | 224 | 224–226 | 3259.7 | 4.441/4.525/4.582 |
| pgsql | `/__sandbox/pdo` | 1 | pool | 9535 | 9480–9959 | 82.1 | 0.104/0.143/0.164 |
| pgsql | `/__sandbox/pdo` | 64 | direct | 292 | 292–293 | 10245.6 | 218.261/224.901/228.511 |
| pgsql | `/__sandbox/pdo` | 64 | pool | 48593 | 48139–49181 | 53.8 | 1.297/1.673/2.025 |
| pgsql | `/__sandbox/select-one` | 1 | direct | 214 | 213–215 | 3314.7 | 4.662/4.739/4.831 |
| pgsql | `/__sandbox/select-one` | 1 | pool | 5166 | 5114–5215 | 125.0 | 0.195/0.273/0.301 |
| pgsql | `/__sandbox/select-one` | 64 | direct | 290 | 289–291 | 9889.9 | 219.677/229.051/232.15 |
| pgsql | `/__sandbox/select-one` | 64 | pool | 24313 | 24291–24656 | 91.4 | 2.597/2.914/3.091 |
| pgsql | `/__sandbox/user?id=123` | 1 | direct | 204 | 202–204 | 3336.6 | 4.897/4.973/5.122 |
| pgsql | `/__sandbox/user?id=123` | 1 | pool | 4380 | 4317–4564 | 138.1 | 0.221/0.314/0.366 |
| pgsql | `/__sandbox/user?id=123` | 64 | direct | 287 | 283–287 | 9521.2 | 222.388/230.705/234.075 |
| pgsql | `/__sandbox/user?id=123` | 64 | pool | 17039 | 17004–17166 | 112.4 | 3.732/4.03/4.204 |
| pgsql | `/__sandbox/search?search=user01` | 1 | direct | 195 | 194–195 | 3350.5 | 5.125/5.207/5.338 |
| pgsql | `/__sandbox/search?search=user01` | 1 | pool | 2916 | 2881–2939 | 150.8 | 0.334/0.422/0.495 |
| pgsql | `/__sandbox/search?search=user01` | 64 | direct | 281 | 279–283 | 9617.0 | 226.616/235.366/238.741 |
| pgsql | `/__sandbox/search?search=user01` | 64 | pool | 9239 | 9231–9268 | 129.7 | 6.893/7.377/7.694 |

## Interpretation

- The original engine inside the gateway is functional: verified K128 isolation, framework identities, JIT, confirmed native pool reset, drain. At C64, the O2 product is within 5.6% of the rebuilt probe for Laravel and 7.3% for Symfony. The remaining PGO delta is not a demonstrated ingress cost.
- Pooling improves SQL workloads and preserves the no-SQL sentinel in the matched jobs. PG direct connection establishment is particularly costly in this fixture; the result does not show that the pooled MySQL implementation is inherently defective or that PG is intrinsically faster across hosts.
- The historical 22,217 Laravel no-SQL number is not reproduced on the runner of this checkpoint even by the exact historic artifact. Retain the frozen reference and compare on the same machine.
- Generic request contract, managed site/transport activation, cooperative waits, generation replacement and full release qualification remain independently gated before main/default promotion.

## PGO checkpoint (before combined features)

[CI 50703564905](https://github.com/Tensekai/Tensekai/actions/runs/50703564905), source `e34ad19f4d4dd9c6aefeb66ee88d225cbb2e5249`: all nine downstream gates green. Actual product PHP + Rust PGO, ThinLTO; Laravel held out from training. Same-run median, C64:

| Framework | O2 product RPS | PGO product RPS | Frozen historical RPS | Product CPU µs/response | Product p50/p95/p99 ms |
|---|---:|---:|---:|---:|---|
| Laravel | 21220.47 | 22524.82 | 23683.45 | 160.53 | 2.816/3.289/4.323 |
| Symfony | 31561.84 | 36661.20 | 38458.64 | 95.35 | 1.737/2.622/3.290 |

The historical independently reported 22,217 Laravel RPS remains the reference, not the historical artifact's slower measurement on the O2 checkpoint runner. The remaining same-run difference belongs to the measured configurations as a whole, not necessarily ingress alone. The combined feature candidate must compare against this PGO product, not the slower O2 build.
