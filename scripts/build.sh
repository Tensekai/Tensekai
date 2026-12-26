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
  binary="$PWD/target/release/phrunner"
  cli="$PWD/.build/php/bin/php"
  license="$PWD/.build/php-8.5.13/LICENSE"
else
  if [[ -z "${TENSEKAI_CORE_ARTIFACT:-}" ]]; then
    rustup component add llvm-tools-preview
    # Pinned public official training adapter, separate from held-out workloads.
    # Never install this fixture into a user's application.
    training_ref=ab1cf6c9452dc5c35c3d5698d962fd2f8ae699f5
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
  binary="$artifact/phrunner"
  cli="$artifact/php"
  license="$artifact/PHP-LICENSE"
  chmod +x "$binary" "$cli"
fi
ldd "$binary"
mkdir -p dist/phrunner-linux-x86_64
install -m 0555 "$cli" dist/phrunner-linux-x86_64/php-cli
(cd dist/phrunner-linux-x86_64 && sha256sum php-cli > php-cli.sha256)
install -m 0755 "$binary" dist/phrunner-linux-x86_64/phrunner
cp php.ini phrunner.toml README.md ROADMAP.md dist/phrunner-linux-x86_64/
# One public launcher; exec replaces it immediately with the selected internal binary.
bash scripts/build-master.sh
cp target/master/release/phrunner-master dist/phrunner-linux-x86_64/
rm -f dist/phrunner-linux-x86_64/saker dist/phrunner-linux-x86_64/sakerphp
rm -f dist/phrunner-linux-x86_64/saker-server dist/phrunner-linux-x86_64/saker-master
rm -f dist/phrunner-linux-x86_64/sakerserver
install -m 0755 scripts/sakerserver dist/phrunner-linux-x86_64/sakerserver
ln -sfn sakerserver dist/phrunner-linux-x86_64/tensekai


cp -r applications extensions docs deployment compat examples dist/phrunner-linux-x86_64/
mkdir -p dist/phrunner-linux-x86_64/licenses
cp "$license" dist/phrunner-linux-x86_64/licenses/PHP-LICENSE
cp LICENSE dist/phrunner-linux-x86_64/licenses/PHrunner-LICENSE
# Record dynamic system dependencies; only Zend/PHP itself is statically linked.
ldd "$binary" > dist/phrunner-linux-x86_64/system-libraries.txt
release_dir="$PWD/dist/phrunner-linux-x86_64"
rm -f "$release_dir/release-manifest.json" "$release_dir/release-manifest.sha256"
release_id="$(git rev-parse --verify HEAD)"
target/master/release/phrunner-master installer make-manifest "$release_dir" "$release_id"
(cd "$release_dir" && sha256sum release-manifest.json > release-manifest.sha256)
tar -C dist -czf dist/phrunner-linux-x86_64.tar.gz phrunner-linux-x86_64
(cd dist && sha256sum phrunner-linux-x86_64.tar.gz > phrunner-linux-x86_64.tar.gz.sha256)
