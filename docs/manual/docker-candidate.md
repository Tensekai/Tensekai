# Docker and Docker Compose

[Manual index](README.md) · [Runnable Compose example](../../examples/docker-compose/README.md)

Tensekai v0.3.0 distribution revision 2 images include the exact qualified native PHP runtime, matching
PHP CLI and OPcache. They are built on Ubuntu 24.04 for Linux amd64. They run
as uid/gid 10001 with Docker's standard security profile for Classic. A
byte-only TCP relay maps container port 8080 to the internal native
loopback listener on 6100. PHP requests are executed by Tensekai, not Nginx
or PHP-FPM. This is a single-application local-development image, not the
managed multi-satellite hosting package or production benchmark topology.

## Registry tags and prerequisites

Use Docker Engine with the Compose v2 plugin on a qualified Linux amd64 host.
The [GHCR package](https://github.com/Tensekai/Tensekai/pkgs/container/tensekai)
contains the six exact images from the [publication workflow](https://github.com/Tensekai/Tensekai/actions/runs/52264082146).
The notice-corrected revision is also public on [Docker Hub](https://hub.docker.com/r/tensekai/tensekai).
The six corrected version tags, the default revision tag, and moving aliases were verified anonymously with identical manifest digests in the [revision 2 publication workflow](https://github.com/Tensekai/Tensekai/actions/runs/52339325570). Original v0.3.0 immutable tags remain unchanged. The runtime is byte-identical; only the bundled notice inventory changed.
No registry login is required to pull. Pin the exact version tag for
reproducible local development.

| PHP | Exact image tag |
| --- | --- |
| 8.1.34 | `0.3.0-r2-php8.1.34` |
| 8.2.37 | `0.3.0-r2-php8.2.37` |
| 8.3.38 | `0.3.0-r2-php8.3.38` |
| 8.4.29 | `0.3.0-r2-php8.4.29` |
| 8.5.14 (default) | `0.3.0-r2-php8.5.14` |
| 8.6.1 | `0.3.0-r2-php8.6.1` |

Image repository: `tensekai/tensekai` (Docker Hub).
Alternatively use `ghcr.io/tensekai/tensekai` with the same tag.
`latest` and `0.3.0-r2` reference the PHP 8.5.14 corrected image at publication;
`php8.1` through `php8.6` are moving minor aliases. PHP 8.1 is upstream
end-of-life; technical compatibility is not security maintenance.
Do not use unsupported legacy PHP for public workloads. Native arm64 and
untested Docker Desktop configurations are not claimed qualified.

## 1. Try the bundled static page

```sh
docker pull tensekai/tensekai:0.3.0-r2
docker run --rm -p 127.0.0.1:8080:8080 tensekai/tensekai:0.3.0-r2
```

Open http://127.0.0.1:8080/ or use `curl -f http://127.0.0.1:8080/` in another
terminal. Expect "Tensekai is ready". Stop with Ctrl-C.

## 2. Docker Compose with a PHP application

Create a directory with the following structure. The application root is not
the web root; only `htdocs/` is public with the bundled configuration.

```text
my-app/
  compose.yaml
  Madosho
  htdocs/
    index.php
```

File `compose.yaml`:

```yaml
services:
  web:
    image: tensekai/tensekai:0.3.0-r2
    platform: linux/amd64
    ports:
      - "127.0.0.1:8080:8080"
    volumes:
      - type: bind
        source: .
        target: /var/www/tensekai
        read_only: true
```

File `Madosho`:

```toml
isekai = false
```

File `htdocs/index.php`:

```php
<?php
header('Content-Type: text/plain; charset=utf-8');
echo 'Tensekai with PHP ', PHP_VERSION, "\n";
```

From `my-app/`:

```sh
docker compose config
docker compose pull
docker compose up -d
curl -f http://127.0.0.1:8080/
docker compose exec web /opt/tensekai/php-cli -v
docker compose logs web
```

Expect the selected PHP version in the response. Edit the source on the host;
the app mount is read-only inside the container. If the application needs
writable cache/storage, configure a separate narrow writable volume outside
its public directory and grant uid/gid 10001 only the access it requires. Do
not make the whole application world-writable. If 8080 is occupied, map
`127.0.0.1:8081:8080` and access 8081 instead. Stop with
`docker compose down`.

## 3. Existing applications and custom configuration

The default site serves `/var/www/tensekai/htdocs`. For Laravel or Symfony
whose document root is `public/`, use a matching custom protected TOML:

```toml
[server]
listen = "127.0.0.1:6100"
php_threads = 2
max_inflight = 128

[application]
root = "/var/www/tensekai"
public = "public"

[php]
ini = "/etc/tensekai/php.ini"
entrypoints = ["/index.php"]
```

Keep the internal listener at 6100 for the relay. Mount that file read-only
at `/etc/tensekai/server.toml` in addition to the application root. Install
Composer dependencies using the matching PHP CLI in the deployment/build
process; no host PHP is required for serving the app. For writable app
directories, use a separate protected mount. Database connections and
credentials belong in application configuration, not the public web root
or image layer. Services such as a database can be added to the private
Compose network as separate services; do not publish their database port
unless required.

Classic works with the default Docker seccomp profile. Isekai is not enabled
by the Compose example or a Madosho file alone. Use only an eligible Maseki,
an explicit engine-version-matched qualified local-development profile and
verified Linux kernel. See [Madosho](madosho.md), [configuration](configuration.md)
and the [Isekai Docker qualification](https://github.com/Tensekai/Tensekai/actions/runs/52142032213).
Do not use privileged containers, disable seccomp or expose an unreviewed
development container to the internet. Use the native signed APT package and
qualified hosting configuration for managed public ingress.

## 4. Update, troubleshoot and verify

To change version, edit the exact image tag, pull and recreate:

```sh
docker compose pull
docker compose up -d
docker compose ps
docker compose logs --tail=100 web
```

Retain the prior image tag and app data backup if rolling back. A version tag
does not automatically change a running container. If the container cannot
start, inspect the logs, mount paths, readable application files, platform
and port ownership rather than relaxing isolation. The exact image has no
host PHP or PHP-FPM dependency. Qualification measured default-profile
static and Classic behavior and separate registered Isekai state-reset
tests for all six PHP versions. The revision-2 documented read-only bind-mount Compose
example additionally passed anonymous pulls, HTTP PHP version responses and
matching CLI checks for each of the six tags on GitHub Ubuntu Linux amd64
runners. This verifies local development, not a new production qualification.

- [Exact stable image qualification](https://github.com/Tensekai/Tensekai/actions/runs/52245784470)
- [Default-profile static and Classic on all six PHP versions](https://github.com/Tensekai/Tensekai/actions/runs/52141395898)
- [Optional Isekai profile on all six PHP versions](https://github.com/Tensekai/Tensekai/actions/runs/52142032213)
- [Release image publication](https://github.com/Tensekai/Tensekai/actions/runs/52264082146)
- [Revision-2 image publication and digest verification](https://github.com/Tensekai/Tensekai/actions/runs/52339325570)
- [Revision-2 public Docker Compose smoke: six of six versions](https://github.com/Tensekai/Tensekai/actions/runs/52344965165)
- [Original public Docker Compose smoke: six of six versions](https://github.com/Tensekai/Tensekai/actions/runs/52289493864)
