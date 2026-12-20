#!/usr/bin/env bash
# Fetch exactly the qualified Isekai benchmark runtime, never a fallback.
set -euo pipefail
: "${GH_TOKEN:?GitHub token with actions:read required}"
dest="${1:?destination directory required}"
manifest="$(dirname "$(realpath "$0")")/isekai-canonical.json"
readarray -t fields < <(python3 - "$manifest" <<'PY'
import json,sys
m=json.load(open(sys.argv[1]))
for key in ('repository','artifact_id','artifact_sha256','core_source','adapter_source'):
    print(m[key])
PY
)
[[ "$(uname -s):$(uname -m)" == Linux:x86_64 ]]
[[ ! -e "$dest" ]] || { echo "Refusing to reuse existing runtime: $dest" >&2; exit 1; }
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
curl --fail --silent --show-error --location --retry 3 \
  -H "Authorization: Bearer $GH_TOKEN" -H "Accept: application/vnd.github+json" \
  "https://api.github.com/repos/${fields[0]}/actions/artifacts/${fields[1]}/zip" -o "$tmp/runtime.zip"
printf '%s  %s\n' "${fields[2]}" "$tmp/runtime.zip" | sha256sum -c -
unzip -q "$tmp/runtime.zip" -d "$tmp/runtime"
(
  cd "$tmp/runtime"
  sha256sum -c SHA256SUMS
  test "$(cat core-source.txt)" = "${fields[3]}"
  test "$(cat adapter-source.txt)" = "${fields[4]}"
  grep -Fx 'realpath_cache_size=4M' cache-profile.ini
  grep -Fx 'realpath_cache_ttl=120' cache-profile.ini
  chmod 0755 tensei-http-probe php
  ./php -n -r 'if (PHP_VERSION !== "8.5.13" || !PHP_ZTS) exit(1);'
)
mkdir -p "$(dirname "$dest")"
mv "$tmp/runtime" "$dest"
