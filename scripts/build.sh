#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
# The default release path uses the one PGO/ThinLTO consolidated artifact.
# The legacy build is retained only for existing historical regression controls.
if [[ "${TENSEKAI_LEGACY_BUILD:-0}" == 1 ]]; then
  test -z "${TENSEKAI_CORE_ARTIFACT:-}"
  bash scripts/build-php.sh
  export PHP_CONFIG="$PWD/.build/php/bin/php-config"
  cargo build --release
  binary="$PWD/target/release/tensekai-runtime"
  cli="$PWD/.build/php/bin/php"
  license="$PWD/.build/php-${TENSEKAI_PHP_VERSION:-8.5.13}/LICENSE"
else
  if [[ -z "${TENSEKAI_CORE_ARTIFACT:-}" ]]; then
    rustup component add llvm-tools-preview
    # Pinned public official training adapter, separate from held-out workloads.
    # Never install this fixture into a user's application.
    training_ref=cd224ecd3b0ef20dbfd625c4b37e335d88efbfef
    if [[ "${TENSEKAI_PHP_VERSION:-8.5.13}" =~ ^8\.[1-4]\. ]]; then
      training_ref=848a8b0cb2ef27fcd39c4d67469482360a38351f
    fi
    if [[ ! -d _training_adapter/.git ]]; then
      test ! -e _training_adapter
      git init -q _training_adapter
      git -C _training_adapter remote add origin https://github.com/Tensekai/adapter-symfony.git
      git -C _training_adapter fetch --depth=1 origin "$training_ref"
      git -C _training_adapter checkout --detach FETCH_HEAD
    fi
    test "$(git -C _training_adapter rev-parse HEAD)" = "$training_ref"
    bash scripts/probe-product-pgo.sh
    TENSEKAI_CORE_ARTIFACT="$PWD/benchmark-results/probe-product-pgo/runtime"
  fi
  artifact="$(realpath "$TENSEKAI_CORE_ARTIFACT")"
  test "$(cat "$artifact/core-sha.txt")" = "$(git rev-parse HEAD)"
  (cd "$artifact" && sha256sum -c SHA256SUMS)
  test "$(cat "$artifact/core-feature.txt")" = probe-owner-integration
  binary="$artifact/tensekai-runtime"
  cli="$artifact/php"
  license="$artifact/PHP-LICENSE"
  chmod +x "$binary" "$cli"
  if [[ -n "${TENSEKAI_PHP_VERSION:-}" ]]; then test "$("$cli" -n -r 'echo PHP_VERSION;')" = "$TENSEKAI_PHP_VERSION"; fi
fi
ldd "$binary"
mkdir -p dist/tensekai-linux-x86_64
install -m 0555 "$cli" dist/tensekai-linux-x86_64/php-cli
(cd dist/tensekai-linux-x86_64 && sha256sum php-cli > php-cli.sha256)
install -m 0755 "$binary" dist/tensekai-linux-x86_64/tensekai-runtime
cp php.ini tensekai.toml README.md ROADMAP.md dist/tensekai-linux-x86_64/
# One public launcher; exec replaces it immediately with the selected internal binary.
bash scripts/build-master.sh
install -m 0555 target/master/release/tensekai-kami dist/tensekai-linux-x86_64/tensekai-kami
install -m 0755 scripts/tensekai dist/tensekai-linux-x86_64/tensekai


cp -r applications extensions deployment compat examples branding dist/tensekai-linux-x86_64/
# Upstream PHP before 8.5 builds OPcache as a separate Zend extension.
# Package the exact ABI-matched module from the verified SDK artifact.
if "$cli" -n -r 'exit(PHP_VERSION_ID < 80500 ? 0 : 1);'; then
  if [[ "${TENSEKAI_LEGACY_BUILD:-0}" == 1 ]]; then
    opcache="$("$PWD/.build/php/bin/php-config" --extension-dir)/opcache.so"
  else
    opcache="$artifact/opcache.so"
    (cd "$artifact"; grep -E '^[0-9a-f]{64}  opcache.so$' SHA256SUMS | sha256sum -c -)
  fi
  test -f "$opcache"
  install -m 0555 "$opcache" dist/tensekai-linux-x86_64/opcache.so
  "$cli" -n -d "zend_extension=$opcache" -r 'exit(extension_loaded("Zend OPcache") ? 0 : 1);'
fi

mkdir -p dist/tensekai-linux-x86_64/docs
cp -r docs/manual dist/tensekai-linux-x86_64/docs/
cp docs/TENSEKAI-NATIVE-ROADMAP.md dist/tensekai-linux-x86_64/docs/
mkdir -p dist/tensekai-linux-x86_64/licenses
cp "$license" dist/tensekai-linux-x86_64/licenses/PHP-LICENSE
# Preserve the separate upstream Zend notice for legacy PHP versions.
# The exact pinned texts also allow repackaging originally qualified artifacts.
php_version="$("$cli" -n -r 'echo PHP_VERSION;')"
notice_dir="dist/tensekai-linux-x86_64/licenses"
rm -f "$notice_dir/ZEND-LICENSE"
if grep -q 'The PHP License, version 3.01' "$license"; then
  if [[ -f "$(dirname "$license")/ZEND-LICENSE" ]]; then
    cp "$(dirname "$license")/ZEND-LICENSE" "$notice_dir/ZEND-LICENSE"
  elif [[ -f "$(dirname "$license")/Zend/LICENSE" ]]; then
    cp "$(dirname "$license")/Zend/LICENSE" "$notice_dir/ZEND-LICENSE"
  else
    pinned="licenses/upstream/php-$php_version"
    cmp "$license" "$pinned/LICENSE"
    test -s "$pinned/ZEND-LICENSE"
    cp "$pinned/ZEND-LICENSE" "$notice_dir/ZEND-LICENSE"
  fi
  test -s "$notice_dir/ZEND-LICENSE"
fi
cp licenses/THIRD-PARTY-NOTICES.txt "$notice_dir/THIRD-PARTY-NOTICES.txt"
cp LICENSE dist/tensekai-linux-x86_64/licenses/TENSEKAI-LICENSE
# Record dynamic system dependencies; only Zend/PHP itself is statically linked.
ldd "$binary" > dist/tensekai-linux-x86_64/system-libraries.txt
release_dir="$PWD/dist/tensekai-linux-x86_64"
rm -f "$release_dir/release-manifest.json" "$release_dir/release-manifest.sha256"
release_id="$(git rev-parse --verify HEAD)"
target/master/release/tensekai-kami installer make-manifest "$release_dir" "$release_id"
(cd "$release_dir" && sha256sum release-manifest.json > release-manifest.sha256)
tar -C dist -czf dist/tensekai-linux-x86_64.tar.gz tensekai-linux-x86_64
(cd dist && sha256sum tensekai-linux-x86_64.tar.gz > tensekai-linux-x86_64.tar.gz.sha256)
