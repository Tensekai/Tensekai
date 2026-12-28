# Quick start — Tensekai

[Manual index](README.md) · [Configuration](configuration.md) · [Madosho](madosho.md) · [Tuning](tuning.md)

For Ubuntu 24.04 and 26.04 amd64, the recommended standard service installation is the [signed APT repository](installer.md#install-from-the-signed-apt-repository). The instructions below cover a separate standalone evaluation without occupying system ports or modifying services.

## 1. Download and verify the standalone package

Use Linux x86_64 (Ubuntu 24.04 in qualification). Download the archive and checksum from [Releases](https://github.com/Tensekai/Tensekai/releases). The canonical package candidate changes the archive/config/executable names; use these commands only for that qualified package. The immutable v0.3.0-rc.1 archive retains its own matching README/commands. Do not rename native siblings or create a substitute PHP executable.

For the canonical package use the exact downloaded filenames:

```sh
sha256sum -c tensekai-linux-x86_64.tar.gz.sha256
tar -xzf tensekai-linux-x86_64.tar.gz
cd tensekai-linux-x86_64
./tensekai version
./tensekai config check tensekai.toml
./tensekai run --config tensekai.toml
```

Open http://127.0.0.1:8080/ping in another terminal/browser. Run as an unprivileged user. Keep the release manifest and its checksum; verify required shared libraries in system-libraries.txt. The archive's matching `php-cli` is for PHP CLI and Composer; the HTTP runtime is not a general-purpose PHP CLI. Keep executable, launcher and CLI in the unpacked layout.

## 2. Classic application

The private application root contains source, Composer dependencies and optionally Madosho. The public directory must be a strict child.

```text
/srv/sites/shop/
  Madosho
  vendor/
  src/
  public/
    index.php
    assets/
    admin/index.php
/etc/tensekai/shop.toml
/etc/tensekai/shop.ini
```

The following config assumes the files exist and the service account is authorized to read them. Relative paths in TOML resolve from the TOML file unless indicated.

```toml
[server]
listen = "127.0.0.1:8080"
php_threads = 4
max_inflight = 128
hosts = ["localhost"]

[application]
root = "/srv/sites/shop"
public = "public"

[php]
ini = "/etc/tensekai/shop.ini"
entrypoints = ["/index.php", "/admin/index.php"]
```

```sh
./tensekai config check /etc/tensekai/shop.toml
./tensekai run --config /etc/tensekai/shop.toml
curl -H 'Host: localhost' http://127.0.0.1:8080/
```

Classic is the default if no eligible Isekai registration is found. For static-only sites set `entrypoints = []`; this avoids initialization of PHP threads and does not require an INI. If omitted, entrypoint discovery finds bounded eligible public regular PHP files. In upload-enabled sites prefer an explicit trusted allowlist and place writable uploads outside executable paths. PHP source must never be served as a static asset.

## 3. Isekai application

Install one official public Maseki from Packagist in your application's private root, depending on the application:

```sh
# Choose one, not all three.
composer require tensekai/adapter-php:^0.3
composer require tensekai/adapter-laravel:^0.3
composer require tensekai/adapter-symfony:^0.3
```

Version v0.3.0 is published for all three packages. Follow the [PHP](https://github.com/Tensekai/adapter-php), [Laravel](https://github.com/Tensekai/adapter-laravel), or [Symfony](https://github.com/Tensekai/adapter-symfony) integration README to register neutral bootstrap and per-request handler. Use the qualified combinations, not arbitrary older framework versions. In the private application root create case-sensitive `Madosho`, no extension:

```toml
isekai = true
```

Use four owner threads or fewer, full prewarming (32 worlds by default), and enough in-flight slots (4 × 32 = 128 for the reference). Do not enable legacy callback flags merely to activate Isekai. Confirm actual registered admission in startup logs; a successful HTTP response alone does not prove Isekai. See [Madosho](madosho.md) and [tuning](tuning.md) for restrictions. A nested separate application may declare its own mode. A static asset bypasses PHP. Declare dynamic Isekai streaming paths explicitly; ordinary buffered routes do not require it.

## 4. Hosting, deploy and rollback

- `tensekai run --config PATH`: standalone loopback PHP/static server.
- `tensekai host --config MASTER_TOML`: Kami supervises site satellites; configure isolated users, site-specific PHP runtime, resource limits and protected routing. Qualified public ingress capabilities depend on the exact deployment profile.
- `tensekai serve --config EDGE_TOML`: separately configured older loopback edge. Do not interchange its schema with the worker or Kami configuration.

Use atomic application-code deployment. Classic needs appropriate OPcache timestamp handling. For Isekai, Observer replaces the relevant application generation when watched source changes; use authenticated administration rather than a public URL to trigger reset. `tensekai reset` is run from the writable application Madosho root. Keep old immutable catalog/config/INI/certificate revisions for managed rollback. A rejected managed revision must leave the last-good generation serving. Long-lived connections may hit the bounded retirement deadline.

This checkpoint is not a blanket certification of mixed public ingress, all PHP versions/extensions, or every combination of features. Read the source-backed configuration restrictions and qualify publicly reachable deployment and rollback before exposing tenants.
