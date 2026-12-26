#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
root="$PWD"
for version in 8.5.13 8.4.28; do
  if [[ "$version" == 8.5.13 ]]; then sdk="$root/.build/php"; else sdk="$root/.build/sdk-$version"; fi
  dir="$root/target/test-extensions/$version"
  mkdir -p "$dir"
  cp tests/fixtures/tensekai_test_ext/{config.m4,tensekai_test_ext.c} "$dir/"
  (
    cd "$dir"
    "$sdk/bin/phpize"
    ./configure --with-php-config="$sdk/bin/php-config" --enable-tensekai_test_ext
    make -j"$(nproc)"
    test -f modules/tensekai_test_ext.so
    "$sdk/bin/php" -n -d "extension=$dir/modules/tensekai_test_ext.so" -r 'if (!extension_loaded("tensekai_test_ext") || tensekai_test_version() !== PHP_VERSION) exit(1);'
  )
done
