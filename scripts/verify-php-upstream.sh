#!/usr/bin/env bash
# Verify the exact source tarball against the official HTTPS SHA256 and
# the pinned release-manager key for this PHP minor. Unknown keys fail closed.
set -euo pipefail
version="$1"; sha="$2"; output="$3"
[[ "$version" =~ ^8\.[1-6]\.[0-9]+$ && "$sha" =~ ^[0-9a-f]{64}$ ]]
minor="${version%.*}"
mapfile -t keys < <(jq -er --arg minor "$minor" '.minors[$minor].keys[]' packaging/php-release-policy.json)
(("${#keys[@]}" > 0))
mkdir -p "$output"
temp="$(mktemp -d)"; trap 'rm -rf "$temp"' EXIT
export GNUPGHOME="$temp/gnupg"; mkdir -m0700 "$GNUPGHOME"
for key in "${keys[@]}"; do
  [[ "$key" =~ ^[A-F0-9]{40}$ ]]
  if ! gpg --batch --keyserver hkps://keys.openpgp.org --recv-keys "$key"; then
    gpg --batch --keyserver hkps://keyserver.ubuntu.com --recv-keys "$key"
  fi
done
curl --proto '=https' -fL --retry 3 "https://www.php.net/distributions/php-$version.tar.xz" -o "$output/php.tar.xz"
curl --proto '=https' -fL --retry 3 "https://www.php.net/distributions/php-$version.tar.xz.asc" -o "$output/php.tar.xz.asc"
printf '%s  %s\n' "$sha" "$output/php.tar.xz" | sha256sum -c -
gpg --batch --status-fd=1 --verify "$output/php.tar.xz.asc" "$output/php.tar.xz" > "$output/signature-status.txt"
python3 - "$output/signature-status.txt" "${keys[@]}" <<'PY'
import pathlib,sys
allowed=set(sys.argv[2:])
lines=pathlib.Path(sys.argv[1]).read_text().splitlines()
valid=[line.split() for line in lines if line.startswith("[GNUPG:] VALIDSIG ")]
assert valid and any(s[2] in allowed or s[-1] in allowed for s in valid),"Unpinned release signer"
assert not any(x.startswith(("[GNUPG:] BADSIG","[GNUPG:] REVKEYSIG","[GNUPG:] EXPKEYSIG")) for x in lines)
PY
printf '%s\n' "$version" > "$output/php-version.txt"
printf '%s\n' "$sha" > "$output/php-source-sha256.txt"
