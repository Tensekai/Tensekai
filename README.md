<div align="center">
  <h1><img src="branding/tensekai-mark.png" width="176" height="176" alt="Tensekai — three isolated execution layers, orbital streams and segmented targeting ring"><br>TENSEKAI</h1>
  <p><strong>転世界</strong></p>
  <p><strong>Another World. Another Level of Performance.</strong></p>
  <p>Reincarnate · Isolate · Execute</p>

  [![License: MIT](https://img.shields.io/badge/License-MIT-D4A017?style=flat-square)](LICENSE)
  [![Rust](https://img.shields.io/badge/Server-Rust-0F1113?style=flat-square)](https://www.rust-lang.org/)
  [![PHP](https://img.shields.io/badge/Runtime-PHP%20%2F%20Zend-2FB7A7?style=flat-square)](https://www.php.net/)
  [![Status](https://img.shields.io/badge/Status-Beta-D4A017?style=flat-square)](https://github.com/Tensekai/Tensekai/releases)

  [Releases](https://github.com/Tensekai/Tensekai/releases) · [CI and tests](https://github.com/Tensekai/Tensekai/actions) · [Roadmap](ROADMAP.md) · [Brand assets](branding/TENSEKAI.md)
</div>

## A web server, a PHP runtime, a different world

Tensekai is an open-source web server and reverse proxy written in Rust, with an embedded PHP/Zend runtime. It serves static content directly, supports ordinary PHP applications without PHP-FPM, and adds an isolated, prewarmed execution model for compatible applications.

**One runtime. Two modes.** Classic follows the normal PHP request lifecycle. Isekai reuses an initialized application baseline while restoring private request state before the Isekai can be reused. Compatible database I/O can suspend a Fiber, allowing another Isekai to make progress on the same owner thread. No automatic HTTP response caching is required.

**Beta:** Tensekai remains in beta until v1.0.0 and is available for evaluation on the exact qualified release. This is not a claim of independent security certification or suitability for arbitrary production workloads. See [release security review](docs/manual/release-security-review.md).

**Start here:** [Installation and first configuration](#get-started) · [Operational manual](docs/manual/README.md) · [v0.3.0 downloads](https://github.com/Tensekai/Tensekai/releases/tag/v0.3.0) · [Security reporting](SECURITY.md).

## Classic mode

Classic is an ordinary PHP lifecycle with an embedded PHP/Zend runtime rather than a separate PHP-FPM process. Rust serves static files directly and handles HTTP; dynamic requests start and end their PHP request lifecycle normally. Existing PHP applications and WordPress do not normally need an adapter. Compatible native database pools and the HTTP implementation reduce overhead without requiring persistent application objects.

### Classic benchmark — requests per second

Tensekai leads all three listed implementations on **14/14 measured paths** in this matrix. See the methodology below.

| Framework | Workload | DB delay | Tensekai | Nginx/FPM | Apache/FPM | FrankenPHP Classic |
|---|---|---|---:|---:|---:|---:|
| Laravel | No SQL | — | 🟢 362 | 355 | 342 | 307 |
| Laravel | mysql Read | 5 ms | 🟢 159 | 98 | 95 | 99 |
| Laravel | mysql Search | 5 ms | 🟢 160 | 96 | 98 | 97 |
| Laravel | mysql CRUD | 5 ms | 🟢 59 | 48 | 48 ⚠ | 48 |
| Laravel | postgres Read | 5 ms | 🟢 98 | 65 | 64 | 64 |
| Laravel | postgres Search | 5 ms | 🟢 98 | 65 | 64 | 63 |
| Laravel | postgres CRUD | 5 ms | 🟢 40 | 33 | 33 ⚠ | 33 |
| Symfony | No SQL | — | 🟢 3,028 | 2,629 | 2,286 | 2,713 |
| Symfony | mysql Read | 5 ms | 🟢 343 | 146 | 145 | 144 |
| Symfony | mysql Search | 5 ms | 🟢 336 | 145 | 143 | 142 |
| Symfony | mysql CRUD | 5 ms | 🟢 74 | 57 | 57 ⚠ | 57 |
| Symfony | postgres Read | 5 ms | 🟢 339 | 113 | 114 | 112 |
| Symfony | postgres Search | 5 ms | 🟢 333 | 112 | 113 | 112 |
| Symfony | postgres CRUD | 5 ms | 🟢 104 | 65 | 64 | 63 |

## Isekai mode (異世界 · another world)

An Isekai is a separate prewarmed PHP execution context: a Fiber with its own request context. Eligible applications separate neutral bootstrap from request handling using a Maseki adapter. The application and normal router stay initialized; every request runs its own handler and mutable request state is restored before reuse. During eligible database waits the Fiber can yield so other Isekai on its owner can make progress. Kage+ reduces restoration memory sharing immutable source pages, not mutable user state. The frozen Kage+ decision reduced proportional memory by approximately 41% in the 128-Isekai Laravel replication while pooled NoSQL and SQL throughput remained within 1%; two individual timing blocks failed the strict gate and the owner accepted that exact performance tradeoff. [Decision and evidence](docs/benchmark-evidence/2026-12-28/kage-plus-performance-decision.md).

### Isekai benchmark — requests per second

Tensekai leads FrankenPHP Worker on **48/50 measured paths**. The two 0.5 ms added-latency Laravel/MySQL read and search paths are slower. All Tensekai responses were valid. This comparison does not claim superiority over all persistent PHP runtimes.

| Framework | Workload | DB delay | Tensekai | FrankenPHP Worker | RoadRunner |
|---|---|---|---:|---:|---:|
| Laravel | No SQL | — | 🟢 9,767 | 3,454 | — |
| Laravel | mysql Read | 0.5 ms | 🔴 1,567 | 2,150 | — |
| Laravel | mysql Search | 0.5 ms | 🔴 2,060 | 2,127 | — |
| Laravel | mysql CRUD | 0.5 ms | 🟢 1,337 | 566 | — |
| Laravel | mysql Read | 1 ms | 🟢 1,483 | 1,429 | — |
| Laravel | mysql Search | 1 ms | 🟢 1,925 | 1,405 | — |
| Laravel | mysql CRUD | 1 ms | 🟢 1,206 | 306 | — |
| Laravel | mysql Read | 2 ms | 🟢 1,344 | 842 | — |
| Laravel | mysql Search | 2 ms | 🟢 1,746 | 830 | — |
| Laravel | mysql CRUD | 2 ms | 🟢 1,088 | 177 | — |
| Laravel | mysql Read | 5 ms | 🟢 1,427 | 366 | — |
| Laravel | mysql Search | 5 ms | 🟢 1,774 | 365 | — |
| Laravel | mysql CRUD | 5 ms | 🟢 849 | 75 | — |
| Laravel | postgres Read | 0.5 ms | 🟢 1,826 | 1,586 | — |
| Laravel | postgres Search | 0.5 ms | 🟢 2,307 | 1,497 | — |
| Laravel | postgres CRUD | 0.5 ms | 🟢 1,413 | 448 | — |
| Laravel | postgres Read | 1 ms | 🟢 1,266 | 1,016 | — |
| Laravel | postgres Search | 1 ms | 🟢 1,657 | 982 | — |
| Laravel | postgres CRUD | 1 ms | 🟢 863 | 159 | — |
| Laravel | postgres Read | 2 ms | 🟢 1,037 | 565 | — |
| Laravel | postgres Search | 2 ms | 🟢 1,348 | 554 | — |
| Laravel | postgres CRUD | 2 ms | 🟢 867 | 130 | — |
| Laravel | postgres Read | 5 ms | 🟢 1,484 | 249 | — |
| Laravel | postgres Search | 5 ms | 🟢 1,567 | 248 | — |
| Laravel | postgres CRUD | 5 ms | 🟢 671 | 55 | — |
| Symfony | No SQL | — | 🟢 26,966 | 10,601 | — |
| Symfony | mysql Read | 0.5 ms | 🟢 4,142 | 1,240 | — |
| Symfony | mysql Search | 0.5 ms | 🟢 3,711 | 1,177 | — |
| Symfony | mysql CRUD | 0.5 ms | 🟢 1,880 | 488 | — |
| Symfony | mysql Read | 1 ms | 🟢 2,703 | 695 | — |
| Symfony | mysql Search | 1 ms | 🟢 2,536 | 680 | — |
| Symfony | mysql CRUD | 1 ms | 🟢 1,139 | 199 | — |
| Symfony | mysql Read | 2 ms | 🟢 4,211 | 374 | — |
| Symfony | mysql Search | 2 ms | 🟢 3,694 | 370 | — |
| Symfony | mysql CRUD | 2 ms | 🟢 1,773 | 145 | — |
| Symfony | mysql Read | 5 ms | 🟢 3,166 | 154 | — |
| Symfony | mysql Search | 5 ms | 🟢 2,899 | 151 | — |
| Symfony | mysql CRUD | 5 ms | 🟢 1,069 | 59 | — |
| Symfony | postgres Read | 0.5 ms | 🟢 2,524 | 175 | — |
| Symfony | postgres Search | 0.5 ms | 🟢 2,364 | 157 | — |
| Symfony | postgres CRUD | 0.5 ms | 🟢 1,477 | 145 | — |
| Symfony | postgres Read | 1 ms | 🟢 2,588 | 194 | — |
| Symfony | postgres Search | 1 ms | 🟢 2,475 | 175 | — |
| Symfony | postgres CRUD | 1 ms | 🟢 1,682 | 153 | — |
| Symfony | postgres Read | 2 ms | 🟢 4,591 | 210 | — |
| Symfony | postgres Search | 2 ms | 🟢 4,311 | 197 | — |
| Symfony | postgres CRUD | 2 ms | 🟢 2,980 | 129 | — |
| Symfony | postgres Read | 5 ms | 🟢 3,031 | 113 | — |
| Symfony | postgres Search | 5 ms | 🟢 2,887 | 113 | — |
| Symfony | postgres CRUD | 5 ms | 🟢 1,606 | 64 | — |
| Laravel (RoadRunner comparison) | No SQL | — | 🟢 16,481 | 5,079 | 2,605 |
| Laravel (RoadRunner comparison) | mysql Read | 5 ms | 🟢 1,590 | 365 | 356 |
| Laravel (RoadRunner comparison) | mysql Search | 5 ms | 🟢 1,888 | 362 | 354 |
| Laravel (RoadRunner comparison) | mysql CRUD | 5 ms | 🟢 874 | 76 | 75 |
| Laravel (RoadRunner comparison) | postgres Read | 5 ms | 🟢 1,255 | 238 | 230 |
| Laravel (RoadRunner comparison) | postgres Search | 5 ms | 🟢 1,430 | 235 | 228 |
| Laravel (RoadRunner comparison) | postgres CRUD | 5 ms | 🟢 641 | 54 | 53 |

The seven RoadRunner rows use three of five supplemental Laravel Isekai jobs from [CI 52241407212](https://github.com/Tensekai/Tensekai/actions/runs/52241407212) and compare the named configurations only. A dash means the competitor was not in that particular comparison; it is not an estimated result. The other two jobs examine Cairo database reset; the source run includes all configurations, whose isolation contracts differ. This table is a selection, not a universal ranking; see the [complete supplemental evidence](docs/benchmark-evidence/2026-12-28/SUPPLEMENTAL.md).

### Benchmark methodology

The frozen candidate `94bfb2e3c7aabfb1c1f5734f1cc2419aa1bdbd44` ran PHP 8.5.14, C64 and four counterbalanced repetitions with two server CPUs, a separate load CPU and a separate database CPU per job. The application paths, fixture and versions were matched within each job; **numbers from different jobs or runner CPU models are not directly comparable**. All RPS count validated successful responses; 🟢 highest RPS in the listed comparison, 🔴 lower RPS, ⚠ comparator errors (retained in raw evidence). The SQL latency is an additional imposed delay. NoSQL means no database access. The results cover these tested configurations, not every server or deployment.

[Exact CI (36/36 jobs)](https://github.com/Tensekai/Tensekai/actions/runs/52237442682) · [Full results, PSS and latency, raw verified summaries](docs/benchmark-evidence/2026-12-28/FINAL-MATCHED.md) · [Methodology](docs/manual/benchmarks.md).

## Why Tensekai?

Inspired by Japanese isekai anime, where a character is reincarnated into another world, Tensekai imagines each PHP request entering its own Isekai. The request completes its journey; its Isekai is renewed for the next request. The name combines the imagery of reincarnation and worlds in the creative kanji 転世界.

| Name | Meaning |
|---|---|
| **Tensekai** (転世界) | The whole server and runtime |
| **Isekai** (異世界) | An isolated PHP execution context, with its own context and Fiber |
| **Tensei** (転生) | Request admission, execution and renewal of the Isekai |
| **Kami** (神) | The supervisor that manages Sekai and application lifecycles |
| **Sekai** (世界) | A managed, isolated hosting space (site/satellite), with its own domain(s), worker identity and resource limits. Distinct from an Isekai execution context. |
| **Kamisho** (神書) | Kami’s protected server-wide TOML configuration (`master.toml` in the published v0.3.0 packages) |
| **Madosho** (魔導書) | The private application configuration file, with no extension |
| **Madosho.rules** | Optional HTTP rewrite and cache rules for an application |
| **Maseki** (魔石) | Official PHP application adapters, the magic stones that connect frameworks to Isekai |
| **Kage** (影) | Read-only shared shadow restoration pages, with writable state kept private |
| **Kage+** | Startup-only sealed zero-source sharing and verified-zero reclamation; default in the frozen candidate, with unchanged per-request isolation |

[Runtime glossary](docs/manual/runtime-glossary.md) · [How Tensekai works](docs/manual/runtime-architecture.md).

## Choose your mode

| | Classic | Isekai |
|---|---|---|
| PHP lifecycle | Fresh request lifecycle | Prewarmed Isekai; mandatory restoration |
| Application changes | Normally none | Compatible Maseki and Madosho |
| Concurrency | PHP owner threads | Owner threads + Isekai, cooperative eligible SQL waits |
| Good starting point | Ordinary PHP applications and WordPress | Qualified Laravel, Symfony and framework-free PHP applications on the matching runtime |

A single site can serve ordinary PHP, static assets and separate Isekai applications; admission is checked per eligible entrypoint. A streaming route has to be explicitly declared in Madosho for Isekai; ordinary Classic streaming and static file delivery do not require this declaration. See the manual for qualified configuration limits.

## Get started

The standard Linux installation is Tensekai as the primary web server, with Kami, a generated default virtual host and document root, and configurable Sekai (managed sites) for additional domains. The signed Tensekai APT repository now provides the qualified **v0.3.0** package (distribution revision `0.3.0-2`) (PHP 8.5.14) for Ubuntu 24.04 LTS (noble) and 26.04 LTS (resolute) on amd64. Installation does not start the service automatically. The [notice-corrected distribution revision](https://github.com/Tensekai/Tensekai/releases/tag/dist-v0.3.0-r2) provides signed-checksum standalone, AppImage, RPM and Arch artifacts without changing the originally published v0.3.0 payload. Inclusion in official distribution package repositories is separate.

### Ubuntu APT installation

Install from the signed project APT repository in two commands (Ubuntu 24.04 or 26.04, amd64, with `curl` available):

```sh
curl -fsSLo install.sh https://tensekai.dev/install.txt
sudo bash install.sh
```

The first command downloads a reviewable script; inspect it before running it as root. It checks the OS and architecture, pins the archive signing key, refuses conflicting configuration and installs through APT without starting the service. [Automated first-install and repeat-install proof](https://github.com/Tensekai/Tensekai/actions/runs/52318066683). See the [manual APT installation guide](docs/manual/installer.md#advanced-manual-setup) for individual commands and updates.

Review port availability and the generated configuration before explicitly starting the service with `sudo systemctl start tensekai.service`. For native HTTPS and additional virtual hosts, see the [TLS manual](docs/manual/tls.md) and [configuration reference](docs/manual/configuration.md). The APT channel is hosted by Tensekai, not the official Ubuntu archive.

### Docker and Docker Compose

For a single trusted local PHP application, the registry image includes the native runtime and matching PHP CLI. See the [Docker installation and Compose guide](docs/manual/docker-candidate.md) and [runnable example](examples/docker-compose/README.md). Use the [Docker Hub](https://hub.docker.com/r/tensekai/tensekai) channel. The default revision-2 tag was pulled again on 1 January 2027; see the [original registry qualification](https://github.com/Tensekai/Tensekai/actions/runs/52339325570) for the recorded image digests. Native Linux amd64 is the qualified architecture. Start with `docker pull tensekai/tensekai:0.3.0-r2` (PHP 8.5.14). The notice correction retains the original runtime bytes; the original immutable tags remain available. The [revision-2 Compose smoke test](https://github.com/Tensekai/Tensekai/actions/runs/52344965165) anonymously pulled all six exact PHP images and verified the documented example.

For a local PHP project with an `htdocs/index.php` and a `Madosho` containing `isekai = false`, place this `compose.yaml` in the project root:

```yaml
services:
  web:
    image: tensekai/tensekai:0.3.0-r2
    platform: linux/amd64
    ports:
      - "127.0.0.1:8080:8080"
    volumes:
      - .:/var/www/tensekai:ro
```

```sh
docker compose up -d
curl -f http://127.0.0.1:8080/
docker compose down
```

The [complete example](examples/docker-compose/) contains all three files. The original example was [tested with all six public PHP images](https://github.com/Tensekai/Tensekai/actions/runs/52289493864).

### Standalone evaluation (v0.3.0)

The standalone archive already includes the PHP/Zend runtime and its matching PHP CLI; no system PHP, PHP-FPM or source compilation is required. Start with the qualified Linux x86_64 package on Ubuntu 24.04. Installing it into a private directory does **not** change Apache, Nginx, ports 80/443, the firewall, or any systemd service. No root privileges are needed for this trial.

For example, download the verified PHP 8.5.14 standalone package and checksum:

```sh
mkdir "$HOME/tensekai-8.5.14" && cd "$HOME/tensekai-8.5.14"
BASE=https://github.com/Tensekai/Tensekai/releases/download/dist-v0.3.0-r2
curl -fLO "$BASE/tensekai-linux-x86_64.tar.gz"
curl -fLO "$BASE/SHA256SUMS"
curl -fLO "$BASE/SHA256SUMS.asc"
curl -fLO "$BASE/archive-keyring.gpg"
test "$(gpg --show-keys --with-colons archive-keyring.gpg | awk -F: '$1=="fpr"{print $10;exit}')" = E838057B812A0773D5804EA58302BE8D184F49AD && \
gpgv --keyring "$PWD/archive-keyring.gpg" SHA256SUMS.asc SHA256SUMS && \
sha256sum --ignore-missing -c SHA256SUMS && tar -xzf tensekai-linux-x86_64.tar.gz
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

The referenced application and INI must exist, be readable by the service account, and the INI must be outside the application root. Copy the package INI to a separate administrator-controlled location and configure it for the site. The four-owner configuration supplies 128 prewarmed Isekai for an admitted Isekai application. Start it with `./tensekai run --config /etc/tensekai/myapp.toml` after a successful config check.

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

See the [step-by-step installation guide](docs/manual/quick-start.md), [configuration reference](docs/manual/configuration.md) and [service installation guide](docs/manual/installer.md). The signed APT and public Docker channels are available.

For a supported framework, install the official Composer package and follow its integration guide. Put this file in the private application root, not the web document root:

**Madosho**
```toml
isekai = true
```

Choose the relevant public Composer package (0.3 series):

| Maseki | Install | Registry |
|---|---|---|
| [Laravel](https://github.com/Tensekai/adapter-laravel) | `composer require tensekai/adapter-laravel:^0.3.1` | [Packagist](https://packagist.org/packages/tensekai/adapter-laravel) |
| [Symfony](https://github.com/Tensekai/adapter-symfony) | `composer require tensekai/adapter-symfony:^0.3` | [Packagist](https://packagist.org/packages/tensekai/adapter-symfony) |
| [Framework-free PHP](https://github.com/Tensekai/adapter-php) | `composer require tensekai/adapter-php:^0.3` | [Packagist](https://packagist.org/packages/tensekai/adapter-php) |

Each adapter has a published release in the 0.3 series and the main development branch. Use the actual tested framework/runtime combinations in its integration README.

The actual eligible Composer package and entrypoint are required; the file alone does not make arbitrary PHP applications safe to run in Isekai.

## Performance and verification boundary

The default embedded PHP release is 8.5.14. PHP 8.3, 8.4, 8.5 and 8.6 remain upstream-supported as of 1 January 2027. PHP 8.1 and 8.2 builds are archival compatibility options, not maintained upstream security branches. Use a currently supported minor and its latest qualified security patch. [PHP support policy](https://www.php.net/supported-versions.php).

For Laravel Isekai, the ordinary booted in-memory router is already warm. Optional route caching is supported but compiled closure routes may add work. [Matched router evidence](docs/LARAVEL-ISEKAI-THROUGHPUT.md).

The exact candidate passed all functional, isolation, dependency, PHP-minor, Docker and native packaging gates in [qualification CI](https://github.com/Tensekai/Tensekai/actions/runs/52227878526); one Kage+ timing gate was not green. The [replication report](https://github.com/Tensekai/Tensekai/actions/runs/52233508078) and [final qualification decision](docs/benchmark-evidence/2026-12-28/kage-plus-performance-decision.md) document the approved performance-only exception. No security gate was waived. The final benchmark proof succeeded in [the 36-job CI](https://github.com/Tensekai/Tensekai/actions/runs/52237442682). A test suite is not proof of universal isolation or independent security certification; use qualified configurations and test your application. The signed Ubuntu APT channel, six public Docker images, three Packagist adapters and [v0.3.0 release bundle](https://github.com/Tensekai/Tensekai/releases/tag/v0.3.0) are published. Downloadable native packages do not imply registration in official distribution archives.

## Documentation

- [Quick start](docs/manual/quick-start.md)
- [Madosho reference](docs/manual/madosho.md) · [TOML configuration reference](docs/manual/configuration.md)
- [Performance and memory tuning](docs/manual/tuning.md) · [PHP and database pools](docs/manual/php-databases.md)
- [Full manual](docs/manual/README.md) · [CLI](docs/manual/cli.md) · [Source tree guide](docs/SOURCE-LAYOUT.md)
- [Roadmap](ROADMAP.md) · [Release candidates](https://github.com/Tensekai/Tensekai/releases)

Original Tensekai core: MIT. Distributed binaries incorporate PHP, Zend Engine and other components under their respective licenses. See [third-party notices and distribution erratum](docs/THIRD-PARTY-NOTICES.md). Developed with AI assistance under project-owner supervision.

Historical experiments, one-off benchmarks and obsolete workflows are preserved in the [December 2026 archive](https://github.com/Tensekai/Tensekai/tree/archive/branch-prune-20261227), not in the active source tree. Current runtime implementation lives in `src/`, `native/`, `engine/` and `master/`; current qualification tooling remains in `tests/` and `benchmarks/`.


This product includes PHP software, freely available from <http://www.php.net/software/>.

The Zend Engine is freely available at http://www.zend.com.
