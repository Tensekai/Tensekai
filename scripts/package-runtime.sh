#!/usr/bin/env bash
# Package already compiled matching native HTTP runtime and ZTS CLI.
# No network or host installation. Authenticate the manifest independently.
set -euo pipefail
cd "$(dirname "$0")/.."
root="$PWD"
[[ $# -eq 1 && "$(id -u)" != 0 && "$(uname -s)" == Linux && "$(uname -m)" == x86_64 ]]
version="$1"
if [[ -n "${TENSEKAI_CORE_ARTIFACT:-}" ]]; then
    artifact="$(realpath "$TENSEKAI_CORE_ARTIFACT")"
    (cd "$artifact" && sha256sum -c SHA256SUMS)
    test "$(cat "$artifact/core-sha.txt")" = "$(git rev-parse HEAD)"
    test "$(cat "$artifact/php-version.txt")" = "$version"
    runtime="$artifact/tensekai-runtime"; cli="$artifact/php"
    opcache="$artifact/opcache.so"
else
case "$version" in
    8.5.13) runtime="$root/target/release/tensekai-runtime"; cli="$root/.build/php/bin/php" ;;
    8.4.28) runtime="$root/target/php84/release/tensekai-runtime"; cli="$root/.build/sdk-8.4.28/bin/php"; opcache="$(find "$root/.build/sdk-8.4.28" -type f -name opcache.so)" ;;
    *) echo "Unsupported packaged PHP version: $version" >&2; exit 2 ;;
esac
fi
mkdir -p "$root/dist"
tmp="$(mktemp -d "$root/dist/.runtime-$version.XXXXXXXX")"
trap 'rm -rf -- "$tmp"' EXIT
install -m 0555 "$runtime" "$tmp/runtime"
install -m 0555 "$cli" "$tmp/php-cli"
case "$version" in
    8.1.*|8.2.*|8.3.*|8.4.*)
        test -f "${opcache:-}" && test ! -L "$opcache"
        if [[ -n "${TENSEKAI_CORE_ARTIFACT:-}" ]]; then grep -Eq '^[0-9a-f]{64}  opcache\.so
# Artifact ZIPs may strip executable mode. Execute only the verified copies
# installed into the private staging directory with explicit read/execute mode.
[[ "$("$tmp/runtime" --php-version)" == "$version" ]]
"$tmp/php-cli" -n -r 'exit(PHP_SAPI === "cli" && PHP_ZTS && PHP_VERSION === $argv[1] ? 0 : 1);' -- "$version"
"$tmp/runtime" --ini-defaults > "$tmp/native-defaults.txt"
python3 - "$tmp" "$version" <<'PY'
import hashlib,pathlib,sys
p=pathlib.Path(sys.argv[1]);version=sys.argv[2]
values=dict(line.split("=",1) for line in (p/"native-defaults.txt").read_text().splitlines())
keys=("memory_limit","max_execution_time","max_input_time","max_input_vars","post_max_size",
      "upload_max_filesize","max_file_uploads","date.timezone","precision","serialize_precision",
      "display_errors","log_errors")
assert all(k in values for k in keys), "native portable defaults missing"
for k in ("display_errors","log_errors"):
    v=values[k].lower()
    assert v in ("","0","1","off","on","true","false"), (k,v)
    values[k]="On" if v in ("1","on","true") else "Off"
(p/"defaults.ini").write_text("".join(f"{k}={values[k]}\n" for k in keys))
(p/"native-defaults.txt").unlink()
def sha(name):
    return hashlib.sha256((p/name).read_bytes()).hexdigest()
legacy=(p/"opcache.so").is_file()
assert legacy==(tuple(map(int,version.split(".")[:2]))<(8,5))
(p/"manifest.toml").write_text(
    f'schema={3 if legacy else 2}\nphp_version="{version}"\narchitecture="x86_64"\n'
    f'binary_sha256="{sha("runtime")}"\ncli_sha256="{sha("php-cli")}"\n'
    f'defaults_sha256="{sha("defaults.ini")}"\n'
    +(f'opcache_sha256="{sha("opcache.so")}"\n' if legacy else ""))
