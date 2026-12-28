#!/usr/bin/env bash
# Engineering native security compatibility build, never a production PGO release.
set -euo pipefail
cd "$(dirname "$0")/../.."
root="$PWD"
[[ "$(id -u)" != 0 && "$TENSEKAI_PHP_VERSION" == 8.5.14 && "$TENSEKAI_PHP_SHA256" =~ ^[0-9a-f]{64}$ ]]
prefix="$root/.build/distro-native/php"
mkdir -p "$root/.build/distro-native"
cd "$root/.build/distro-native"
cp "$TENSEKAI_PHP_SOURCE_ARCHIVE" php.tar.xz
printf '%s  php.tar.xz\n' "$TENSEKAI_PHP_SHA256" | sha256sum -c -
tar -xf php.tar.xz
cd "php-$TENSEKAI_PHP_VERSION"
python3 "$root/engine/isekai-tsrm/patch.py" "$PWD"
python3 "$root/engine/isekai-memory/patch.py" "$PWD"
python3 "$root/scripts/patch-mysqlnd-handle.py" "$PWD"
CFLAGS="-O2 -fno-lto -fPIC" CXXFLAGS="-O2 -fno-lto -fPIC" ./configure --prefix="$prefix" --enable-zts --enable-embed=static --disable-cgi --without-pear \
  --with-config-file-path="$prefix/etc" --with-config-file-scan-dir="$prefix/etc/conf.d" \
  --with-openssl --with-curl --with-zlib --enable-mbstring --enable-bcmath --enable-intl \
  --with-mysqli=mysqlnd --with-pdo-mysql=mysqlnd --with-pdo-pgsql --with-pgsql \
  --with-zip --enable-gd --with-jpeg --with-freetype --with-sodium --enable-exif --enable-sockets
make -j"$(nproc)" > "$root/.build/distro-native/php-build.log" 2>&1 || { tail -100 "$root/.build/distro-native/php-build.log"; exit 1; }
make install
cd "$root"
export PHP_CONFIG="$prefix/bin/php-config"
export CFLAGS="-O2 -fno-lto -fPIC"
export CXXFLAGS="-O2 -fno-lto -fPIC"
[[ -f Cargo.lock ]] || cargo generate-lockfile
cargo build --locked --release --bin tensekai-runtime --features probe-owner-integration
artifact="$root/.build/distro-native/artifact"
mkdir "$artifact"
cp target/release/tensekai-runtime "$artifact/tensekai-runtime"
cp "$prefix/bin/php" "$artifact/php"
cp "$root/.build/distro-native/php-$TENSEKAI_PHP_VERSION/LICENSE" "$artifact/PHP-LICENSE"
if [[ -f "$root/.build/distro-native/php-$TENSEKAI_PHP_VERSION/Zend/LICENSE" ]]; then cp "$root/.build/distro-native/php-$TENSEKAI_PHP_VERSION/Zend/LICENSE" "$artifact/ZEND-LICENSE"; fi
git rev-parse HEAD > "$artifact/core-sha.txt"
printf '%s\n' 'probe-owner-integration' > "$artifact/core-feature.txt"
printf '%s\n' "$TENSEKAI_PHP_VERSION" > "$artifact/php-version.txt"
printf '%s\n' "$TENSEKAI_PHP_SHA256" > "$artifact/php-source-sha256.txt"
printf '%s\n' 'ENGINEERING O2/ThinLTO; not PGO or production-qualified' > "$artifact/build-profile.txt"
(cd "$artifact"; sha256sum tensekai-runtime php PHP-LICENSE core-sha.txt core-feature.txt php-version.txt php-source-sha256.txt build-profile.txt > SHA256SUMS)
if [[ -f "$artifact/ZEND-LICENSE" ]]; then (cd "$artifact"; sha256sum ZEND-LICENSE >> SHA256SUMS); fi
TENSEKAI_CORE_ARTIFACT="$artifact" bash scripts/build.sh
cp "$artifact/build-profile.txt" dist/native-build-profile.txt
