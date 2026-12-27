#!/usr/bin/env bash
# Disposable comparator images. Exact runtime PHP patch, pinned resolved base
# manifests and actual binary versions; never publish these CI images.
set -euo pipefail
cd "$(dirname "$0")/.."
[[ "${GITHUB_ACTIONS:-}" == true && $# == 3 ]]
php_version="$1";franken_version="$2";out="$3"
[[ "$php_version" =~ ^8\.[0-9]+\.[0-9]+$ && "$franken_version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
mkdir -p "$out"
php_minor="$(cut -d. -f1,2 <<< "$php_version")"
fpm="php:$php_version-fpm-trixie"
franken="dunglas/frankenphp:$franken_version-php$php_version-trixie"
installer="ghcr.io/mlocati/php-extension-installer:latest"
docker pull "$fpm"
if ! docker pull "$franken"; then
    franken="dunglas/frankenphp:$franken_version-php$php_minor-trixie"
    docker pull "$franken"
fi
docker pull "$installer"
digest(){ docker image inspect --format '{{index .RepoDigests 0}}' "$1"; }
fpm_digest="$(digest "$fpm")";franken_digest="$(digest "$franken")";installer_digest="$(digest "$installer")"
for value in "$fpm_digest" "$franken_digest" "$installer_digest"; do [[ "$value" =~ @sha256:[0-9a-f]{64}$ ]]; done
printf '%s\n' "$fpm_digest" "$franken_digest" "$installer_digest" > "$out/base-digests.txt"
for image in "$fpm_digest" "$franken_digest"; do
    test "$(docker run --rm --entrypoint php "$image" -n -r 'echo PHP_VERSION;')" = "$php_version"
done
docker build --build-arg FPM_BASE="$fpm_digest" --build-arg EXTENSION_INSTALLER="$installer_digest" -f benchmarks/comparators/FPM.Dockerfile -t tensekai-compare:fpm benchmarks/comparators
docker build --build-arg FRANKEN_BASE="$franken_digest" -f benchmarks/comparators/Franken.Dockerfile -t tensekai-compare:franken benchmarks/comparators
for arm in fpm franken; do
    image="tensekai-compare:$arm"
    docker image inspect "$image" > "$out/$arm-image.json"
    docker run --rm --entrypoint php "$image" -r 'echo PHP_VERSION,"|",PHP_ZTS,"|",implode(",",PDO::getAvailableDrivers()),"|",ini_get("opcache.jit"),"|",ini_get("opcache.jit_buffer_size"),PHP_EOL; if(!extension_loaded("Zend OPcache")||!extension_loaded("intl")||!extension_loaded("gd")||!extension_loaded("mbstring")||!in_array("mysql",PDO::getAvailableDrivers(),true)||!in_array("pgsql",PDO::getAvailableDrivers(),true))exit(1);' | tee "$out/$arm-php.txt"
    test "$(docker run --rm --entrypoint php "$image" -n -r 'echo PHP_VERSION;')" = "$php_version"
done
docker run --rm --entrypoint nginx tensekai-compare:fpm -v 2>&1 | tee "$out/nginx-version.txt"
docker run --rm --entrypoint apache2ctl tensekai-compare:fpm -v | tee "$out/apache-version.txt"
docker run --rm --entrypoint apache2ctl tensekai-compare:fpm -M | tee "$out/apache-modules.txt"
grep -q mpm_event_module "$out/apache-modules.txt"
grep -q proxy_fcgi_module "$out/apache-modules.txt"
docker run --rm --entrypoint frankenphp tensekai-compare:franken version | tee "$out/franken-version.txt"
grep -F "$franken_version" "$out/franken-version.txt"
echo TENSEKAI_COMPARATOR_IMAGE_PREFLIGHT_OK