(p/"manifest.sha256").write_text(f'{sha("manifest.toml")}  manifest.toml\n')
PY
"$tmp/runtime" --ini-check "$version" < "$tmp/defaults.ini"
chmod 0444 "$tmp/defaults.ini" "$tmp/manifest.toml" "$tmp/manifest.sha256"
chmod 0755 "$tmp"
dest="$root/dist/runtime-php-$version-linux-x86_64"
python3 - "$tmp" "$dest" <<'PY'
import ctypes,os,sys
libc=ctypes.CDLL(None,use_errno=True)
if libc.renameat2(-100,os.fsencode(sys.argv[1]),-100,os.fsencode(sys.argv[2]),1):
    raise OSError(ctypes.get_errno(),"runtime package destination occupied or rename failed")
PY
printf '%s\n' "$dest"
 "$artifact/SHA256SUMS"; fi
        install -m 0555 "$opcache" "$tmp/opcache.so"
        "$tmp/php-cli" -n -d "zend_extension=$tmp/opcache.so" -r 'exit(extension_loaded("Zend OPcache") && phpversion("Zend OPcache") === PHP_VERSION ? 0 : 1);'
        ;;
    *) test ! -e "${opcache:-/nonexistent}" ;;
esac
# Artifact ZIPs may strip executable mode. Execute only the verified copies
# installed into the private staging directory with explicit read/execute mode.
[[ "$("$tmp/runtime" --php-version)" == "$version" ]]
"$tmp/php-cli" -n -r 'exit(PHP_SAPI === "cli" && PHP_ZTS && PHP_VERSION === $argv[1] ? 0 : 1);' -- "$version"
"$tmp/runtime" --ini-defaults > "$tmp/native-defaults.txt"
python3 - "$tmp" "$version" <<'PY'
import hashlib,pathlib,sys
p=pathlib.Path(sys.argv[1]);version=sys.argv[2]
values=dict(line.split("=",1) for line in (p/"native-defaults.txt").read_text().splitlines())
keys=("memory_limit","max_execution_time","max_input_time","max_input_vars","post_max_size",
      "upload_max_filesize","max_file_uploads","date.timezone","precision","serialize_precision",
      "display_errors","log_errors")
assert all(k in values for k in keys), "native portable defaults missing"
for k in ("display_errors","log_errors"):
    v=values[k].lower()
    assert v in ("","0","1","off","on","true","false"), (k,v)
    values[k]="On" if v in ("1","on","true") else "Off"
(p/"defaults.ini").write_text("".join(f"{k}={values[k]}\n" for k in keys))
(p/"native-defaults.txt").unlink()
def sha(name):
    return hashlib.sha256((p/name).read_bytes()).hexdigest()
(p/"manifest.toml").write_text(
    f'schema=2\nphp_version="{version}"\narchitecture="x86_64"\n'
    f'binary_sha256="{sha("runtime")}"\ncli_sha256="{sha("php-cli")}"\n'
    f'defaults_sha256="{sha("defaults.ini")}"\n')
(p/"manifest.sha256").write_text(f'{sha("manifest.toml")}  manifest.toml\n')
PY
"$tmp/runtime" --ini-check "$version" < "$tmp/defaults.ini"
chmod 0444 "$tmp/defaults.ini" "$tmp/manifest.toml" "$tmp/manifest.sha256"
chmod 0755 "$tmp"
dest="$root/dist/runtime-php-$version-linux-x86_64"
python3 - "$tmp" "$dest" <<'PY'
import ctypes,os,sys
libc=ctypes.CDLL(None,use_errno=True)
if libc.renameat2(-100,os.fsencode(sys.argv[1]),-100,os.fsencode(sys.argv[2]),1):
    raise OSError(ctypes.get_errno(),"runtime package destination occupied or rename failed")
PY
printf '%s\n' "$dest"
