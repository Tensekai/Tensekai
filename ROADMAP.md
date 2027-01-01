# Tensekai roadmap

Tensekai is one Rust web server and embedded PHP runtime with Classic and opt-in Isekai. Tensekai remains in beta until v1.0.0. The public beta focuses on a clear installation path, supported configurations and reproducible results.

## 2026-12-28 v0.3.0 release status

- [v0.3.0](https://github.com/Tensekai/Tensekai/releases/tag/v0.3.0), default PHP 8.5.14.
- [Distribution revision 2](https://github.com/Tensekai/Tensekai/releases/tag/dist-v0.3.0-r2), signed packages with corrected third-party notices; runtime unchanged.
- Official PHP, Laravel and Symfony Maseki; see their individual compatibility guides.
- [Qualification evidence](https://github.com/Tensekai/Tensekai/actions/runs/52227878526) and [matched benchmarks](docs/benchmark-evidence/2026-12-28/FINAL-MATCHED.md). The Kage+ timing-only exception is [documented](docs/benchmark-evidence/2026-12-28/kage-plus-performance-decision.md).

## Prelaunch review

- Complete the [release security review](docs/manual/release-security-review.md) and maintain private vulnerability reporting.
- Review installation and localized documentation, including the supported PHP lifecycle.
- Verify public site pages and preserve release and benchmark provenance.

## After beta

- Keep supported PHP versions and dependencies current.
- Expand compatibility on qualified platforms and frameworks.
- Refine hot deployment, operational tooling and monitoring.
- Qualify performance changes with matched workloads and preserve isolation and correctness.

Kantei is a separate management panel. Its own release readiness and security review are independent of Tensekai.

Historical release and benchmarking evidence remains available from the [release tags](https://github.com/Tensekai/Tensekai/releases) and the [manual](docs/manual/README.md).
