#!/usr/bin/env bash
# Disposable comparative images only. Do not change historical benchmark configs.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
ctx="$(mktemp -d)"
trap 'rm -rf "$ctx"' EXIT
cp -r "$root/benchmark-preflight/docker" "$ctx/docker"
python3 - "$ctx/docker" <<'PY'
import pathlib,sys
p=pathlib.Path(sys.argv[1])
f=p/'fpm.Dockerfile'
s=f.read_text().replace('COPY --from=composer:2','COPY --from=ghcr.io/mlocati/php-extension-installer:latest /usr/bin/install-php-extensions /usr/local/bin/install-php-extensions\nCOPY --from=composer:2')
s=s.replace('COPY docker/performance.ini','RUN install-php-extensions gd mbstring intl pdo_mysql pdo_pgsql\nCOPY docker/performance.ini')
f.write_text(s)
f=p/'franken.Dockerfile'
s=f.read_text().replace('COPY docker/performance.ini','RUN install-php-extensions gd mbstring intl pdo_mysql pdo_pgsql\nCOPY docker/performance.ini')
f.write_text(s)
f=p/'performance.ini'
s=f.read_text().replace('opcache.jit=tracing','opcache.jit=disable').replace('opcache.jit_buffer_size=64M','opcache.jit_buffer_size=0')
f.write_text(s)
PY
if [[ $# -eq 0 ]]; then set -- fpm franken native; fi
for arm in "$@"; do
    case "$arm" in fpm|franken|native) ;; *) echo 'unknown image arm' >&2; exit 1 ;; esac
    docker build -t "tensekai-competitive-$arm" -f "$ctx/docker/$arm.Dockerfile" "$ctx"
done
