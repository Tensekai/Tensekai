#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
root="$PWD"
version=8.5.13
prefix="$root/.build/hosting-opt/php"
mkdir -p .build/hosting-opt
patch_id="$(sha256sum "$root/scripts/patch-mysqlnd-handle.py" | cut -d' ' -f1)"
if [[ -f "$prefix/lib/libphp.a" && -x "$prefix/bin/php-config" && -f "$prefix/.tensekai-mysqlnd-patch" && "$(cat "$prefix/.tensekai-mysqlnd-patch")" == "$patch_id" ]]; then
  echo "PHP already built: $prefix"
  exit 0
fi
rm -rf "$prefix" "$root/.build/hosting-opt/php-$version"
cd .build/hosting-opt
curl -fL --retry 3 "https://www.php.net/distributions/php-$version.tar.xz" -o "php-$version.tar.xz"
echo "607602acaf0c3061818e9916ec44a058e8b3d43959a83862b9cd3ec7bf5b785f  php-$version.tar.xz" | sha256sum -c -
tar -xf "php-$version.tar.xz"
cd "php-$version"
python3 "$root/scripts/patch-mysqlnd-handle.py" "$PWD"
export CFLAGS="-O3 -g -flto=auto" LDFLAGS="-flto=auto"
./configure --prefix="$prefix" --enable-zts --enable-embed=static --disable-cgi --without-pear \
  --with-config-file-path="$prefix/etc" --with-config-file-scan-dir="$prefix/etc/conf.d" \
  --with-openssl --with-curl --with-zlib --enable-mbstring --enable-bcmath --enable-intl \
  --with-mysqli=mysqlnd --with-pdo-mysql=mysqlnd --with-pdo-pgsql --with-pgsql \
  --with-zip --enable-gd --with-jpeg --with-freetype --with-sodium --enable-exif --enable-sockets
# Keep JIT VM labels local to their translation units.
printf '\nZend/zend_execute.lo ext/opcache/jit/zend_jit_vm_helpers.lo: CFLAGS += -fno-lto\nZend/zend_execute.lo ext/opcache/jit/zend_jit_vm_helpers.lo: CFLAGS_CLEAN += -fno-lto\n' >> Makefile
make -j"$(nproc)"
make install
test -f "$prefix/lib/libphp.a"
"$prefix/bin/php" -n -r 'echo PHP_VERSION, " ZTS=", PHP_ZTS, PHP_EOL; if (!PHP_ZTS) exit(1);'
printf '%s\n' "$patch_id" > "$prefix/.tensekai-mysqlnd-patch"
