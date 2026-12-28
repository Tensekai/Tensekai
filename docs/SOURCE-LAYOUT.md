# Source tree guide

Tensekai is distributed as one server with two execution modes. Start with the [user manual](manual/README.md) for installation and configuration, or the [runtime architecture](manual/runtime-architecture.md) for the design.

| Directory | Purpose |
| --- | --- |
| [src/](../src/) | Rust HTTP runtime, routing, configuration, application dispatch and server services |
| [master/](../master/) | Kami supervisor and managed application lifecycle |
| [native/](../native/) | Native bridge between the Rust runtime and embedded PHP/Zend |
| [engine/](../engine/) | Isekai memory and thread-local runtime implementation |
| [adapters/](../adapters/) | Runtime-side Maseki integration; official application adapters are separate Composer repositories |
| [compat/](../compat/) | PHP compatibility entry points |
| [examples/](../examples/) | Minimal integration examples |
| [applications/](../applications/) | Demo and integration-test applications, not the server implementation |
| [tests/](../tests/) | Functional, compatibility and isolation regression tests |
| [benchmarks/](../benchmarks/) | Reproducible benchmark harnesses and comparator configuration |
| [scripts/](../scripts/) | Build, packaging and release automation |
| [packaging/](../packaging/) | Distribution and container metadata |
| [deployment/](../deployment/) | Service and package installation configuration |
| [docs/manual/](manual/) | User-facing reference and installation guides |
| [docs/benchmark-evidence/](benchmark-evidence/) | Dated measured results and qualification evidence |
| [.github/workflows/](../.github/workflows/) | Continuous integration, qualifications and publication pipelines |

For framework integrations, use the official [Laravel](https://github.com/Tensekai/adapter-laravel), [Symfony](https://github.com/Tensekai/adapter-symfony) or [PHP](https://github.com/Tensekai/adapter-php) Maseki repositories.

## Development history

The main branch is the maintained source. Versioned release tags preserve exact release inputs. Historical experiments remain available in Git history and dated evidence; they are not alternate production implementations. The previous [source snapshot](https://github.com/Tensekai/Tensekai/tree/0f9f37e4b913fb5f6c7759af100ad9c69d786142) also preserves the retired one-off AppImage, native HTTPS and PostgreSQL reset experiment workflows.

Keep regression tests and reproducible benchmarks even when the experimental branches that introduced them have been retired.
