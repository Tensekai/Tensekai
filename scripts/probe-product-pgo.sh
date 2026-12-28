#!/usr/bin/env bash
# Retain the original isolated probe/Classic training and add actual
# Madosho/registered-product training with separate synthetic routes.
# Never train on the held-out Laravel comparison or timed holdout endpoints.
set -euo pipefail
cd "$(dirname "$0")/.."
workspace="$PWD"
# Portable native-distro qualification uses the same training suite in a
# disposable container. Keep the normal Ubuntu profile unchanged.
native_pic=""
if [[ "${TENSEKAI_PGO_NATIVE_BUILD:-0}" == 1 ]]; then
  [[ "${GITHUB_ACTIONS:-}" == true && "${TENSEKAI_PGO_EXTERNAL_TRAIN_DB:-0}" == 1 ]]
  native_pic=" -fPIC"
  export CXXFLAGS="-O2 -fno-lto -fPIC"
  native_gcc="$(gcc -print-libgcc-file-name)"
  [[ "$native_gcc" = /* && -f "$native_gcc" ]]
  # A build-only linker option must never leak into runtime training.
  unset TENSEKAI_NATIVE_GCC_SUPPORT
else
  [[ "${TENSEKAI_PGO_EXTERNAL_TRAIN_DB:-0}" == 0 ]]
fi
cargo_native(){
  if [[ "${TENSEKAI_PGO_NATIVE_BUILD:-0}" == 1 ]]; then
    env TENSEKAI_NATIVE_GCC_SUPPORT="$native_gcc" cargo "$@"
  else
    cargo "$@"
  fi
}
version="${TENSEKAI_PHP_VERSION:-8.5.13}"
source_sha="${TENSEKAI_PHP_SHA256:-607602acaf0c3061818e9916ec44a058e8b3d43959a83862b9cd3ec7bf5b785f}"
[[ "$version" =~ ^8\.[1-6]\.[0-9]+$ && "$source_sha" =~ ^[0-9a-f]{64}$ ]]
if [[ "$version" != 8.5.13 && -z "${TENSEKAI_PHP_SHA256:-}" ]]; then
  echo "Non-default runtime requires exact upstream SHA256" >&2; exit 1
fi
root="$workspace/.build/probe-product-pgo"
prefix="$root/php"
profile="$root/gcc-profile"
rust_profile="$root/rust-profile"
results="$workspace/benchmark-results/probe-product-pgo"
test ! -e "$root" || { echo "PGO requires a clean build directory" >&2; exit 1; }
mkdir -p "$root" "$profile" "$rust_profile" "$results"
cd "$root"
if [[ -n "${TENSEKAI_PHP_SOURCE_ARCHIVE:-}" ]]; then
  cp "$TENSEKAI_PHP_SOURCE_ARCHIVE" php.tar.xz
else
  curl -fL --retry 3 "https://www.php.net/distributions/php-$version.tar.xz" -o php.tar.xz
fi
printf '%s  php.tar.xz\n' "$source_sha" | sha256sum -c -
tar -xf php.tar.xz
cd "php-$version"
python3 "$workspace/engine/isekai-tsrm/patch.py" "$PWD"
python3 "$workspace/engine/isekai-memory/patch.py" "$PWD"
python3 "$workspace/scripts/patch-mysqlnd-handle.py" "$PWD"
CFLAGS="-O2$native_pic -fprofile-generate=$profile -fprofile-update=atomic" LDFLAGS="-fprofile-generate=$profile" \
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
export CFLAGS="-O2 -fno-lto$native_pic"
core_feature=probe-owner-integration
# Legacy Zend OPcache is an ABI-matched shared module. Training must load
# the module built by this SDK, never the host PHP installation.
prepare_training_opcache(){
  unset TENSEKAI_PGO_OPCACHE_PATH
  if "$prefix/bin/php" -n -r 'exit(PHP_VERSION_ID < 80500 ? 0 : 1);'; then
    TENSEKAI_PGO_OPCACHE_PATH="$("$prefix/bin/php-config" --extension-dir)/opcache.so"
    test -f "$TENSEKAI_PGO_OPCACHE_PATH"
    "$prefix/bin/php" -n -d "zend_extension=$TENSEKAI_PGO_OPCACHE_PATH" -r 'exit(extension_loaded("Zend OPcache") ? 0 : 1);'
    export TENSEKAI_PGO_OPCACHE_PATH
  fi
}
prepare_training_opcache
# Pin a training framework independent of held-out Laravel.
mkdir -p "$root/training-vendor"
training_ref=cd224ecd3b0ef20dbfd625c4b37e335d88efbfef
training_series=8.2
if [[ "$version" =~ ^8\.[1-4]\. ]]; then
  training_ref=848a8b0cb2ef27fcd39c4d67469482360a38351f
  training_series=6.4
fi
test "$(git -C "$workspace/_training_adapter" rev-parse HEAD)" = "$training_ref"
python3 - "$root/training-vendor/composer.json" "$workspace/_training_adapter" "$version" "$training_series" <<'PYTRAIN'
import json, pathlib, sys
p=pathlib.Path(sys.argv[1]);adapter=sys.argv[2]
series=sys.argv[4]
requires={"symfony/framework-bundle":"8.2.1","tensekai/adapter-symfony":"dev-training"}
if series=="6.4":
    for component in ("framework-bundle","http-foundation","http-kernel","routing","dependency-injection","console"):
        requires["symfony/"+component]="6.4.*"
p.write_text(json.dumps({"name":"tensekai/probe-training",
    "repositories":[{"type":"path","url":adapter,"options":{"symlink":False,"versions":{"tensekai/adapter-symfony":"dev-training"}}}],
    "require":requires,
    "config":{"platform":{"php":sys.argv[3]}}}))
PYTRAIN
"$prefix/bin/php" -n "$(command -v composer)" --working-dir="$root/training-vendor" install --no-dev --no-scripts --no-interaction --prefer-dist
"$prefix/bin/php" -n "$(command -v composer)" --working-dir="$root/training-vendor" check-platform-reqs --no-dev
cp "$root/training-vendor/composer.lock" "$results/training-composer.lock"
fixture_args=()
if [[ "$training_series" != 8.2 ]]; then fixture_args+=(--framework-series "$training_series"); fi
python3 tests/symfony_native_lifecycle.py --official-only --vendor "$root/training-vendor/vendor" --export-app "$root/training-app" --output "$results/training-fixture" "${fixture_args[@]}"
python3 benchmarks/training-suite.py symfony "$root/training-suite.json"
train_owner(){
  local label="$1"
  python3 -u tests/probe_owner_integration.py "$CARGO_TARGET_DIR/release/tensekai-runtime" "$CARGO_TARGET_DIR/release/tensekai-runtime" "$prefix/bin/php" "$root/training-app" "$root/training-suite.json" "$results/$label"
}
# The held-out benchmark also uses PG but the training data is just a
# distinct bounded synthetic SELECT, not the held-out application dataset.
if [[ "${TENSEKAI_PGO_EXTERNAL_TRAIN_DB:-0}" == 1 ]]; then
  # The disposable runner owns the loopback training DB. Do not mount its
  # Docker socket into the native container or accept a mutable external DSN.
  for i in {1..60}; do pg_isready -h 127.0.0.1 -p 15432 -U tensekai_ci -d tensekai_ci && break; sleep 1; done
  PGPASSWORD=tensekai-runtime-ci-test-only psql -w -h 127.0.0.1 -p 15432 -U tensekai_ci -d tensekai_ci -Atc 'SELECT 1'
  if PGPASSWORD=deliberately-wrong psql -w -h 127.0.0.1 -p 15432 -U tensekai_ci -d tensekai_ci -Atc 'SELECT 1'; then exit 1; fi
else
  docker run -d --name tensekai-pgo-training --network host -e POSTGRES_USER=tensekai_ci -e POSTGRES_PASSWORD=tensekai-runtime-ci-test-only -e POSTGRES_DB=tensekai_ci -e 'POSTGRES_INITDB_ARGS=--auth-host=scram-sha-256 --auth-local=trust' postgres:17 -c listen_addresses=127.0.0.1 -c port=15432
  trap 'docker rm -f tensekai-pgo-training >/dev/null 2>&1 || true' EXIT
  for i in {1..60}; do docker exec tensekai-pgo-training pg_isready -h 127.0.0.1 -p 15432 -U tensekai_ci -d tensekai_ci && break; sleep 1; done
  docker exec -e PGPASSWORD=tensekai-runtime-ci-test-only tensekai-pgo-training psql -w -h 127.0.0.1 -p 15432 -U tensekai_ci -d tensekai_ci -Atc 'SELECT 1'
  if docker exec -e PGPASSWORD=deliberately-wrong tensekai-pgo-training psql -w -h 127.0.0.1 -p 15432 -U tensekai_ci -d tensekai_ci -Atc 'SELECT 1'; then exit 1; fi
fi
train_actual_product(){
  local label="$1"
  ln -sfn "$prefix/bin/php" "$CARGO_TARGET_DIR/release/php"
  python3 -u tests/stage13-pgo-actual-product.py "$CARGO_TARGET_DIR/release/tensekai-runtime" "$root/training-app" "$results/$label"
}
export TENSEKAI_PROBE_TRAIN=1
# Production candidates have an audited lock. Refuse native distribution
# qualification without it. Preserve legacy engineering fallback elsewhere.
if [[ "${TENSEKAI_PGO_NATIVE_BUILD:-0}" == 1 ]]; then
  test -f Cargo.lock && test -f master/Cargo.lock && test -f engine/isekai-memory/http/Cargo.lock
else
  if [[ ! -f Cargo.lock ]]; then cargo generate-lockfile; fi
fi
cp Cargo.lock "$results/Cargo.lock"
TENSEKAI_PGO_GCOV="$(gcc -print-file-name=libgcov.a)" cargo_native build --locked --release --bin tensekai-runtime --features "$core_feature"
python3 -u tests/classic_pgo_gate.py "$CARGO_TARGET_DIR/release/tensekai-runtime" train "$results/php-training.log"
train_owner php-ise-runs
train_actual_product php-actual-product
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
if [[ "$version" =~ ^8\.[1-4]\. ]]; then
  # Older libtool builds both PIC and non-PIC .lo variants. The product links
  # libphp.a, so verify the exact non-PIC profile and archived object, not the
  # unused PIC companion. Never copy profiles between different object variants.
  python3 - "$profile" "$results/php-use-preflight.log" "$results/php-use.log" <<'PYPROFILE'
import pathlib,re,sys
profile=pathlib.Path(sys.argv[1])
for unit in ("zend_alloc","zend_execute"):
    files=list(profile.glob("*#Zend#"+unit+".gcda"))
    assert len(files)==1 and files[0].stat().st_size>0, (unit,files)
    for log in sys.argv[2:]:
        for line in pathlib.Path(log).read_text(errors="replace").splitlines():
            if re.search(r"Zend/"+unit+r"\.c:.*profile.*not found",line):
                assert "#Zend#.libs#"+unit+".gcda" in line, line
    preflight=pathlib.Path(sys.argv[2]).read_text(errors="replace")
    assert any("-fprofile-use=" in line and ("-o Zend/"+unit+".lo") in line for line in preflight.splitlines()), unit
    print("Verified static Zend profile",unit,files[0],flush=True)
PYPROFILE
else
  if grep -E 'Zend/(zend_execute|zend_alloc)\.c:.*profile.*not found' "$results/php-use-preflight.log" "$results/php-use.log"; then exit 1; fi
fi
make install
if [[ "$version" =~ ^8\.[1-4]\. ]]; then
  for unit in zend_alloc zend_execute; do
    test -f "Zend/$unit.o"
    test "$(ar t "$prefix/lib/libphp.a" | grep -Fxc "$unit.o")" = 1
    ar p "$prefix/lib/libphp.a" "$unit.o" | cmp - "Zend/$unit.o"
    echo "Verified exact static Zend PGO archive member: $unit.o"
  done
fi
prepare_training_opcache
"$prefix/bin/php" -n -r 'if (!PHP_ZTS || PHP_VERSION !== $argv[1]) exit(1);' -- "$version"
cd "$workspace"
# Keep the PHP archive identical for Rust generate/use. A clean target avoids
# reusing the earlier binary with GCC instrumentation or its build-script flags.
export CARGO_TARGET_DIR="$root/rust-target"
RUSTFLAGS="-Cprofile-generate=$rust_profile" cargo_native build --locked --release --bin tensekai-runtime --features "$core_feature"
export LLVM_PROFILE_FILE="$rust_profile/%m-%p.profraw"
python3 -u tests/classic_pgo_gate.py "$CARGO_TARGET_DIR/release/tensekai-runtime" train "$results/rust-training.log"
train_owner rust-ise-runs
train_actual_product rust-actual-product
profdata="$(rustc --print sysroot)/lib/rustlib/$(rustc -vV | sed -n 's/^host: //p')/bin/llvm-profdata"
test -x "$profdata"
mapfile -t profiles < <(find "$rust_profile" -name '*.profraw' -type f -size +0c)
test "${#profiles[@]}" -gt 0
"$profdata" merge -o "$root/merged.profdata" "${profiles[@]}"
"$profdata" show "$root/merged.profdata" > "$results/rust-profile.txt"
RUSTFLAGS="-Cprofile-use=$root/merged.profdata" cargo_native build --locked --release --bin tensekai-runtime --features "$core_feature"
python3 -u tests/classic_pgo_gate.py "$CARGO_TARGET_DIR/release/tensekai-runtime" holdout "$results/holdout.log"
unset TENSEKAI_PROBE_TRAIN LLVM_PROFILE_FILE
# Standalone control shares the PHP PGO archive, but Rust PGO is product-only.
CARGO_TARGET_DIR="$root/control-target" cargo_native build --locked --release --manifest-path engine/isekai-memory/http/Cargo.toml
mkdir -p "$results/runtime"
cp "$CARGO_TARGET_DIR/release/tensekai-runtime" "$results/runtime/tensekai-runtime"
cp "$prefix/bin/php" "$results/runtime/php"
cp "$root/control-target/release/tensei-http-probe" "$results/runtime/tensei-http-probe"
cp "$root/php-$version/LICENSE" "$results/runtime/PHP-LICENSE"
if [[ -f "$root/php-$version/Zend/LICENSE" ]]; then cp "$root/php-$version/Zend/LICENSE" "$results/runtime/ZEND-LICENSE"; fi
printf '%s\n' "$core_feature" > "$results/runtime/core-feature.txt"
git rev-parse HEAD > "$results/runtime/core-sha.txt"
printf '%s\n' "$version" > "$results/runtime/php-version.txt"
printf '%s\n' "$source_sha" > "$results/runtime/php-source-sha256.txt"
(cd "$results/runtime"; sha256sum tensekai-runtime php tensei-http-probe PHP-LICENSE core-feature.txt core-sha.txt php-version.txt php-source-sha256.txt > SHA256SUMS)
if [[ -f "$results/runtime/ZEND-LICENSE" ]]; then (cd "$results/runtime"; sha256sum ZEND-LICENSE >> SHA256SUMS); fi
if [[ -n "${TENSEKAI_PGO_OPCACHE_PATH:-}" ]]; then
  opcache="$TENSEKAI_PGO_OPCACHE_PATH"
  nm -a "$opcache" > "$results/opcache-symbols.txt"
  nm -a --defined-only "$opcache" > "$results/opcache-defined-symbols.txt"
  if grep -Eq '[[:space:]]_tsrm_ls_cache$' "$results/opcache-defined-symbols.txt"; then
    echo "Legacy OPcache retains a private TSRM cache" >&2; exit 1
  fi
  if grep -Eq '[[:space:]]_tsrm_ls_cache$' "$results/opcache-symbols.txt"; then
    readelf --dyn-syms --wide "$results/runtime/tensekai-runtime" > "$results/runtime-dynamic-symbol-table.txt"
    awk '$4 == "TLS" && $7 != "UND" && $8 == "_tsrm_ls_cache" { found=1; print } END { exit !found }' "$results/runtime-dynamic-symbol-table.txt"
  fi
  if [[ "$version" == 8.4.* ]]; then
    nm -D "$results/runtime/tensekai-runtime" > "$results/runtime-dynamic-symbols.txt"
    grep -Eq '[[:space:]][DB][[:space:]]__jit_debug_descriptor$' "$results/runtime-dynamic-symbols.txt"
    grep -Eq '[[:space:]]T[[:space:]]__jit_debug_register_code$' "$results/runtime-dynamic-symbols.txt"
  fi
  cp "$opcache" "$results/runtime/opcache.so"
  (cd "$results/runtime"; sha256sum opcache.so >> SHA256SUMS)
fi
unset TENSEKAI_PGO_OPCACHE_PATH
sha256sum "$CARGO_TARGET_DIR/release/tensekai-runtime" "$prefix/lib/libphp.a" "$root/merged.profdata" > "$results/sha256.txt"
{ git rev-parse HEAD; gcc --version; rustc -Vv; "$PHP_CONFIG" --configure-options; } > "$results/provenance.txt"
echo TENSEKAI_PROBE_PRODUCT_PGO_BUILD_OK


