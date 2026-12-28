#!/usr/bin/env bash
# Generate a local signed APT snapshot. No publishing or private-key export.
# Sign with an externally provisioned GPG key identified by full fingerprint.
set -euo pipefail
[[ $# -ge 4 && "$(id -u)" != 0 ]]
dest="$1"; suite="$2"; fingerprint="$3"; shift 3
[[ "$suite" =~ ^[a-z][a-z0-9-]{0,31}$ && "$fingerprint" =~ ^[A-Fa-f0-9]{40}$ ]]
[[ "$dest" = /* && ! -e "$dest" && ! -L "$dest" ]]
sign_args=()
if [[ -n "${TENSEKAI_APT_SIGNING_PASSPHRASE_FILE:-}" ]]; then
    passfile="$TENSEKAI_APT_SIGNING_PASSPHRASE_FILE"
    [[ "$passfile" = /* && -f "$passfile" && ! -L "$passfile" && "$(stat -c '%a:%u' "$passfile")" == "600:$(id -u)" ]]
    sign_args=(--pinentry-mode loopback --passphrase-file "$passfile")
fi
parent="$(dirname "$dest")"
[[ -d "$parent" ]]
tmp="$(mktemp -d "$parent/.apt-snapshot.XXXXXXXX")"
trap 'rm -rf -- "$tmp"' EXIT
install -d -m 0755 "$tmp/pool/main/t/tensekai" "$tmp/dists/$suite/main/binary-amd64"
for deb in "$@"; do
    [[ -f "$deb" && ! -L "$deb" ]]
    [[ "$(dpkg-deb -f "$deb" Package)" == tensekai && "$(dpkg-deb -f "$deb" Architecture)" == amd64 ]]
    ver="$(dpkg-deb -f "$deb" Version)"
    dpkg --validate-version "$ver"
    [[ "$ver" =~ ^[0-9][A-Za-z0-9.+~-]*$ ]]
    target="$tmp/pool/main/t/tensekai/tensekai_$ver"_amd64.deb
    [[ ! -e "$target" ]]
    install -m 0644 "$deb" "$target"
done
(
    cd "$tmp"
    index="dists/$suite/main/binary-amd64/Packages"
    apt-ftparchive packages pool > "$index"
    gzip -n -9 -c "$index" > "$index.gz"
    apt-ftparchive -o APT::FTPArchive::Release::Origin="Tensekai" \
        -o APT::FTPArchive::Release::Label="Tensekai" \
        -o APT::FTPArchive::Release::Suite="$suite" \
        -o APT::FTPArchive::Release::Codename="$suite" \
        -o APT::FTPArchive::Release::Architectures="amd64" \
        -o APT::FTPArchive::Release::Components="main" \
        release "dists/$suite" > Release.tmp
    mv Release.tmp "dists/$suite/Release"
    gpg --batch --yes "${sign_args[@]}" --local-user "$fingerprint" --digest-algo SHA256 \
        --clearsign --output "dists/$suite/InRelease" "dists/$suite/Release"
    gpg --batch --yes "${sign_args[@]}" --local-user "$fingerprint" --digest-algo SHA256 \
        --detach-sign --output "dists/$suite/Release.gpg" "dists/$suite/Release"
    gpg --batch --export "$fingerprint" > archive-keyring.gpg
    test -s archive-keyring.gpg
    gpgv --keyring "$tmp/archive-keyring.gpg" "dists/$suite/InRelease"
    gpgv --keyring "$tmp/archive-keyring.gpg" "dists/$suite/Release.gpg" "dists/$suite/Release"
)
chmod -R a+rX "$tmp"
chmod 0755 "$tmp"
python3 - "$tmp" "$dest" <<'PY'
import ctypes,os,sys
libc=ctypes.CDLL(None,use_errno=True)
if libc.renameat2(-100,os.fsencode(sys.argv[1]),-100,os.fsencode(sys.argv[2]),1):
    raise OSError(ctypes.get_errno(),"APT snapshot destination occupied or rename failed")
PY
printf '%s\n' "$dest"
