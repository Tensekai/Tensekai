#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
root="$PWD"
version=8.5.13
prefix="$root/.build/hosting-pgo/php"
profile="$root/.build/hosting-pgo/profile"
mkdir -p "$root/.build/hosting-pgo"
mkdir -p .build
patch_id="$(sha256sum "$root/scripts/patch-mysqlnd-handle.py" | cut -d' ' -f1)"
if [[ -f "$prefix/lib/libphp.a" && -x "$prefix/bin/php-config" && -f "$prefix/.tensekai-mysqlnd-patch" && "$(cat "$prefix/.tensekai-mysqlnd-patch")" == "$patch_id" ]]; then
  echo "PHP already built: $prefix"
  exit 0
fi
rm -rf "$prefix" "$root/.build/hosting-pgo/php-$version" "$profile"
mkdir -p "$profile"
cd .build/hosting-pgo
curl -fL --retry 3 "https://www.php.net/distributions/php-$version.tar.xz" -o "php-$version.tar.xz"
echo "607602acaf0c3061818e9916ec44a058e8b3d43959a83862b9cd3ec7bf5b785f  php-$version.tar.xz" | sha256sum -c -
tar -xf "php-$version.tar.xz"
cd "php-$version"
python3 "$root/scripts/patch-mysqlnd-handle.py" "$PWD"
CFLAGS="-O2 -fprofile-generate=$profile -fprofile-update=atomic" LDFLAGS="-fprofile-generate=$profile" ./configure --prefix="$prefix" --enable-zts --enable-embed=static --disable-cgi --without-pear \
  --with-config-file-path="$prefix/etc" --with-config-file-scan-dir="$prefix/etc/conf.d" \
  --with-openssl --with-curl --with-zlib --enable-mbstring --enable-bcmath --enable-intl \
  --with-mysqli=mysqlnd --with-pdo-mysql=mysqlnd --with-pdo-pgsql --with-pgsql \
  --with-zip --enable-gd --with-jpeg --with-freetype --with-sodium --enable-exif --enable-sockets
make -j"$(nproc)"
make install
# Discard configure/build-time counters; train only on WordPress workload.
find "$profile" -name '*.gcda' -type f -delete
python3 "$root/benchmarks/wordpress_pgo_train.py" "$prefix/bin/php" "$profile"
find "$profile" -name '*.gcda' -type f -size +0c | sort > "$root/.build/hosting-pgo/profile-files.txt"
grep -q 'zend_execute.*gcda' "$root/.build/hosting-pgo/profile-files.txt"
grep -q 'zend_alloc.*gcda' "$root/.build/hosting-pgo/profile-files.txt"
make clean
# Reuse exact configured source and object paths so GCC finds its counters.
python3 - "$profile" <<'PYTHON'
import pathlib, re, sys
p=pathlib.Path("Makefile")
s=p.read_text()
s,n=re.subn(r"-fprofile-generate(?:"+re.escape("="+sys.argv[1])+r")?(?![=\w-])",lambda _:"-fprofile-use="+sys.argv[1]+" -fprofile-correction",s)
assert n>0 and "-fprofile-generate" not in s
p.write_text(s.replace("-fprofile-update=atomic",""))
PYTHON
make -j"$(nproc)" > "$root/.build/hosting-pgo/profile-build.log" 2>&1 || { tail -100 "$root/.build/hosting-pgo/profile-build.log"; exit 1; }
make install
# The final SDK must not depend on the instrumentation runtime.
test -f "$prefix/lib/libphp.a"
cp "$root/.build/hosting-pgo/profile-files.txt" "$prefix/hosting-pgo-profile-files.txt"
"$prefix/bin/php" -n -r 'echo PHP_VERSION, " ZTS=", PHP_ZTS, PHP_EOL; if (!PHP_ZTS) exit(1);'
printf '%s\n' "$patch_id" > "$prefix/.tensekai-mysqlnd-patch"
