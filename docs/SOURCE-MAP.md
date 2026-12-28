# Source map

Start with README and the stable release status. The current runtime is one Rust executable plus Kami, with embedded Zend and qualified Maseki adapters.

| Path | Responsibility |
| --- | --- |
| src/main.rs | Runtime launcher and HTTP entrypoint, mode and startup orchestration |
| src/ | Transport, configuration, static and dynamic request handling, admission |
| native/bridge.c | Rust/PHP native bridge and Zend request lifecycle |
| master/src/supervisor.rs | Kami site and worker generation supervisor |
| engine/ | Zend/PHP support and qualified Isekai restoration mechanisms; historical retired WordPress experiment is not supported |
| adapters/runtime/ | Internal compatibility and entrypoint inspection; public framework adapters are in separate repositories |
| scripts/, packaging/ | Build, packaging, qualification and release workflows |
| tests/, benchmarks/ | Reproducible tests and benchmark fixtures |
| docs/manual/ | Operational and configuration documentation |

The Rust crate version in Cargo.toml is an internal implementation version (0.1.0), not the distribution release version (v0.3.0) or embedded PHP version (default 8.5.14). Public release tags and package metadata identify a distribution; the exact source SHA and manifest identify its runtime. Align versioning at the next separately qualified release without rewriting existing tags.
