<div align="center">
  <h1><img src="branding/tensekai-mark.png" width="176" height="176" alt="Tensekai — three isolated execution layers, orbital streams and segmented targeting ring"><br>TENSEKAI</h1>
  <p><strong>転世界</strong></p>
  <p><strong>Another World. Another Level of Performance.</strong></p>
  <p>Reincarnate · Isolate · Execute</p>

  [![License: MIT](https://img.shields.io/badge/License-MIT-D4A017?style=flat-square)](LICENSE)
  [![Rust](https://img.shields.io/badge/Server-Rust-0F1113?style=flat-square)](https://www.rust-lang.org/)
  [![PHP](https://img.shields.io/badge/Runtime-PHP%20%2F%20Zend-2FB7A7?style=flat-square)](https://www.php.net/)
  [![Status](https://img.shields.io/badge/Status-Release%20candidate-D4A017?style=flat-square)](https://github.com/Tensekai/Tensekai/releases)

  [Releases](https://github.com/Tensekai/Tensekai/releases) · [CI and tests](https://github.com/Tensekai/Tensekai/actions) · [Roadmap](ROADMAP.md) · [Brand assets](branding/TENSEKAI.md)
</div>

## A web server, a PHP runtime, a different world

Tensekai is an open-source web server and reverse proxy written in Rust, with an embedded PHP/Zend runtime. It serves static content directly, supports ordinary PHP applications without PHP-FPM, and adds an isolated, prewarmed execution model for compatible applications.

**One runtime. Two modes.** Classic follows the normal PHP request lifecycle. Isekai reuses an initialized application baseline while restoring private request state before the world can be reused. Compatible database I/O can suspend a Fiber, allowing another world to make progress on the same owner thread. No automatic HTTP response caching is required.

## Why Tensekai?

Inspired by Japanese isekai anime, where a character is reincarnated into another world, Tensekai imagines each PHP request entering its own execution world. The request completes its journey; the world is renewed for the next request. The name combines the imagery of reincarnation and worlds in the creative kanji 転世界.

| Name | Meaning |
|---|---|
| **Tensekai** (転世界) | The whole server and runtime |
| **Isekai** (異世界) | An isolated PHP execution world, with its own context and Fiber |
| **Tensei** (転生) | Request admission, execution and renewal of the world |
| **Kami** (神) | The supervisor that manages sites and application lifecycles |
| **Madosho** (魔導書) | The private application configuration file |
| **Maseki** (魔石) | Official PHP application adapters, the magic stones that connect frameworks to Isekai |
| **Kage** (影) | Read-only shared shadow restoration pages, with writable state kept private |

[Runtime glossary](docs/manual/runtime-glossary.md) · [How Tensekai works](docs/manual/runtime-architecture.md).

## Choose your mode

| | Classic | Isekai |
|---|---|---|
| PHP lifecycle | Fresh request lifecycle | Prewarmed worlds; mandatory restoration |
| Application changes | Normally none | Compatible Maseki and Madosho |
| Concurrency | PHP owner threads | Owner threads + worlds, cooperative eligible SQL waits |
| Good starting point | Shared hosting, legacy PHP, WordPress | Qualified Laravel, Symfony and framework-free PHP applications on the matching runtime |

A single site can serve ordinary PHP, static assets and separate Isekai applications; admission is checked per eligible entrypoint. A streaming route has to be explicitly declared in Madosho for Isekai; ordinary Classic streaming and static file delivery do not require this declaration. See the manual for qualified configuration limits.

## Get started

Download the matching Linux release candidate and its checksum from [GitHub Releases](https://github.com/Tensekai/Tensekai/releases). Verify before extracting. Start the included loopback demo with the package's `tensekai` launcher. See the [step-by-step installation guide](docs/manual/quick-start.md) for exact archive names and commands.

For a supported framework, install the official Composer package and follow its integration guide. Put this file in the private application root, not the web document root:

**Madosho**
```toml
isekai = true
```

- [Laravel Maseki](https://github.com/Tensekai/adapter-laravel) — `tensekai/adapter-laravel`
- [Symfony Maseki](https://github.com/Tensekai/adapter-symfony) — `tensekai/adapter-symfony`
- [Framework-free PHP Maseki](https://github.com/Tensekai/adapter-php) — official package qualified; matching unified core candidate still requires release qualification

The actual eligible Composer package and entrypoint are required; the file alone does not make arbitrary PHP applications safe to run in Isekai.

## Performance and safety

The release candidate was selected through matched Laravel and Symfony tests against established PHP servers, with identical workload and runner conditions in each comparison. The broad Isekai SQL matrix recorded 94/96 wins against FrankenPHP Worker for actual queries at 0.5–5 ms added delay. Some short-latency Laravel paths remain slower. Classic results vary by workload. See [benchmark evidence and methodology](docs/manual/benchmarks.md), including exact source/CI links and limitations.

Isolation, native database reset, cancellation, application reload and lifecycle checks are release gates. A test suite is not a proof of universal isolation or independent security certification. Use only the qualified configuration; the first stable release and operational/security acceptance are separate milestones.

## Documentation

- [Quick start](docs/manual/quick-start.md)
- [Madosho reference](docs/manual/madosho.md) · [TOML configuration reference](docs/manual/configuration.md)
- [Performance and memory tuning](docs/manual/tuning.md) · [PHP and database pools](docs/manual/php-databases.md)
- [Full manual](docs/manual/README.md) · [CLI](docs/manual/cli.md)
- [Roadmap](ROADMAP.md) · [Release candidates](https://github.com/Tensekai/Tensekai/releases)

MIT licensed. Developed with AI assistance under project-owner supervision.

Historical experiments, one-off benchmarks and obsolete workflows are preserved in the [December 2026 archive](https://github.com/Tensekai/Tensekai/tree/archive/branch-prune-20261227), not in the active source tree. Current runtime implementation lives in `src/`, `native/`, `engine/` and `master/`; current qualification tooling remains in `tests/` and `benchmarks/`.
