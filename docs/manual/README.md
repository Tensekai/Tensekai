# Tensekai — implementation manual

Development candidate; not a production release. This index links the current user-facing reference. See individual chapters for source checkpoints, verified behavior and remaining operational limitations. Historical development entries belong in [STATUS](../STATUS.md) and [ROADMAP](../../ROADMAP.md).

| Reference | Contents |
|---|---|
| [Quick start and architecture](quick-start.md) | Standalone, PHP/static applications, isolated hosting, deployment and rollback |
| [SakerFile language](sakerfile.md) | Grammar, flags, conditions, cache, examples and errors |
| [TOML configuration](configuration.md) | Worker/master, catalog, deploy, resource limits, TLS and ACME |
| [Madosho application declaration](madosho.md) | Isekai admission, Kage, declared streaming, observer paths |
| [Runtime glossary](runtime-glossary.md) | Tensekai, Isekai, Tensei, Kami, Madosho, Kage and Maseki |
| [Production naming and documentation audit](../PRODUCTION-NOMENCLATURE-CLEANUP.md) | Dependency migration, complete parameter inventory and branch consolidation |
| [CLI reference](cli.md) | Commands, arguments, permissions and usage |
| [PHP and databases](php-databases.md) | Native PHP, INI, extensions, persistent mode and native pools |
| [TLS and ACME](tls.md) | Manual TLS, issuance, renewal, ARI, failover and notification delivery |
| [Static HTTP, compression and SPA](static-http.md) | Verified file serving, validators, ranges, gzip/Brotli, custom MIME, indexes, listing and SPA |
| [HTTP access](access.md) | Verified access, authentication, resource limits, headers/errors, hotlink and bandwidth |
| [Logging and metrics](logging.md) | Verified asynchronous access/runtime logging, retention, private metrics and master audit |
| [Reverse proxy HTTP/HTTPS](proxy.md) | Verified pinned HTTP(S), streaming, pooling, SSE and WebSocket |
| [Load balancing](load-balancing.md) | Verified grouped upstreams, weighted round robin and passive health |
| [Protected delivery](private-delivery.md) | Verified confined attachments, Ghost URLs, generated files, shared registry |
| [HTTP/3 and QUIC](http3.md) | Verified opt-in standalone and managed shared-port QUIC; operational limits |
| [Process Manager](process-manager.md) | Native foreground services, managed PHP CLI, persistence, health, logs and events |
| [Installer and updates](installer.md) | Native Linux APT package, signed repository, systemd, runtime retention and upgrade |
| [Documentation requirements](../DOCUMENTATION-ROADMAP.md) | Mandatory documentation and macroarea closure gate |

## Macroarea verification

| Area | Source and CI | Documentation status |
|---|---|---|
| HTTPS / TLS / ACME | [f8319e8](https://github.com/StefanoV1989/Phrunner/commit/f8319e8fc296571286b8b71e31abb971421cb965), [CI](https://github.com/StefanoV1989/Phrunner/actions/runs/48482360097) | TLS chapter written; automated tests passed; operational acceptance outstanding |
| Static HTTP / compression | [72ac727](https://github.com/StefanoV1989/Phrunner/commit/72ac727f1009447b08ce58e02f03d8a21c56ffcd), [CI](https://github.com/StefanoV1989/Phrunner/actions/runs/48510100156) | Consolidated user manual and configuration reference; automated suites passed |
| HTTP access | [1df1382](https://github.com/StefanoV1989/Phrunner/commit/1df1382d81e01fcbc0d1c850e55e2c8a7f137b56), [CI](https://github.com/StefanoV1989/Phrunner/actions/runs/48528011462) | Consolidated manual and configuration reference; automated suites and benchmark passed |
| Logging and metrics | [b1bba37](https://github.com/StefanoV1989/Phrunner/commit/b1bba37d9350904089614b6f02e933f1285f6145), [CI](https://github.com/StefanoV1989/Phrunner/actions/runs/48669949931) | Consolidated manual, configuration and benchmark passed; tail latency follow-up |
| Reverse Proxy | [effdaf6](https://github.com/StefanoV1989/Phrunner/commit/effdaf6400a153ad8d131f9521265b0779a5b807), [CI](https://github.com/StefanoV1989/Phrunner/actions/runs/48729861944) | Consolidated manual and configuration; full regression and fixed benchmark passed |

| Load Balancing | [f117c48](https://github.com/StefanoV1989/Phrunner/commit/f117c48246075a6c37b5cee7084a1a4bec4eee89), [CI](https://github.com/StefanoV1989/Phrunner/actions/runs/48733312500) | Consolidated manual/configuration; full regression and fixed benchmark passed |

| Private & Dynamic File Delivery | [6ecbd30](https://github.com/StefanoV1989/Phrunner/commit/6ecbd308fcd243291ae3a522772a271bfa5f3782), [CI](https://github.com/StefanoV1989/Phrunner/actions/runs/48752435558) | Consolidated manual/configuration, regression and paired benchmark passed |

Conventions: `sakerserver` is the public command; `phrunner` and `phrunner-master` are internal executables. `SakerFile` is case-sensitive, without extension. Examples use illustrative paths, users, domains and placeholders; provision actual files, permissions and DNS before running them. Do not copy placeholders as secrets or assume global installation. Never expose experimental builds as production-ready.

Examples may use illustrative paths/domains. Individual tests verify supported settings; illustrative combined examples are not necessarily executed verbatim. Ship the matching documentation with each release.

| HTTP/3 / QUIC | [4eeb4ea](https://github.com/StefanoV1989/Phrunner/commit/4eeb4ea9e528df2018a469e89967619c4b880211), [CI](https://github.com/StefanoV1989/Phrunner/actions/runs/48778809644/attempts/2) | Consolidated manual/configuration; full regression and paired benchmark passed |
| Native Database Multi-Pool | [c7a07a1](https://github.com/StefanoV1989/Phrunner/commit/c7a07a1fd6e58643e1440f1322662b86712837e0), [functional CI](https://github.com/StefanoV1989/Phrunner/actions/runs/48807389624), [benchmark retry](https://github.com/StefanoV1989/Phrunner/actions/runs/48816590225) | Consolidated manual/configuration, functional pass and fixed-baseline retry passed; first performance failure retained |

| Native Process Manager | [806364a](https://github.com/StefanoV1989/Phrunner/commit/806364a3efe0079d23a61dd5f855fdc928e8a59e), [CI](https://github.com/StefanoV1989/Phrunner/actions/runs/48930371322) | Consolidated manual/configuration; full functional regression and fixed-original benchmark passed |
| Installer & Update | [b4d34cd](https://github.com/StefanoV1989/Phrunner/commit/b4d34cddb8a8fd8cc39f554b72fba7d0ee245295), [CI](https://github.com/StefanoV1989/Phrunner/actions/runs/48995938368) | Consolidated installer manual; full functional and fixed-original benchmark passed |
