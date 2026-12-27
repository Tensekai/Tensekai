#!/usr/bin/env bash
# Assemble an immutable local signed RPM repository snapshot. The release
# signing key is externally provisioned; never export private key material.
set -euo pipefail
export LC_ALL=C
[[ $# -ge 3 && "$(id -u)" != 0 ]]
dest="$1"; fingerprint="$2"; shift 2
[[ "$dest" = /* && ! -e "$dest" && ! -L "$dest" && "$fingerprint" =~ ^[A-Fa-f0-9]{40}$ ]]
parent="$(dirname "$dest")"; [[ -d "$parent" ]]
fingerprint="$(tr a-f A-F <<< "$fingerprint")"
gpg --batch --with-colons --list-secret-keys "$fingerprint" | grep -F ":$fingerprint:" >/dev/null
tmp="$(mktemp -d "$parent/.rpm-snapshot.XXXXXXXX")"
verify="$(mktemp -d)"
trap 'rm -rf -- "$tmp" "$verify"' EXIT
install -d -m 0755 "$tmp/Packages"
gpg --batch --armor --export "$fingerprint" > "$tmp/archive-key.asc"
gpg --batch --export "$fingerprint" > "$tmp/archive-keyring.gpg"
test -s "$tmp/archive-key.asc" && test -s "$tmp/archive-keyring.gpg"
rpm --dbpath "$verify" --initdb
rpmkeys --dbpath "$verify" --import "$tmp/archive-key.asc"
for rpmfile in "$@"; do
    [[ -f "$rpmfile" && ! -L "$rpmfile" ]]
    metadata="$(rpm -qp --qf '%{NAME}|%{VERSION}|%{RELEASE}|%{ARCH}|%{EPOCHNUM}' "$rpmfile")"
    IFS='|' read -r name version revision arch epoch <<< "$metadata"
    [[ "$name" == tensekai && "$arch" == x86_64 && "$epoch" == 0 ]]
    [[ "$version" =~ ^[0-9][A-Za-z0-9._+~]*$ && "$revision" =~ ^[0-9][A-Za-z0-9._+~]*$ ]]
    file="$tmp/Packages/$name-$version-$revision.$arch.rpm"
    [[ ! -e "$file" ]]
    install -m 0644 "$rpmfile" "$file"
    rpmsign --define '_openpgp_sign gpg' --key-id "$fingerprint" --resign "$file"
    signature="$(rpmkeys --dbpath "$verify" --checksig --verbose "$file")"
    printf '%s\n' "$signature"
    grep -Ei "signature.*$fingerprint.*: OK" <<< "$signature" >/dev/null
done
createrepo_c "$tmp"
gpg --batch --yes --local-user "$fingerprint" --digest-algo SHA256 --armor --detach-sign --output "$tmp/repodata/repomd.xml.asc" "$tmp/repodata/repomd.xml"
gpgv --keyring "$tmp/archive-keyring.gpg" "$tmp/repodata/repomd.xml.asc" "$tmp/repodata/repomd.xml"
chmod -R a+rX "$tmp"; chmod 0755 "$tmp"
python3 - "$tmp" "$dest" <<'PY'
import ctypes,os,sys
libc=ctypes.CDLL(None,use_errno=True)
if libc.renameat2(-100,os.fsencode(sys.argv[1]),-100,os.fsencode(sys.argv[2]),1):
    raise OSError(ctypes.get_errno(),"RPM snapshot destination occupied or rename failed")
PY
printf '%s\n' "$dest"
