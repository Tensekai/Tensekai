#!/usr/bin/env bash
# The default keeps the reference Symfony HTTP/Classic profile. The scoped
# GitHub experiment also trains the official frameworks and native SQL paths.
set -euo pipefail
cd "$(dirname "$0")/.."
workspace="$PWD"
version=8.5.13
root="$workspace/.build/probe-product-pgo"
prefix="$root/php"
profile="$root/gcc-profile"
rust_profile="$root/rust-profile"
results="$workspace/benchmark-results/probe-product-pgo"
test ! -e "$root" || { echo "PGO requires a clean build directory" >&2; exit 1; }
mkdir -p "$root" "$profile" "$rust_profile" "$results"
cd "$root"
curl -fL --retry 3 "https://www.php.net/distributions/php-$version.tar.xz" -o php.tar.xz
echo '607602acaf0c3061818e9916ec44a058e8b3d43959a83862b9cd3ec7bf5b785f  php.tar.xz' | sha256sum -c -
tar -xf php.tar.xz
cd "php-$version"
python3 "$workspace/experiments/isekai-tsrm/patch.py" "$PWD"
python3 "$workspace/experiments/isekai-memory/patch.py" "$PWD"
python3 "$workspace/scripts/patch-mysqlnd-handle.py" "$PWD"
CFLAGS="-O2 -fprofile-generate=$profile -fprofile-update=atomic" LDFLAGS="-fprofile-generate=$profile" \
  ./configure --prefix="$prefix" --enable-zts --enable-embed=static --disable-cgi --without-pear \
  --with-config-file-path="$prefix/etc" --with-config-file-scan-dir="$prefix/etc/conf.d" \
  --with-openssl --with-curl --with-zlib --enable-mbstring --enable-bcmath --enable-intl \
  --with-mysqli=mysqlnd --with-pdo-mysql=mysqlnd --with-pdo-pgsql --with-pgsql \
  --with-zip --enable-gd --with-jpeg --with-freetype --with-sodium --enable-exif --enable-sockets
make -j"$(nproc)" > "$results/php-generate.log" 2>&1 || { tail -80 "$results/php-generate.log"; exit 1; }
make install
cd "$workspace"
export PHP_CONFIG="$prefix/bin/php-config"
export CARGO_TARGET_DIR="$root/target"
export CARGO_PROFILE_RELEASE_LTO=thin
export CFLAGS="-O2 -fno-lto"
core_feature=probe-owner-integration
paired_lto="${TENSEKAI_PGO_FRAMEWORK_ADAPTERS:-}"
mkdir -p "$root/training-vendor"
printf '%s\n' '{"name":"tensekai/probe-training","require":{"symfony/framework-bundle":"8.2.1"},"config":{"platform":{"php":"8.5.13"}}}' > "$root/training-vendor/composer.json"
"$prefix/bin/php" -n "$(command -v composer)" --working-dir="$root/training-vendor" install --no-dev --no-scripts --no-interaction --prefer-dist
cp "$root/training-vendor/composer.lock" "$results/training-composer.lock"
python3 tests/symfony_native_lifecycle.py --vendor "$root/training-vendor/vendor" --export-app "$root/training-app" --output "$results/training-fixture"
python3 benchmarks/competitive_suite.py symfony "$root/training-suite.json"
train_owner(){
  local label="$1"
  python3 -u tests/probe_owner_integration.py "$CARGO_TARGET_DIR/release/phrunner" "$CARGO_TARGET_DIR/release/phrunner" "$prefix/bin/php" "$root/training-app" "$root/training-suite.json" "$results/$label"
}
train_framework_sql(){
  local label="$1"
  if [[ -z "$paired_lto" ]]; then return; fi
  local runtime="$root/training-runtime"
  mkdir -p "$runtime"
  ln -sfn "$CARGO_TARGET_DIR/release/phrunner" "$runtime/phrunner"
  ln -sfn "$prefix/bin/php" "$runtime/php"
  bash scripts/probe-pgo-framework-training.sh "$runtime" "$results/$label" "$paired_lto"
}
export TENSEKAI_PROBE_TRAIN=1
# This repository does not currently track Cargo.lock. Resolve once, then pin
# the exact same dependency graph for both instrumented and optimized builds.
if [[ ! -f Cargo.lock ]]; then cargo generate-lockfile; fi
cp Cargo.lock "$results/Cargo.lock"
if [[ -n "$paired_lto" ]]; then
  export TENSEKAI_PGO_BRIDGE_DIR="$root/native-objects"
  mkdir -p "$TENSEKAI_PGO_BRIDGE_DIR"
  export TENSEKAI_PGO_BRIDGE_FLAGS="-fprofile-generate=$profile -fprofile-update=atomic"
fi
TENSEKAI_PGO_GCOV="$(gcc -print-file-name=libgcov.a)" cargo build --locked --release --bin phrunner --features "$core_feature"
python3 -u tests/classic_pgo_gate.py "$CARGO_TARGET_DIR/release/phrunner" train "$results/php-training.log"
train_owner php-ise-runs
train_framework_sql php-framework-training
find "$profile" -name '*.gcda' -type f -size +0c | sort > "$results/gcc-files.txt"
grep -E 'Zend.*zend_execute.*gcda' "$results/gcc-files.txt"
grep -E 'Zend.*zend_alloc.*gcda' "$results/gcc-files.txt"
if [[ -n "$paired_lto" ]]; then
  for unit in bridge isekai_wait http libpq_probe mysqlnd_handle_pool; do
    grep -E -- "-$unit\\.gcda$" "$results/gcc-files.txt"
  done
  export TENSEKAI_PGO_BRIDGE_FLAGS="-fprofile-use=$profile -fprofile-correction -Werror=missing-profile"
