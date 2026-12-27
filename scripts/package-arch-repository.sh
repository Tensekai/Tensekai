#!/usr/bin/env bash
# Assemble a signed pacman snapshot from ascending Tensekai package versions.
# The signing key belongs to the release operator; no private export/publish.
set -euo pipefail
export LC_ALL=C
[[ $# -ge 3 && "$(id -u)" != 0 ]]
dest="$1"; fingerprint="$2"; shift 2
[[ "$dest" = /* && ! -e "$dest" && ! -L "$dest" && "$fingerprint" =~ ^[A-Fa-f0-9]{40}$ ]]
parent="$(dirname "$dest")"; [[ -d "$parent" ]]
fingerprint="$(tr a-f A-F <<< "$fingerprint")"
gpg --batch --with-colons --list-secret-keys "$fingerprint" | grep -F ":$fingerprint:" >/dev/null
tmp="$(mktemp -d "$parent/.pacman-snapshot.XXXXXXXX")"
trap 'rm -rf -- "$tmp"' EXIT
gpg --batch --armor --export "$fingerprint" > "$tmp/archive-key.asc"
gpg --batch --export "$fingerprint" > "$tmp/archive-keyring.gpg"
test -s "$tmp/archive-key.asc" && test -s "$tmp/archive-keyring.gpg"
files=();previous=""
for pkg in "$@"; do
    [[ -f "$pkg" && ! -L "$pkg" ]]
    metadata="$(bsdtar -xOf "$pkg" .PKGINFO)"
    name="$(sed -n 's/^pkgname = //p' <<< "$metadata")"
    version="$(sed -n 's/^pkgver = //p' <<< "$metadata")"
    arch="$(sed -n 's/^arch = //p' <<< "$metadata")"
    [[ "$name" == tensekai && "$arch" == x86_64 && "$version" =~ ^[0-9][A-Za-z0-9._+~-]*-[0-9]+$ ]]
    if [[ -n "$previous" ]]; then [[ "$(vercmp "$previous" "$version")" == -1 ]]; fi
    previous="$version"
    file="$tmp/$name-$version-$arch.pkg.tar.zst"
    [[ ! -e "$file" ]]
    install -m 0644 "$pkg" "$file"
    gpg --batch --yes --local-user "$fingerprint" --digest-algo SHA256 --detach-sign --output "$file.sig" "$file"
    gpgv --keyring "$tmp/archive-keyring.gpg" "$file.sig" "$file"
    files+=("$file")
done
repo-add --sign --key "$fingerprint" "$tmp/tensekai.db.tar.zst" "${files[@]}"
gpgv --keyring "$tmp/archive-keyring.gpg" "$tmp/tensekai.db.sig" "$tmp/tensekai.db"
gpgv --keyring "$tmp/archive-keyring.gpg" "$tmp/tensekai.files.sig" "$tmp/tensekai.files"
chmod -R a+rX "$tmp"; chmod 0755 "$tmp"
python3 - "$tmp" "$dest" <<'PY'
import ctypes,os,sys
libc=ctypes.CDLL(None,use_errno=True)
if libc.renameat2(-100,os.fsencode(sys.argv[1]),-100,os.fsencode(sys.argv[2]),1):
    raise OSError(ctypes.get_errno(),"pacman snapshot destination occupied or rename failed")
PY
printf '%s\n' "$dest"
