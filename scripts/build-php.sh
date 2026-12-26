#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
root="$PWD"
version="${TENSEKAI_PHP_VERSION:-8.5.13}"
source_sha="${TENSEKAI_PHP_SHA256:-607602acaf0c3061818e9916ec44a058e8b3d43959a83862b9cd3ec7bf5b785f}"
[[ "$version" =~ ^8\.[3-6]\.[0-9]+$ && "$source_sha" =~ ^[0-9a-f]{64}$ ]]
if [[ "$version" != 8.5.13 && -z "${TENSEKAI_PHP_SHA256:-}" ]]; then
  echo "Non-default runtime requires exact upstream SHA256" >&2; exit 1
fi
prefix="$root/.build/php"
mkdir -p .build
patch_id="$version:$source_sha:$(sha256sum "$root/scripts/patch-mysqlnd-handle.py" | cut -d' ' -f1)"
if [[ -f "$prefix/lib/libphp.a" && -x "$prefix/bin/php-config" && -f "$prefix/.tensekai-mysqlnd-patch" && "$(cat "$prefix/.tensekai-mysqlnd-patch")" == "$patch_id" ]]; then
  echo "PHP already built: $prefix"
  exit 0
fi
rm -rf "$prefix" "$root/.build/php-$version"
cd .build
if [[ -n "${TENSEKAI_PHP_SOURCE_ARCHIVE:-}" ]]; then
  cp "$TENSEKAI_PHP_SOURCE_ARCHIVE" "php-$version.tar.xz"
else
  curl -fL --retry 3 "https://www.php.net/distributions/php-$version.tar.xz" -o "php-$version.tar.xz"
fi
printf '%s  php-%s.tar.xz\n' "$source_sha" "$version" | sha256sum -c -
tar -xf "php-$version.tar.xz"
cd "php-$version"
python3 "$root/scripts/patch-mysqlnd-handle.py" "$PWD"
./configure --prefix="$prefix" --enable-zts --enable-embed=static --disable-cgi --without-pear \
  --with-config-file-path="$prefix/etc" --with-config-file-scan-dir="$prefix/etc/conf.d" \
  --with-openssl --with-curl --with-zlib --enable-mbstring --enable-bcmath --enable-intl \
  --with-mysqli=mysqlnd --with-pdo-mysql=mysqlnd --with-pdo-pgsql --with-pgsql \
  --with-zip --enable-gd --with-jpeg --with-freetype --with-sodium --enable-exif --enable-sockets
make -j"$(nproc)"
make install
test -f "$prefix/lib/libphp.a"
"$prefix/bin/php" -n -r 'echo PHP_VERSION, " ZTS=", PHP_ZTS, PHP_EOL; if (!PHP_ZTS || PHP_VERSION !== $argv[1]) exit(1);' -- "$version"
printf '%s\n' "$patch_id" > "$prefix/.tensekai-mysqlnd-patch"
