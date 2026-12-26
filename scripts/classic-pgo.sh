#!/usr/bin/env bash
# Actual GCC PHP and LLVM Rust PGO for the production Classic gateway.
# This is intentionally separate from the verified Isekai snapshot build.
set -euo pipefail
cd "$(dirname "$0")/.."
workspace="$PWD"
version=8.5.13
root="$workspace/.build/classic-pgo"
prefix="$root/php"
profile="$root/gcc-profile"
rust_profile="$root/rust-profile"
results="$workspace/benchmark-results/classic-pgo"
test ! -e "$root" || { echo "PGO requires a clean build directory" >&2; exit 1; }
mkdir -p "$root" "$profile" "$rust_profile" "$results"
cd "$root"
curl -fL --retry 3 "https://www.php.net/distributions/php-$version.tar.xz" -o php.tar.xz
echo '607602acaf0c3061818e9916ec44a058e8b3d43959a83862b9cd3ec7bf5b785f  php.tar.xz' | sha256sum -c -
tar -xf php.tar.xz
cd "php-$version"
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
# This repository does not currently track Cargo.lock. Resolve once, then pin
# the exact same dependency graph for both instrumented and optimized builds.
if [[ ! -f Cargo.lock ]]; then cargo generate-lockfile; fi
cp Cargo.lock "$results/Cargo.lock"
TENSEKAI_PGO_GCOV="$(gcc -print-file-name=libgcov.a)" cargo build --locked --release --bin tensekai-runtime
python3 -u tests/classic_pgo_gate.py "$CARGO_TARGET_DIR/release/tensekai-runtime" train "$results/php-training.log"
find "$profile" -name '*.gcda' -type f -size +0c | sort > "$results/gcc-files.txt"
grep -E 'Zend.*zend_execute.*gcda' "$results/gcc-files.txt"
grep -E 'Zend.*zend_alloc.*gcda' "$results/gcc-files.txt"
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
RUSTFLAGS="-Cprofile-generate=$rust_profile" cargo build --locked --release --bin tensekai-runtime
python3 -u tests/classic_pgo_gate.py "$CARGO_TARGET_DIR/release/tensekai-runtime" train "$results/rust-training.log"
profdata="$(rustc --print sysroot)/lib/rustlib/$(rustc -vV | sed -n 's/^host: //p')/bin/llvm-profdata"
test -x "$profdata"
mapfile -t profiles < <(find "$rust_profile" -name '*.profraw' -type f -size +0c)
test "${#profiles[@]}" -gt 0
"$profdata" merge -o "$root/merged.profdata" "${profiles[@]}"
"$profdata" show "$root/merged.profdata" > "$results/rust-profile.txt"
RUSTFLAGS="-Cprofile-use=$root/merged.profdata" cargo build --locked --release --bin tensekai-runtime
python3 -u tests/classic_pgo_gate.py "$CARGO_TARGET_DIR/release/tensekai-runtime" holdout "$results/holdout.log"
sha256sum "$CARGO_TARGET_DIR/release/tensekai-runtime" "$prefix/lib/libphp.a" "$root/merged.profdata" > "$results/sha256.txt"
{ git rev-parse HEAD; gcc --version; rustc -Vv; "$PHP_CONFIG" --configure-options; } > "$results/provenance.txt"
echo TENSEKAI_CLASSIC_PGO_VERIFIED