fi
cd "$root/php-$version"
make clean
# Retain the configure choices and paths from the instrumented compile.
python3 - "$profile" <<'PY'
import pathlib, re, sys
p = pathlib.Path("Makefile")
old = p.read_text()
pattern = r"-fprofile-generate(?:=" + re.escape(sys.argv[1]) + r")?(?![=\w-])"
new, n = re.subn(pattern, lambda _: "-fprofile-use=" + sys.argv[1] + " -fprofile-correction", old)
new = new.replace("-fprofile-update=atomic", "")
assert n > 0 and "-fprofile-generate" not in new
p.write_text(new)
PY
# Fail before completing the SDK if critical Zend profile inputs are missing.
make -j2 Zend/zend_alloc.lo Zend/zend_execute.lo > "$results/php-use-preflight.log" 2>&1 || { tail -80 "$results/php-use-preflight.log"; exit 1; }
make -j"$(nproc)" > "$results/php-use.log" 2>&1 || { tail -80 "$results/php-use.log"; exit 1; }
if grep -E 'Zend/(zend_execute|zend_alloc)\.c:.*profile.*not found' "$results/php-use-preflight.log" "$results/php-use.log"; then exit 1; fi
make install
"$prefix/bin/php" -n -r 'if (!PHP_ZTS || PHP_VERSION !== "8.5.13") exit(1);'
cd "$workspace"
# Keep the PHP archive identical for Rust generate/use. A clean target avoids
# reusing the earlier binary with GCC instrumentation or its build-script flags.
export CARGO_TARGET_DIR="$root/rust-target"
RUSTFLAGS="-Cprofile-generate=$rust_profile" cargo build --locked --release --bin phrunner --features "$core_feature"
export LLVM_PROFILE_FILE="$rust_profile/%m-%p.profraw"
python3 -u tests/classic_pgo_gate.py "$CARGO_TARGET_DIR/release/phrunner" train "$results/rust-training.log"
train_owner rust-ise-runs
train_framework_sql rust-framework-training
profdata="$(rustc --print sysroot)/lib/rustlib/$(rustc -vV | sed -n 's/^host: //p')/bin/llvm-profdata"
test -x "$profdata"
mapfile -t profiles < <(find "$rust_profile" -name '*.profraw' -type f -size +0c)
test "${#profiles[@]}" -gt 0
"$profdata" merge -o "$root/merged.profdata" "${profiles[@]}"
"$profdata" show "$root/merged.profdata" > "$results/rust-profile.txt"
if [[ -n "$paired_lto" ]]; then
  LC_ALL=C RUSTFLAGS="-Cprofile-use=$root/merged.profdata" CARGO_TARGET_DIR="$root/lto-thin" \
    /usr/bin/time -v -o "$results/thin-build.txt" cargo build --locked --release --bin phrunner --features "$core_feature"
  sha256sum "$TENSEKAI_PGO_BRIDGE_DIR/libphrunner_bridge.a" > "$results/shared-native-bridge.sha256.txt"
  LC_ALL=C RUSTFLAGS="-Cprofile-use=$root/merged.profdata" CARGO_TARGET_DIR="$root/lto-fat" CARGO_PROFILE_RELEASE_LTO=fat \
    /usr/bin/time -v -o "$results/fat-build.txt" cargo build --locked --release --bin phrunner --features "$core_feature"
  sha256sum -c "$results/shared-native-bridge.sha256.txt"
  CARGO_TARGET_DIR="$root/lto-thin"
  stat -c '%n %s' "$root"/lto-{thin,fat}/release/phrunner > "$results/lto-binary-size.txt"
  python3 -u tests/classic_pgo_gate.py "$root/lto-fat/release/phrunner" holdout "$results/fat-holdout.log"
else
  RUSTFLAGS="-Cprofile-use=$root/merged.profdata" cargo build --locked --release --bin phrunner --features "$core_feature"
fi
python3 -u tests/classic_pgo_gate.py "$CARGO_TARGET_DIR/release/phrunner" holdout "$results/holdout.log"
unset TENSEKAI_PROBE_TRAIN LLVM_PROFILE_FILE
unset TENSEKAI_PGO_BRIDGE_DIR TENSEKAI_PGO_BRIDGE_FLAGS
# Standalone control shares the PHP PGO archive, but Rust PGO is product-only.
CARGO_TARGET_DIR="$root/control-target" cargo build --release --manifest-path experiments/isekai-memory/http/Cargo.toml
mkdir -p "$results/runtime"
cp "$CARGO_TARGET_DIR/release/phrunner" "$results/runtime/phrunner"
cp "$prefix/bin/php" "$results/runtime/php"
cp "$root/control-target/release/tensei-http-probe" "$results/runtime/tensei-http-probe"
cp "$root/php-$version/LICENSE" "$results/runtime/PHP-LICENSE"
printf '%s\n' "$core_feature" > "$results/runtime/core-feature.txt"
git rev-parse HEAD > "$results/runtime/core-sha.txt"
(cd "$results/runtime"; sha256sum phrunner php tensei-http-probe PHP-LICENSE core-feature.txt core-sha.txt > SHA256SUMS)
if [[ -n "$paired_lto" ]]; then
  cp "$root/lto-fat/release/phrunner" "$results/runtime/phrunner-fat"
  (cd "$results/runtime"; sha256sum phrunner-fat >> SHA256SUMS)
fi
sha256sum "$CARGO_TARGET_DIR/release/phrunner" "$prefix/lib/libphp.a" "$root/merged.profdata" > "$results/sha256.txt"
{ git rev-parse HEAD; gcc --version; rustc -Vv; "$PHP_CONFIG" --configure-options; } > "$results/provenance.txt"
echo TENSEKAI_PROBE_PRODUCT_PGO_BUILD_OK
