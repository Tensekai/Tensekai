# Tensekai roadmap

The product is one Tensekai executable with Classic and Isekai. This document
tracks current engineering and release work. The full research and experiment
history is preserved in the immutable [v0.3.0-rc.1 checkpoint](https://github.com/Tensekai/Tensekai/tree/v0.3.0-rc.1)
and its [historical roadmap](https://github.com/Tensekai/Tensekai/blob/v0.3.0-rc.1/ROADMAP.md).
Historical configurations are evidence, not instructions for a current installation.

## 2026-12-28 v0.3.0 release status

- **Complete:** exact unified runtime frozen at `94bfb2e3c7aabfb1c1f5734f1cc2419aa1bdbd44`; PHP 8.1–8.6, all official Maseki, isolation, native TLS ingress, signed candidate package installation/updates and all other functional/security gates verified in [qualification](https://github.com/Tensekai/Tensekai/actions/runs/52227878526). Kage+ default approved with a precisely scoped [performance-only exception](docs/benchmark-evidence/2026-12-28/kage-plus-performance-decision.md), not a safety exception.
- **Complete:** [primary final benchmark](https://github.com/Tensekai/Tensekai/actions/runs/52237442682) 36/36 jobs and [supplemental comparison](https://github.com/Tensekai/Tensekai/actions/runs/52241407212) 5/5 jobs; [exact primary evidence](docs/benchmark-evidence/2026-12-28/FINAL-MATCHED.md). No additional exploratory optimization is needed for this candidate.
- **Complete:** signed v0.3.0 APT snapshots for Ubuntu 24.04 (noble) and 26.04 (resolute), [publication CI](https://github.com/Tensekai/Tensekai/actions/runs/52264076662), exact package installed via APT and native HTTPS working on the project server. [Install and first configuration](docs/manual/installer.md).
- **Complete:** six qualified Docker images uploaded to GHCR ([publication CI](https://github.com/Tensekai/Tensekai/actions/runs/52264082146)); [Docker/Compose documentation](docs/manual/docker-candidate.md) and a runnable local example. All 14 tags and aliases were mirrored to [Docker Hub](https://hub.docker.com/r/tensekai/tensekai) with matching manifest digests and verified anonymous access ([mirror CI](https://github.com/Tensekai/Tensekai/actions/runs/52299825562)).
- **Complete:** [Stable GitHub Release v0.3.0](https://github.com/Tensekai/Tensekai/releases/tag/v0.3.0) published with 24 assets, 22 signed payload checksums verified against GitHub asset digests, and anonymous download checks for the native packages and archive. The immutable tag preserves the qualified runtime.
- **Complete:** public Composer v0.3.0 packages for [PHP](https://packagist.org/packages/tensekai/adapter-php), [Laravel](https://packagist.org/packages/tensekai/adapter-laravel), and [Symfony](https://packagist.org/packages/tensekai/adapter-symfony). Exact source references and sole dev-main branch verified. [Public Composer install smoke](https://github.com/Tensekai/Tensekai/actions/runs/52297080185) passed 3/3. Maintainer refreshes the registry manually after new qualified tags.
- **Remaining:** prelaunch review below; official distribution archive registrations if pursued; localized EN/IT/JA site launch and communications. API Platform investigation is archived, not an active release requirement. Kantei follows Tensekai.

The longer checklist below records engineering requirements and historical checkpoint status; the summary above is the latest state.

## Prelaunch review

- Published artifact notice inventory verified missing separate historical Zend notices: [erratum](docs/THIRD-PARTY-NOTICES.md), corrected packaging and separately versioned distribution still under qualification. Preserve signed v0.3.0 bytes.
- Complete fresh project admission checks for public Maseki packages; a 200 response is not an activation signal. Laravel 13 passed the standalone project test; Laravel 12 and Symfony require further investigation; retain Classic for unqualified combinations.
- Resolve localized documentation, complete privacy/browser checks and release maintenance documents before public promotion.
- [Primary benchmark evidence](docs/benchmark-evidence/2026-12-28/FINAL-MATCHED.md) and [complete supplemental appendix](docs/benchmark-evidence/2026-12-28/SUPPLEMENTAL.md); keep different jobs and lifecycle contracts separate.

The subsequent milestone sections retain historical planning context and are not the current release-status checklist.

## Release checkpoint — complete

- [v0.3.0-rc.1](https://github.com/Tensekai/Tensekai/releases/tag/v0.3.0-rc.1):
  frozen unified performance and correctness checkpoint, commit
  `55c5f96b51b3cbf78bc067a320d4bed2f00d0d55`.
- Classic and Isekai in one runtime. Tensei's mandatory world restoration,
  bounded supplementary verification (default 1 of 1024, configurable),
  prewarmed Fiber worlds, Reactor/FIFO database scheduling, explicit streaming
  admission and hot-deploy generation boundaries.
- Keep the approved unchanged checkpoint available as a reversible reference.
  Never market an experimental checkpoint as production-proven.

## Current release consolidation — in progress

- One canonical Tensekai namespace for public binary, package, service,
  configuration paths, environment variables and native ABI. Old private
  filenames remain denied; that is a security restriction, not compatibility.
- Official Composer packages only: [Laravel](https://github.com/Tensekai/adapter-laravel),
  [Symfony](https://github.com/Tensekai/adapter-symfony), and
  [framework-free PHP](https://github.com/Tensekai/adapter-php). Do not ship
  duplicate framework adapters from core.
- Framework-free Maseki package has its own qualified main. Actual registered
  core integration passed [NoSQL](https://github.com/Tensekai/Tensekai/actions/runs/51967768195)
  and [PG sleep workload](https://github.com/Tensekai/Tensekai/actions/runs/51968564108)
  on the pre-namespace package. The final canonical package still needs its own gates.
- [Manual](docs/manual/README.md), configuration reference, terminology,
  installation and tuning instructions; test every documented parameter and
  publish only supported combinations. Preserve the approved original logo.
- Qualify the exact packaged candidate, all three official Maseki, real
  Classic/Isekai admission, mixed entrypoints, sessions, streaming declared
  only in Madosho, cancellation, shutdown, database reuse and reset, hot deploy,
  K128 isolation, package checksums and installer. Match the accepted checkpoint
  on comparable hardware; cumulative tolerated RPS loss is 1%, not 1% per change.
  Treat repeated measurements and correctness as required, not optional.
- After qualification, promote core and corresponding adapter versions to main,
  preserve the release tag and materially useful reference tags, and remove
  superseded branches without discarding unmerged valuable work.

## Compatibility and public launch — next

1. Target downloadable satellite runtimes for PHP 8.1 through 8.6 (and future PHP 8.x minors after qualification); no PHP 7 or PHP 8.0. PHP 8.5 remains the default. Each minor has its own native ZTS/CLI ABI and qualification. PHP 8.1.34 is legacy (upstream security support ended 2025-12-31); PHP 8.2.37 is legacy after 2026-12-31. Label EOL builds clearly, never select them by default, and do not promise security fixes that upstream no longer supplies. An unsupported ABI must fail closed, not run a foreign restoration implementation.
2. Establish Laravel and Symfony package version compatibility matrices and
   publish versioned Composer releases. Prefer one adapter per framework across
   the last four or five major releases and PHP 8.1+ combinations that are
   genuinely compatible; separate adapter versions only when API/lifecycle
   differences require it. Verify real Composer constraints, Classic/Isekai,
   request isolation, SQL and matched performance on comparable runners; do
   not force unsupported dependency combinations. The framework-free Maseki
   must have documented lifecycle integration, not automatic unsafe PHP persistence.
   Cover Laravel 9–13 and Symfony 5.4, 6.4, 7.4 and qualified 8.x series,
   subject to genuine upstream Composer constraints and security support.
   Report framework-specific changes or lack thereof; distinguish technical
   compatibility from upstream security maintenance. Add a scheduled
   upstream-release qualification workflow for each adapter: discover new
   stable major, minor and patch versions from official package metadata,
   deduplicate by exact version and adapter/core revision, resolve real
   Composer dependencies on all eligible qualified PHP minors, and run
   stock lifecycle/route-cache plus native Classic/Isekai isolation, SQL,
   representative matched performance and relevant regression gates.
   Never broaden constraints, label a version compatible in README, or
   publish a package on discovery alone. Automatically update the verified
   compatibility table on main only after exact gates pass; record version,
   core and adapter commit, evidence link and upstream maintenance status.
   A failed or unsupported version keeps the previous table and package
   unchanged and produces an actionable alert with logs; create a separate
   adapter release only if a safe shared implementation is not possible.
3. Complete real-server install, upgrade, rollback, uninstall, multi-site,
   TLS/ACME/failover and supervision acceptance. A failure in an isolated
   application must not affect unrelated applications; validate that boundary.

   **Standard Linux installation, ready to configure and safe to coexist.**
   - Provide official, reproducible distribution channels: signed Debian/Ubuntu
     packages and APT repository, RPM packages/repository for qualified Fedora,
     RHEL-compatible and other RPM distributions, an AppImage portable release
     (with an explicit install/init option), and Arch/pacman packaging where
     qualified. Retain the checksummed standalone archive and Docker option.
     Document actual tested distributions, architectures, dependencies,
     install/update/remove commands, provenance and version pinning. Do not
     advertise a package manager or architecture before its installation gates pass.
     Build unpublished candidate packages for installation and upgrade tests
     on GitHub runners before final benchmarks; publish official repositories,
     registries and package-manager listings only after security qualification
     and the final benchmark/release gates pass.
   - Use a versioned Tensekai core release as the single distribution event:
     after the exact source tag passes qualification, produce signed and
     reproducible archives, package-manager indexes and OCI images from the
     same release manifest. A subscribed installation must discover the new
     version with its normal package manager (`apt update` and
     `apt install --only-upgrade tensekai`, equivalent commands for RPM/Arch).
     Keep package channels explicit, stable and prerelease separate. Verify
     version pinning, administrator-controlled upgrade/restart, configuration
     and certificate preservation, and rollback to a previous qualified
     release. Do not automatically enable unattended upgrades or start a
     service that was stopped. PHP satellite and Composer adapter updates
     retain independent versioning and qualified compatibility requirements.
   - A fresh system installation must create a complete standard, valid server
     configuration automatically, with the qualified PHP 8.5 runtime, a dedicated
     non-root service account and a dedicated document root such as
     /var/www/tensekai/htdocs (with a harmless static welcome page). Create
     protected private configuration under /etc/tensekai, dedicated logs and
     runtime/state directories, and the systemd service. No manual creation of a
     first config or application directory should be necessary. Keep executable
     PHP entrypoints and private application content separated; use
     Tensekai-owned paths and never adopt, overwrite or chmod another server's
     directories/configuration. Upgrades must preserve administrator edits.
   - The standard installed server is **Tensekai as the primary web server**:
     Kami manages native public ingress, TLS, a default virtual host and one or
     more isolated application satellites. Generate a working default virtual
     host serving the welcome document root, with an administrator-editable
     virtual-host structure under /etc/tensekai (review a conventional
     sites-available/sites-enabled layout and explicit enable/disable operations).
     Users can add domains/subdomains, separate document roots, independent
     Unix identities, per-site configuration/INI and qualified PHP runtime
     versions, and create or remove satellites without disrupting unrelated
     sites. A single site works without further setup; multiple virtual hosts
     are managed through the same standard installation. Test the exact default
     generated configuration and new-site workflows in addition to custom
     manual configurations.
   - Installation must **not start, enable or bind** the service, stop other
     services, acquire certificates, open firewalls, or change Apache/Nginx
     configurations. The standard native server profile plans HTTP on TCP 80
     and HTTPS on TCP 443; provide an explicit, administrator-controlled TLS
     configuration slot (do not claim HTTPS readiness or bind cleartext to 443
     without an approved certificate/key). The standalone/portable example
     remains separately configurable on an unprivileged loopback port, e.g.
     6100 behind an existing reverse proxy. Nginx/Apache-fronted deployment is
     an optional coexistence profile documented in its own README section,
     not a requirement or the default architecture.
   - Provide native per-virtual-host ACME integration with Let's Encrypt for
     administrator-enabled automatic certificate issuance and renewal, with
     a configurable ACME directory, staging/test mode, and explicit agreement
     to the CA terms. Support HTTP-01 on port 80 for eligible public domains,
     and manual certificate/key configuration (including externally managed
     certificates). Do not request certificates during package installation,
     and do not activate HTTPS for a host before a valid matching certificate
     is available. Keep keys private, renew before expiry, reload updated
     certificates atomically without interrupting unrelated sites, and log
     issuance/renewal failures without exposing secrets. Test renewal and
     failure handling against the staging CA; avoid unnecessary production
     issuance and rate-limit consumption. Document DNS prerequisites and the
     separate case where a front reverse proxy manages TLS itself.
   - On explicit start of the standard profile, check availability of the
     planned HTTP/HTTPS listeners, and check certificate/configuration readiness
     before activating TLS. If Apache, Nginx or any other process owns a
     conflicting endpoint, refuse startup with a clear address/port error and
     where observable identify the conflicting process. Never steal a socket,
     stop or reconfigure that server, or silently switch to a different port.
     Actual bind must remain authoritative against races; no partial startup,
     orphan process or leaked listener if one required binding fails. An
     explicitly customized coexistence profile checks only its configured
     endpoints. Document change-port, config-check, start, stop, reload,
     status and clean uninstall. Preserve deliberate service state on upgrades.
   - Test fresh install without network listeners or enabled unit, existing
     Apache/Nginx on 80 and/or 443 left untouched, clear conflict refusal,
     explicit successful start after ports become available, valid HTTPS,
     custom loopback reverse proxy, package ownership, upgrade, rollback and
     uninstall on real supported hosts. Test installation modes separately
     without adding work to the HTTP hot path.

   Publish official OCI/Docker images alongside qualified runtime releases:
   bundled PHP and Tensekai, no host PHP installation, a default image tracking
   qualified PHP 8.5, explicit minor and patch tags for qualified PHP 8.1–8.6,
   immutable digest references, supported architecture manifests, checksums,
   SBOM and signing/provenance. Label end-of-life PHP images clearly. Provide
   local development examples with bind-mounted PHP application and config,
   published HTTP port, Classic and adapter-based Isekai smoke tests, and
   documented upgrade/rollback; publish only after exact-image runtime gates.
4. Automated upstream PHP runtime releases: detect official stable patches,
   verify source checksum/signature, build exact versioned native packages, run
   all runtime/security/compatibility/performance gates and publish only when
   every check passes. [PHP 8.5.14 is published](https://github.com/Tensekai/Tensekai/releases/tag/runtime-php-8.5.14);
   the 8.5 automatic pipeline is active. Bootstrap a separate qualified baseline
   for 8.1–8.4 and 8.6, using PHP-compatible pinned Maseki/framework dependencies,
   without pretending the same framework version supports every minor. Enable
   polling and automatic publication for qualified upstream-supported minors;
   preserve historical legacy archives. Kami remains independent of the PHP
   patch; satellite installation, activation and rollback remain explicit.
5. Qualify other private framework applications in Isekai, including per-request identity
   and data isolation, SQL and NoSQL, before its final performance comparison.
6. **Kage+ (experimental fine-tuning; mandatory pre-release memory milestone).** Complete this
   before security qualification and final release benchmarks.

   - Measure the actual memory breakdown of the qualified 128-world topology
     (4 owners × 32 worlds) with Kage enabled: immutable restoration images,
     private live heaps, native/TSRM state, runtime caches, JIT/OPcache, allocator
     growth, stacks, DB pools and buffers. Record both RSS and PSS, per-world
     private/ shared bytes, and transient peak memory during hot deploy. Use
     Laravel, Symfony, framework-free PHP and private framework fixtures with
     matched hardware and workloads; do not expose private code or data.
   - Develop Kage+ toward a single sealed, canonical neutral baseline for each
     admitted application generation: one dedicated reference image that never
     handles live requests, accessed read-only by its worlds rather than
     duplicated per world. Deduplicate
     identical immutable pages wherever the Zend layout and address semantics
     permit; prove byte equality, mapping ownership and pointer correctness.
     Writable request state, globals, Fiber stacks and native resources remain
     world-private. Never share mutable live Zend objects or user data. Where
     sharing cannot be proven safe, retain a private copy or fail admission.
   - Retain the existing qualified Kage default; promote Kage+ only after
     qualification. Measure the reduction
     against the frozen checkpoint using the same 128 worlds and CPU budget;
     a reduction obtained merely by fewer worlds or lower throughput does not
     satisfy this milestone. Target a substantial PSS reduction without more
     than 1% cumulative RPS loss or material tail-latency regression. Report
     the actual private-memory floor; one shared immutable image does not mean
     an application's total memory becomes a single copy.
   - Validate restoration, failed admission, alternating identities, DB pool
     cleanup, cancellation, and hot deploy: an old generation remains sealed
     for in-flight requests and the new generation receives its own verified
     immutable baseline. Preserve the current checkpoint until the complete
     functional, memory, isolation and performance gates pass.
7. **Security qualification and targeted CVE mitigation (mandatory before
   final release benchmarks).** This is an engineering and verification
   milestone, not a generic additional per-request defense layer.

   - Audit the actual production boundaries: tenant/process and Fiber world
     isolation, request identity, mutable PHP/Zend state, credentials and
     native resources, DB pool reuse, cancellation, errors, logs, session and
     authentication state, hot deploy and application recovery. Use positive
     and negative regression coverage, alternating identities, concurrent
     requests and lifecycle stress. A violation blocks release; passing a
     finite suite is evidence, not a universal no-leak guarantee.
   - Maintain an applicability and remediation matrix for published PHP/Zend
     CVEs and relevant classes of historical Apache HTTP Server and Nginx
     vulnerabilities. Assess affected versions, enabled features and actual
     Tensekai architecture; do not infer immunity merely because the server
     is implemented differently. Review HTTP parsing and framing, routing and
     filesystem boundaries, proxy/TLS handling, resource limits and native
     extension boundaries. Fix applicable flaws and retain regression tests.
   - Where a PHP vulnerability depends on a controllable server boundary,
     an optional SAPI feature, or a particular configuration, evaluate a
     narrowly scoped mitigation at that boundary. Document the exact CVE,
     conditions, affected versions, residual risk and evidence that the
     mitigation blocks the vulnerable condition in the supported configuration.
     Prefer architectural fixes, safe defaults or disabling unsupported
     features at admission over new work on every request. Never claim that
     Tensekai makes an arbitrary vulnerable PHP runtime safe; PHP engine or
     extension vulnerabilities may require the upstream patch.
   - Continue automatic signed upstream PHP patch qualification and release.
     A verified server-side mitigation is not a substitute for applying the
     upstream fix. Unsupported or unmitigated known-vulnerable configurations
     must not be presented as production-safe.
   - No generic additional request-anomaly detector, throttling/inspection
     layer or speculative checks in the hot path as a release feature.
     Measure any necessary targeted mitigation against the qualified
     performance checkpoint, including CPU, PSS/RSS and tail latency;
     retain mandatory security checks even if they have a cost. Finish security
     and isolation qualification first, then run final release benchmarks
     on the exact secured package.

8. **Final release qualification and benchmarks.**
   **QUALIFIED BASELINE PROMOTION (28 December):** owner required restoration of the
   Laravel Isekai NoSQL throughput checkpoint (22,000+ RPS with the original
   equivalent CPU/load methodology). Current 2-CPU result is 5,180 RPS;
   differences in test harness and runtime must be isolated by same-run
   historical and intermediate artifact comparisons and commit bisection.
   Root cause isolated in the benchmark/deployment route configuration: the
   exact final K128/Kage+ runtime with stock Laravel's warm in-memory router
   recorded 28,663 RPS versus 17,450 with compiled route cache, same runner,
   four repeats, zero errors ([evidence](docs/LARAVEL-ISEKAI-THROUGHPUT.md)).
   Paired reproduction confirms +84% on a slower runner; continue optimization
   of its remaining 11% difference from the restricted probe. Keep
   compiled routes supported, report both modes, and match the same route
   policy for every worker comparator. The actual warm-router target is met and the verified baseline may be
   promoted to main. Final release publication remains gated on qualification,
   focused native database throughput work, and the final benchmark evidence. Native Laravel Rust/Go database measurements
   are complete and private only at the owner's request. Repeat matched
   archived production regression checks for Symfony, framework-free PHP,
   and the representative private framework application. Investigate Cairo's
   documented default and full-reset connection policies separately.
 Publish matched
   reproductions for Laravel, Symfony and framework-free PHP, with Classic vs
   Apache, Nginx/PHP-FPM and supported competing Classic modes; Isekai vs
   FrankenPHP Worker (Laravel Octane), RoadRunner (Laravel Octane) and Cairo
   (official supported warm/isolated framework integration). Measure Cairo's
   genuine Classic mode separately if available. Compare the same work, CPU
   allocation and verified responses. Also measure a separately labelled
   cross-language comparison of Laravel (PHP on Isekai) against Laravel Rust
   and Laravel Go using equivalent behavior and data. Present all valid
   measurements to the owner before deciding whether the optional comparisons
   appear in the main README. Keep a complete reproducible technical report,
   disclose differences in isolation contracts and never present native-language
   frameworks as interchangeable PHP runtimes. Include realistic DB
   delays, CPU, RSS/PSS and p95/p99, and disclose the minimum-delay control.
   See [benchmark methodology](docs/manual/benchmarks.md). Export an
   independent, reproducible benchmark dataset (raw results, normalized
   comparison table, provenance, runner specifications, exact versions, charts
   and public-safe methodology) for the official website.
9. **Final README, documentation, official website and launch.** Publish the
   verified installation commands (APT first, then RPM/pacman, AppImage and
   Docker), first configuration, explicit start/stop/upgrade/rollback,
   native primary-server virtual hosts, TLS and optional reverse proxy.
   Organize the README as Classic first (architecture/optimizations and
   Classic benchmark table), then Isekai Mode (persistent bootstrap and
   isolated request lifecycle, Kage/Kage+ and terminology, Isekai benchmark
   table). Each public term has Japanese spelling/kanji where applicable,
   romanization, English gloss and a precise technical definition.
   Tables show absolute measured RPS for Tensekai and every eligible
   comparator on the same workload, never approximate comparison labels.
   Mark each Tensekai-versus-comparator outcome visibly green for a win,
   red for a loss, neutral for parity/unavailable; include latency, CPU/PSS,
   hardware, versions, reproducibility and differing isolation contracts.
   Separate Classic and Isekai tables; native Laravel Rust/Go appears only
   in the Isekai section, separately labelled cross-language comparison if
   approved after reviewing the actual numbers. See [additional runtime comparison](docs/BENCHMARK-ADDITIONAL-RUNTIMES.md).
   The website uses the same data, sections, colors and glossary. Do not
   declare wins or all-green results before actual qualified measurements.
   Kantei is the separately managed hosting control panel.

## Later work — experimental until qualified

- **Blueprint**: explore neutral bootstrap template sharing only if portability,
  isolation and a meaningful memory saving are shown without cumulative
  throughput regression. Kage's existing read-only page sharing is separate;
  writable state is always private. Do not share mutable Zend objects between worlds.
- **Process topology**: retain the measured simpler thread-based default.
  Explore additional process pools only with equal CPU/DB budgets and proven
  per-application recovery benefit; no automatic adoption based on benchmarks alone.
- **Tensekai Native**: independently compiled Rust modules, typed PHP wrappers
  and discoverable APIs. Explicit `tensekai native compile MODULE`, not deploy-time
  compilation; Classic blocking and Isekai cooperative waits. See the full
  [Tensekai Native specification](docs/TENSEKAI-NATIVE-ROADMAP.md).
- New optimizations and features are isolated experiments starting from the
  frozen production checkpoint, measured individually before combination.

## Release rule

The release must pass functional, isolation and operational gates as well as
performance comparisons. No blanket claim of being more secure than every
competitor is justified by an RPS benchmark or a finite test suite.

## Focused final performance work

- Preserve the mandatory native database session restoration. Isolate the
  cost of repeated connector initialization and wire round trips; optimize
  only demonstrably equivalent operations, retaining full lifecycle and
  isolation qualification. Compare Cairo's documented full-reset policy as
  well as its default policy, with actual SQL and session reset counts.
- Compare the qualified archived runtime with final production on Symfony,
  framework-free PHP, and representative private application integrations.
  This regression check is separate from the original restricted probe.
- Profile application bootstrap memory, mapped pages, PHP heap, and per-request
  time in a representative private application; preserve that application's
  private code and detailed evidence. Release only verified changes.
