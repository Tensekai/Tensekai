#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
# Separate crate: no libphp or PHP SDK.
env -u PHP_CONFIG cargo build --locked --release --manifest-path master/Cargo.toml --target-dir target/master
ldd target/master/release/tensekai-kami
mkdir -p dist/tensekai-kami-linux-x86_64
install -m 0555 target/master/release/tensekai-kami dist/tensekai-kami-linux-x86_64/tensekai-kami
install -m 0755 scripts/tensekai dist/tensekai-kami-linux-x86_64/tensekai
cp LICENSE dist/tensekai-kami-linux-x86_64/
tar -C dist -czf dist/tensekai-kami-linux-x86_64.tar.gz tensekai-kami-linux-x86_64
(cd dist && sha256sum tensekai-kami-linux-x86_64.tar.gz > tensekai-kami-linux-x86_64.tar.gz.sha256)
