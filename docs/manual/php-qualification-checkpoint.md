# PHP and Maseki qualification checkpoint

Engineering evidence, not a published release or public performance comparison. All six PHP versions were built with signed upstream source, GCC PGO, LLVM PGO and ThinLTO. The native qualification includes the canonical archive and manifest, Classic and registered Isekai, real OPcache/JIT, database pools and SQL scheduling.

| PHP | PGO qualification | Package artifact ID |
|---|---|---:|
| 8.1.34 (upstream EOL) | [pass](https://github.com/Tensekai/Tensekai/actions/runs/52123778701) | 17982651973 |
| 8.2.37 | [pass](https://github.com/Tensekai/Tensekai/actions/runs/52123778701) | 17982093968 |
| 8.3.38 | [pass](https://github.com/Tensekai/Tensekai/actions/runs/52123778701) | 17982379207 |
| 8.4.29 | [pass](https://github.com/Tensekai/Tensekai/actions/runs/52123778701) | 17983295022 |
| 8.5.14 (default) | [pass](https://github.com/Tensekai/Tensekai/actions/runs/52117273183) | 17979773399 |
| 8.6.1 | [pass, 8.6 job](https://github.com/Tensekai/Tensekai/actions/runs/52121105892/job/161165946752) | 17981638490 |

The legacy PGO packages are from core `9f8f0d01f364b331cdb41e4504c412b40f5c648a`, 8.5 from `3325bf484734360059bcc214c70df67fdaf92717`, 8.6 from `82719e89f5800bd7af1429c21a457ad21792a9e0`. Legacy OPcache is a matched shared extension, not a system PHP extension; exact ABI, binary hash and authoritative TLS cache are checked. PGO coverage checks the actual linkable archive object rather than the unused PIC object on older libtool releases.

## Adapter coverage

The same Laravel candidate (`0e41681eba3e6a7d5b57975b7fb14c76cb1f13a1`) and Symfony candidate (`848a8b0cb2ef27fcd39c4d67469482360a38351f`) passed native Classic/Isekai lifecycle, alternating request-state canaries, database and JIT checks on compatible PHP minors. PHP 8.1–8.4 [engineering matrix](https://github.com/Tensekai/Tensekai/actions/runs/52117155861), default [PGO matrix](https://github.com/Tensekai/Tensekai/actions/runs/52120289997), and 8.6 [PGO matrix](https://github.com/Tensekai/Tensekai/actions/runs/52124446507). Exact legacy **PGO** adapter matrix [passed, 18/18](https://github.com/Tensekai/Tensekai/actions/runs/52128117502); framework-free Maseki [legacy PGO passed, 4/4](https://github.com/Tensekai/Tensekai/actions/runs/52128117412), [8.5](https://github.com/Tensekai/Tensekai/actions/runs/52120290036), [8.6](https://github.com/Tensekai/Tensekai/actions/runs/52124446543).

| Framework series | Native coverage candidate PHP |
|---|---|
| Laravel 12 | 8.2–8.5 |
| Laravel 13 | 8.3–8.6 |
| Symfony 5.4, 6.4 | 8.1–8.6 |
| Symfony 7.4 | 8.2–8.6 |
| Symfony 8.1, 8.2 | 8.4–8.6 |

Laravel 12 with PHP 8.6 currently fails in upstream Classic session initialization, before adapter use. Laravel 9–11 and Symfony 8.0 were blocked by Composer security advisories; no advisory bypass or claim of support. Coverage applies to the exact resolved versions and dependency locks in CI, not every historic patch. PHP 8.1–8.3 framework-free Isekai multipart is explicitly unsupported; Classic and PHP 8.4+ Isekai upload coverage remains intact.

The consolidated core commit [e1310221](https://github.com/Tensekai/Tensekai/commit/e1310221cb9bfd84c724231c9086a1419feb43e8) passed the [canonical qualification](https://github.com/Tensekai/Tensekai/actions/runs/52128318792) (14/14 jobs) with all three candidate adapters and was promoted to main.

## Matched version comparison

[Exact PHP 8.5.14 PGO package, same runner per framework, three rotated repetitions](https://github.com/Tensekai/Tensekai/actions/runs/52124669013), C32, one PHP thread, median RPS, tested HTTP body on every request, indexed PostgreSQL with 1 ms fixture delay. Zero errors. This diagnostic uses separate framework runners, not a public cross-framework or server comparison.

| Series | NoSQL Classic | NoSQL Isekai | SQL Classic | SQL Isekai |
|---|---:|---:|---:|---:|
| Laravel 12 | 309 | 6053 | 49 | 59 |
| Laravel 13 | 305 | 6876 | 49 | 61 |
| Symfony 5.4 | 1140 | 5536 | 300 | 1683 |
| Symfony 6.4 | 985 | 5031 | 284 | 1608 |
| Symfony 7.4 | 913 | 5016 | 277 | 1578 |
| Symfony 8.1 | 850 | 4683 | 271 | 1595 |
| Symfony 8.2 | 970 | 5448 | 283 | 1631 |

The series retain an Isekai advantage with the same adapter; these results do not establish an adapter-specific regression or justify a fork. The low absolute Laravel SQL throughput in this diagnostic must be investigated separately from version compatibility, rather than advertised as final performance. Full data (PSS, p50/p95/p99, request counts, exact composer locks) in artifacts of the linked run.

## Satellite package with legacy Zend OPcache

The generated package uses schema 3 for PHP 8.1–8.4: its exact native ZTS CLI, runtime, portable defaults, and ABI-matched Zend OPcache shared object are independently hash-pinned. PHP 8.5+ retains schema 2 with built-in OPcache. Kami verifies the protected shared module and native unprivileged CLI; installation does not switch an active satellite. An explicitly staged site migration writes the pinned absolute `zend_extension` path into the protected generated INI, then requires normal approval. No host PHP module is selected. [Live catalog gate](https://github.com/Tensekai/Tensekai/actions/runs/52145007329) verified actual 8.5.14 → 8.4.29 activation, HTTP and CLI OPcache identity, digest rejection, second site unchanged and rollback. Candidate only; the final public runtime packages must be regenerated and qualified.

## Automatic upstream patch qualification across minors

The scheduled upstream inventory reads official stable PHP branches and protects automatic publication with explicit supported-minor policy, release-manager source signature, exact source SHA, existing qualified same-minor public baseline, native PGO and framework/pure lifecycle gates, and same-runner zero-error performance gates. It checks all validated framework series functionally and selects a compatible representative per PHP minor for paired patch measurements. The framework performance gate uses five paired 10-second repetitions, RPS ratio >=0.99 and p99 <=1.10. Both arms share the exact stock Composer lock; legacy OPcache is pinned to its release-manifest hash and JIT enabled. Unknown or newly released patches without a qualified baseline report a deduplicated review marker; known already-qualified but unpublished initial minor candidates do not produce recurring alerts. PHP 8.1 is archival and not automatically published. Other minor baselines will be explicitly pinned only after final release artifacts qualify.

Engineering evidence: [edge lifecycle](https://github.com/Tensekai/Tensekai/actions/runs/52143267024), [stock lock/JIT preflight](https://github.com/Tensekai/Tensekai/actions/runs/52144304310), [orchestration validation](https://github.com/Tensekai/Tensekai/actions/runs/52147852212), [historical same-minor Symfony and latest core comparison](https://github.com/Tensekai/Tensekai/actions/runs/52145668829) (Laravel latest core failed cumulative RPS threshold), [published historical Laravel patch matched gate](https://github.com/Tensekai/Tensekai/actions/runs/52147852155) passed after longer paired measurement (NoSQL -0.62%, SQL +0.95%, zero errors). These are engineering checks, not a new public patch qualification or final core performance claim. The preceding four-repeat Laravel published trial correctly rejected a borderline -1.07% NoSQL result; thresholds were retained, repetitions and window increased to reduce noise. All final new patches must pass the complete workflow, never engineering artifact results alone.
