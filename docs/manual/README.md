# Tensekai — implementation manual

This manual documents v0.3.0, its exact qualified runtime and the beta evaluation scope. It does not assert production readiness. Historical evidence and experimental paths are marked separately. Use the [release and qualification status](../../ROADMAP.md#2026-12-28-v030-release-status) and [post-release review](../../ROADMAP.md#prelaunch-review) before deployment.

| Start here | What you will learn |
|---|---|
| [Quick start](quick-start.md) | Verified archive, layout, Classic and Isekai, Kami and deploy |
| [Runtime glossary](runtime-glossary.md) | Names, architecture and safety boundaries |
| [How Tensekai works](runtime-architecture.md) | Diagrams: Kami, Sekai, Maseki, Tensei, Kage and request lifecycle |
| [Madosho](madosho.md) | Complete private application declaration |
| [TOML configuration](configuration.md) | Worker, Kami, catalog, TLS, limits and policy settings |
| [Performance and memory tuning](tuning.md) | CPU threads, Isekai, verification, latency, RAM and pool sizing |
| [Benchmark evidence](benchmarks.md) | Matched results, exact CI provenance and limits |
| [CLI](cli.md) | Public launcher and administrative commands |
| [PHP and databases](php-databases.md) | Embedded Zend, INI, extensions and native pools |

## Feature references

| Reference | Contents |
|---|---|
| [Routing rule language](madosho_rules.md) | Rewrite, conditions, cache and rule errors; exact filename `Madosho.rules` |
| [TLS and ACME](tls.md) | Manual TLS, issuance, renewal, ARI, failover and notification |
| [Static HTTP, compression and SPA](static-http.md) | File serving, validators, ranges, compression and MIME |
| [HTTP access](access.md) | Authentication, limits, hotlink and bandwidth |
| [Logging and metrics](logging.md) | Access/runtime logging, retention, private metrics |
| [Reverse proxy](proxy.md) | HTTP(S), streaming, connection pooling, SSE and WebSocket |
| [Load balancing](load-balancing.md) | Weighted round robin and passive health |
| [Protected delivery](private-delivery.md) | Attachments, Ghost URLs, generated files |
| [HTTP/3 and QUIC](http3.md) | Opt-in QUIC and operational restrictions |
| [Process Manager](process-manager.md) | Managed foreground services, PHP CLI, health and logs |
| [Installer and updates](installer.md) | Packaging, installation, upgrade and rollback |
| [Docker and Compose](docker-candidate.md) | Registry tags, local development, framework setup and troubleshooting |

Historical macroarea evidence is retained in the Git history and individual feature chapters. A capability verified in a separate fixture is not automatically qualified with every other capability in a registered Isekai application. See [roadmap](../../ROADMAP.md), [documentation audit](https://github.com/Tensekai/Tensekai/blob/v0.3.0-rc.1/docs/PRODUCTION-NOMENCLATURE-CLEANUP.md) and [stable release](https://github.com/Tensekai/Tensekai/releases/tag/v0.3.0).
