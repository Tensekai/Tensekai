# Canonical Tensekai core qualification

Owner decision (2026-12-19): maintain one canonical default branch (`main`) for the shared Tensekai core, not separate permanent performance branches or adapter-specific recipes. Classic remains the standard request lifecycle for applications without a qualified ISEKAI adapter. ISEKAI must use the validated persistent bootstrap, Fixed32, K128 differential UFFD rearm, native connection pools where configured, native scheduler-owned I/O readiness, and one Rust ThinLTO / Rust and PHP PGO artifact by default where supported. Fixed32 is the number of contexts per owner; K128 is the epoch rearm interval, not the number of Fibers.

Qualification before default activation:
1. Real HTTP K128 restore, Zend/TSRM and arena integrity, complete mandatory cleanup, cancellation and no cross-owner leakage.
2. Build the combined patched SDK and PGO/ThinLTO runtime once. Qualify the exact SHA-verified binary with independent parallel isolation, MySQL (including readiness/cancellation), PostgreSQL, dual pools, Laravel and Symfony gates, and Classic holdout. No response cache or skipped lifecycle allowed.
3. Validate automatic activation with supported application topology and production build paths; unsupported third-party blocking I/O is not magically nonblocking. PostgreSQL, Redis and future drivers must explicitly participate in native readiness; never claim support before driver qualification.
4. Promote only a tested, safe candidate. Preserve main's history and branding, then delete fully absorbed experimental branches only after checking their tip ancestry and unique work. Divergent branches require review, not blind deletion. Maintain the security acceptance gate in [the preserved owner decision](../ROADMAP.md).

Evidence: [previous consolidated artifact](https://github.com/Tensekai/Tensekai/actions/runs/50317208815), [MySQL readiness proof](https://github.com/Tensekai/Tensekai/actions/runs/50318796524), [K128 candidate](https://github.com/Tensekai/Tensekai/actions/runs/50321050327). These refer to distinct revisions, not a combined production-ready artifact. The combined pipeline is gated on the actual HTTP K128 test.


See the [current release checkpoint](../ROADMAP.md#current-release-checkpoint--2026-12-19) for the Classic and PostgreSQL candidates, independent test evidence, combined-revision promotion gate and next deployment macroarea.
