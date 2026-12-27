# Release candidate qualification record (not a released version)

This staging record preserves the exact tested runtime identities. It is not a publication, a security guarantee, or a performance approval. The final benchmark is intentionally not yet run.

| Gate | Evidence |
|---|---|
| Core candidate | [2fcd05b](https://github.com/Tensekai/Tensekai/commit/2fcd05b1de87e299173bec9b34ba3757cde6d05a), [final qualification](https://github.com/Tensekai/Tensekai/actions/runs/52159839758) |
| Ubuntu PHP 8.1–8.6, PHP 8.5 default | All six optimized binaries and runtime/DB smoke gates, compatible framework matrix, Docker images, Debian package and protected operational gates pass |
| Dependency inventory | [Exact six binary inventories](https://github.com/Tensekai/Tensekai/actions/runs/52163078496); RustSec and support inventory in primary run. An inventory does not assert absence of vulnerabilities in every deployment |
| AppImage | [Exact original artifact retry](https://github.com/Tensekai/Tensekai/actions/runs/52163210215) passed. A build-only variable had leaked into runtime; the strict runtime correctly rejected it. Package bytes unchanged |
| Fedora/Arch native PGO | [Native exact build](https://github.com/Tensekai/Tensekai/actions/runs/52164905801), source e8419fb91df9864d878141e4b7acb194408b8356; the runtime-source inputs are identical to the core candidate, build-environment sources differ. Signed local repository tests pass |
| Native direct transactions | [Exact artifact retry](https://github.com/Tensekai/Tensekai/actions/runs/52168517228) passed with the fixture-only expectation variable corrected; no binary/package rebuild |
| Kage+ Symfony / 128 worlds | Primary release matched and wide job passed |
| Kage+ Laravel | Primary block and one replication failed the strict cumulative 1% RPS gate; [replication report](https://github.com/Tensekai/Tensekai/actions/runs/52165003393) retained all 15 matched pairs. Pooled NoSQL RPS −1.019%, p99 −1.234%, PSS −41.46%; SQL RPS −0.069%. Default selection pending product decision. Do not classify the performance gate as passed |
| Final benchmark | Pending the Kage+ decision and exact gate verification. No public comparative performance claim yet |

Release archives keep the original manifest source SHA and content hashes. Subsequent build-only or test-only source corrections are recorded independently, not substituted for the archive's original provenance. No package repository is publicly registered or signed with a production key by these disposable CI runs. The user controls publication and signing-key arrangements.
