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
| **Kage+** | Startup-only sealed zero-source sharing and verified-zero reclamation; selected for final qualification with unchanged per-request isolation |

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

The target standard Linux installation is Tensekai as the primary web server, with Kami, a generated default virtual host and document root, and configurable satellites for additional domains. That managed package-manager installation is on the [roadmap](ROADMAP.md#compatibility-and-public-launch--next); it will not start the service automatically. The currently published release candidate can be evaluated with the standalone archive below, including the separate optional Nginx reverse-proxy configuration.

### Standalone evaluation (current release candidate)

The standalone archive already includes the PHP/Zend runtime and its matching PHP CLI; no system PHP, PHP-FPM or source compilation is required. Start with the qualified Linux x86_64 package on Ubuntu 24.04. Installing it into a private directory does **not** change Apache, Nginx, ports 80/443, the firewall, or any systemd service. No root privileges are needed for this trial.

For example, download the verified PHP 8.5.14 standalone package and checksum:

```sh
mkdir "$HOME/tensekai-8.5.14" && cd "$HOME/tensekai-8.5.14"
BASE=https://github.com/Tensekai/Tensekai/releases/download/runtime-php-8.5.14
curl -fLO "$BASE/tensekai-linux-x86_64.tar.gz"
curl -fLO "$BASE/tensekai-linux-x86_64.tar.gz.sha256"
sha256sum -c tensekai-linux-x86_64.tar.gz.sha256 && tar -xzf tensekai-linux-x86_64.tar.gz
cd tensekai-linux-x86_64
./tensekai version
```

Use a fresh directory and check the checksum before extraction. If a required shared library is missing, inspect `system-libraries.txt` and `ldd ./tensekai-runtime` on the verified package; use a supported host with matching libraries. Keep the launcher and its native siblings together.

### First configuration

Create a separate `first-run.toml` in the extracted package directory. Give the server an unused, unprivileged loopback port rather than taking over the existing HTTP(S) listeners. This example uses 6100:

```toml
[server]
listen = "127.0.0.1:6100"
php_threads = 4
max_inflight = 128

[application]
root = "applications/demo"
public = "public"

[php]
ini = "php.ini"
```

Check that port 6100 is available (no listeners should be listed), validate the configuration and start as an unprivileged user:

```sh
ss -ltn 'sport = :6100'
./tensekai config check first-run.toml
./tensekai run --config first-run.toml
```

In another terminal: `curl -f http://127.0.0.1:6100/ping`. The example runs in the foreground; stop it with Ctrl-C. A deliberate service installation is a separate administrative step.

### Optional deployment behind an existing Nginx reverse proxy

For an application in `/srv/sites/myapp` with a `public/index.php` entrypoint, an example private configuration is:

```toml
[server]
listen = "127.0.0.1:6100"
php_threads = 4
max_inflight = 128
hosts = ["app.example.com"]

[application]
root = "/srv/sites/myapp"
public = "public"

[php]
ini = "/etc/tensekai/myapp.ini"
entrypoints = ["/index.php"]
```

The referenced application and INI must exist, be readable by the service account, and the INI must be outside the application root. Copy the package INI to a separate administrator-controlled location and configure it for the site. The four-owner configuration supplies 128 prewarmed worlds for an admitted Isekai application. Start it with `./tensekai run --config /etc/tensekai/myapp.toml` after a successful config check.

Inside the **existing** Nginx virtual host for `app.example.com`, use a reverse proxy instead of the site's old PHP-FPM handler for the routes you wish to serve through Tensekai:

```nginx
location / {
    proxy_pass http://127.0.0.1:6100;
    proxy_http_version 1.1;
    proxy_set_header Connection "";
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_set_header X-Forwarded-For $remote_addr;
}
```

Nginx continues to terminate TLS and own ports 80/443. Do not expose the private backend port externally. Configure your application to trust forwarded headers only from its controlled reverse proxy, and validate the target virtual host with `nginx -t` before explicitly reloading Nginx. Existing domains and their handlers need not change. This example assumes Nginx is the public edge directly receiving clients; configure trusted intermediary proxies separately if present. Streaming paths may need route-specific proxy buffering configuration.

A reverse proxy adds a hop; benchmark that deployment separately from direct Tensekai. It does not remove the warm-start or per-request isolation model.

See the [step-by-step installation guide](docs/manual/quick-start.md), [configuration reference](docs/manual/configuration.md) and [service installation guide](docs/manual/installer.md). Official Docker images and public APT distribution are separate roadmap milestones.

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

For Laravel Isekai, the ordinary booted in-memory router is already warm. The optional Laravel route cache is supported, but compiled closure routes can add per-request work. See the [matched configuration evidence](docs/LARAVEL-ISEKAI-THROUGHPUT.md). The release candidate was selected through matched Laravel and Symfony tests against established PHP servers, with identical workload and runner conditions in each comparison. The broad Isekai SQL matrix recorded 94/96 wins against FrankenPHP Worker for actual queries at 0.5–5 ms added delay. Some short-latency Laravel paths remain slower. Classic results vary by workload. See [benchmark evidence and methodology](docs/manual/benchmarks.md), including exact source/CI links and limitations.

Isolation, native database reset, cancellation, application reload and lifecycle checks are release gates. A test suite is not a proof of universal isolation or independent security certification. Use only the qualified configuration; the first stable release and operational/security acceptance are separate milestones.

## Documentation

- [Quick start](docs/manual/quick-start.md)
- [Madosho reference](docs/manual/madosho.md) · [TOML configuration reference](docs/manual/configuration.md)
- [Performance and memory tuning](docs/manual/tuning.md) · [PHP and database pools](docs/manual/php-databases.md)
- [Full manual](docs/manual/README.md) · [CLI](docs/manual/cli.md)
- [Roadmap](ROADMAP.md) · [Release candidates](https://github.com/Tensekai/Tensekai/releases)

MIT licensed. Developed with AI assistance under project-owner supervision.

Historical experiments, one-off benchmarks and obsolete workflows are preserved in the [December 2026 archive](https://github.com/Tensekai/Tensekai/tree/archive/branch-prune-20261227), not in the active source tree. Current runtime implementation lives in `src/`, `native/`, `engine/` and `master/`; current qualification tooling remains in `tests/` and `benchmarks/`.
