# Production nomenclature and documentation audit

Status: accepted work plan, not completed. Start from the verified unified checkpoint release; use one temporary branch. No changes to the accepted request path merely to rename symbols. The owner requires Tensekai naming throughout the shipped product and official manuals, and one canonical main branch after qualification.

## 0. Refresh public documentation first

Root README replaced with a concise product introduction, anime-inspired vocabulary, two execution modes, current Maseki links, matched benchmark evidence, status and manual. Keep logo/tagline. Manual index, installation and tuning must be source-backed and useful for the website. Exact release package still contains historical archive identifiers; do not invent new filenames before packaging changes pass. Continue reference-by-reference audit, including explicit supported combinations and defaults. Remove historical narratives from user-facing pages; retain prior evidence through Git history and links.

## Initial inventory checkpoint

[CI inventory 51963985954](https://github.com/Tensekai/Tensekai/actions/runs/51963985954) saved the exact file/line inventory and verified 0 missing local manual links. Before subsequent edits it counted 819 old-brand occurrences in the live core/runtime (335 phrunner, 484 saker); 32 old filenames across tracked files; 643 old-brand occurrences in packaging/deployment; thousands more in historical experiments and CI. Counts overlap with historical URL matches. This is why rename must cover the complete package and test inputs, not just the README. Audit artifact [nomenclature-reference-inventory](https://github.com/Tensekai/Tensekai/actions/runs/51963985954/artifacts/17918172941) is the baseline; rerun after each coherent migration. Preserve historical checkpoint files unchanged outside the new production surface and validate a zero-old-name shipping package.

## A. Remove duplicate application adapters correctly

**Candidate implementation:** exact official-only PGO lifecycle [10/10](https://github.com/Tensekai/Tensekai/actions/runs/51965005034), matched RC [8/8](https://github.com/Tensekai/Tensekai/actions/runs/51968487181) and eight-repeat noisy Isekai recheck [2/2](https://github.com/Tensekai/Tensekai/actions/runs/51969103736) show equivalent throughput within 1%. Remove obsolete combined adapter, cleanup baseline and three historical workflows that consumed it. The immutable [v0.3.0-rc.1 tag](https://github.com/Tensekai/Tensekai/tree/v0.3.0-rc.1) retains their original sources and workflow history. New fixture exports cannot silently run that combined implementation; explicitly archived comparison must use the frozen tag. Repeat current lifecycle/PGO checks after the physical deletion.

- Public Composer packages are the authoritative Maseki implementations: [Laravel](https://github.com/Tensekai/adapter-laravel), [Symfony](https://github.com/Tensekai/adapter-symfony), [PHP](https://github.com/Tensekai/adapter-php).
- Core admission, the tokenizer, native registration ABI, PHP runtime, Madosho, observer and snapshot restoration remain core responsibilities. They are not framework adapters.
- Current audit found obsolete combined package in adapters/php/composer.json and adapters/php/src/{Http,Laravel,LaravelSandbox,Symfony,SymfonySandbox}. These are not the actual production Composer implementation; they remain dependencies of historical fixture exporters and some PGO training/benchmark scripts. Do not remove files until callers have migrated.
- Trace every import, autoload mapping, require, Composer path repository, fixture copy and benchmark/workflow reference. Start with tests/laravel_native_lifecycle.py, tests/symfony_native_lifecycle.py, scripts/stage2-metadata-fixture.sh, scripts/stage3-symfony-fixture.sh, scripts/probe-product-pgo.sh, tests/probe_owner_integration.py, benchmarks, examples, and all workflows.
- The production fixture must install the official package from its own repository at an explicit SHA/tag via Composer, record composer.lock and installed.json, and verify that the loaded class file comes from vendor/tensekai/adapter-*/src. Reject local substitute classes. Prefer the package actually published for user installation; qualification may install the exact checkout via Composer path repository with symlink disabled.
- Historical comparisons may check out a frozen tagged historical source in an isolated CI directory, but never ship its adapter into the new runtime or silently use it as the treated candidate. Any remaining historical fixtures must live in the historical checkpoint, not the new production package.
- Migrate PGO training to actual official package inputs. Rebuild the normal package; prove actual registered dispatch with the same held-out Laravel/Symfony/Classic benchmarks, no response caching, no loss beyond accepted variability. Only then remove the duplicate combined package in one reviewable commit.

## B. Complete name migration

The approved product is Tensekai (one word). All new public labels, binary/package names, CLI commands, configuration keys, environment variables, log/metric names, service units, paths and documentation use Tensekai and the approved mechanism names. Do not introduce a second public name.

Inventory first, using the exact checkout rather than only search index results. The following patterns deliberately name obsolete strings so the migration can be audited:

- Case-insensitive text: phrunner, franner, saker, sakerserver, madosho_rules, Madosho.rules, PHPRUNNER, PH_RUNNER.
- Environment/log prefixes: PHRUNNER_, PHPRUNNER_, SAKER_, FRANNER_; lowercase equivalents in Rust, C, PHP, shell, Python, TOML, JSON and YAML.
- File and directory names: phrunner.toml, phrunner-master, phrunner-linux*, sakerserver, Madosho.rules, .phrunner-generation, madosho_rules state/lock filenames, lib/package/artifact names.
- CLI/deployment: public command tensekai, worker, supervisor, PHP CLI companion, service users, systemd units, installer/APT package and updater manifests, runtime catalogs, process manager, TLS/ACME state, socket names, protected descriptor environment names.
- Internal code: Rust crate/bin/package metadata, C exported native symbols, PHP native functions and compatibility shim, configuration validation errors, log/event/metric prefixes, integration tools and Docker image names.
- Docs/site/API examples: README, docs/manual/**, ROADMAP and STATUS, installation commands, diagram labels, examples, use statements, URLs and Composer package links, PHP INI/config references, GitHub workflow job names and artifact paths.

Do not blindly replace a generic word such as runner (GitHub Actions RUNNER_TEMP, test runners and third-party RoadRunner are not Tensekai branding). Do not rename externally defined platform APIs or rewrite Git history. Keep past releases and immutable benchmark/checkpoint tags intact. If a legacy diagnostic is still needed, run it from the archived tag rather than retaining misleading active copies. The old terms in this audit itself are temporary migration search keys; archive the audit after the final scan.

Migration map must specify old key, new key, scope, all producer/consumer locations, default, validation, security boundary, and tests. In particular:
- Tensekai public executable and package filenames instead of obsolete product names.
- Tensekai config TOML filename and environment names; update both reader and writer together, including managed host configs, child environment and process catalog. No hidden fallback to old public names after migration unless explicitly approved.
- Madosho stays the application admission/observer/streaming file. The separate old routing directive DSL must have a distinct new name (proposal: Madosho.rules, pending final naming decision); do not conflate the TOML and directive grammars. Preserve behavior/cache/rewrite/security constraints.
- Update native ABI naming and all three Composer packages together. A mixed old/new runtime or wrong package must fail closed or select Classic before dispatch, never replay a request.
- Rename binaries, installer manifest and systemd paths coherently. Test a real extracted package, not just a build-tree binary. Keep the checkpoint portable and independently recoverable.

Acceptance requires a tracked-source and packaged-archive scan with no unexplained matches. Use case-insensitive grep plus path inventory and enumerate runtime environment keys from code, shell, tests and docs. Maintain an explicit, narrow allowlist of external names and immutable historical links only. Check generated artifacts after packaging; manual website text uses the same reviewed documentation. Provide the scan report and matched CI evidence before merging.

## C. Documentation as a release gate

[Runtime glossary](manual/runtime-glossary.md), [Madosho](manual/madosho.md), [TOML configuration](manual/configuration.md), [manual index](manual/README.md) are the living starting points.

For every mechanism document: approved name, what it does, where it runs, lifecycle, isolation and failure behavior, Classic/Isekai availability, defaults/limits, configuration dependencies and incompatible combinations, concrete examples, observability, operational caveats, test evidence and implementation status (verified, candidate, or future). Never turn a synthetic proof into a production claim.

Parameter inventory sources:
1. src/config.rs: root, server, application, PHP, restore sampling, Isekai topology, application root and entrypoint discovery.
2. src/observer_scope.rs and src/admission_watch.rs: Madosho keys, source/Composer admission, nested boundaries, observer paths.
3. src/static_http.rs, src/access.rs, src/connection_limit.rs, src/basic_auth.rs, src/response_policy.rs, src/hotlink.rs, src/telemetry.rs, src/reverse_proxy.rs, src/private_delivery.rs, src/quic_transport.rs: nested worker policies and validation.
4. master/src/supervisor.rs, master/src/observer.rs, master/src/main.rs, master/src/source_deploy.rs, master/src/installer.rs, master/src/acme_*, master/src/tls_*, master/src/process_*: Kami configuration, sites, catalogs, installation, privileged deployment, TLS and process management.
5. src/main.rs, src/mysql_wire.rs, src/mysql_direct.rs, src/libpq_pool.rs, native/*.c, scripts/build*.sh, deployment/: environment variables, native pool keys, compatibility switches, packaging and administrator settings.
6. Current Maseki repositories README/composer/src and tests: package-supported PHP/framework versions, API and extension capability.
7. docs/manual/madosho_rules.md and corresponding routing parser: the separate routing grammar must be migrated to its approved new name.

For every parameter record exact spelling/case, source location, type, default, permitted values/range, units, applicable mode, dependencies, conflict rules, changes on reload vs restart, examples, and test. Mark environment/debug/test-only switches separately from supported production options. Cross-check documentation mechanically against parser structs and discovered environment reads; unknown or unsupported parameters must fail clearly, not be made to look documented. Add drift checks and fixtures for valid and rejected combinations. No claim of completeness until every item has evidence.

## D. Consolidation and branch hygiene

Wait for the unified release/checkpoint and final regressions. Keep main as authoritative, with immutable checkpoint/release tags. After feature merge, delete its temporary branch. Inventory all remote branches, classify active development, merged, and obsolete; preserve important unmerged historical checkpoints with explicit tags where needed and make the list auditable. Delete obsolete branches only once the replacement is verified; keep main and only branches actively required for the next feature. Never delete main or rewrite immutable tags, and verify remote refs after deletion. The owner has requested this cleanup when qualification is complete.

Order: checkpoint release -> PHP Maseki development (separate branch), nomenclature and adapter dependency audit/migration -> main consolidation and branch cleanup -> compatibility qualification and user-facing manuals/site. Blueprint and Tensekai Native are separate future work.
