#!/usr/bin/env bash
# Test actual package-manager discovery/upgrade against two immutable local
# snapshots built with an ephemeral key. Disposable container only.
set -euo pipefail
[[ "${TENSEKAI_DISPOSABLE_CI:-}" == 1 && "$(id -u)" == 0 && $# == 4 ]]
backend="$1"; v1="$(realpath "$2")"; v2="$(realpath "$3")"
export EXPECTED_CORE="$4"
[[ "$EXPECTED_CORE" =~ ^[0-9a-f]{40}$ ]]
[[ "$backend" == arch || "$backend" == rpm ]]
[[ -d "$v1" && -d "$v2" && -f "$v1/archive-key.asc" && -f "$v2/archive-key.asc" ]]
cmp "$v1/archive-key.asc" "$v2/archive-key.asc"
root="$(mktemp -d /tmp/tensekai-repository-client.XXXXXXXX)"
trap 'rm -rf -- "$root"' EXIT
chmod 0755 "$root"
install -d -m 0755 "$root/cache"
install -d -m 0700 "$root/gnupg"
fingerprint="$(gpg --batch --homedir "$root/gnupg" --with-colons --show-keys "$v1/archive-key.asc" | awk -F: '$1=="fpr"{print $10;exit}')"
[[ "$fingerprint" =~ ^[A-F0-9]{40}$ ]]
# Keep the configured source URL stable; atomically select the next immutable
# repository snapshot inside the disposable test filesystem.
activate(){
    ln -s "$1" "$root/new"
    mv -Tf "$root/new" "$root/active"
}
activate "$v1"
if [[ "$backend" == arch ]]; then
    install -d -m 0700 "$root/pacman-keyring"
    pacman-key --gpgdir "$root/pacman-keyring" --init
    pacman-key --gpgdir "$root/pacman-keyring" --add "$v1/archive-key.asc"
    pacman-key --gpgdir "$root/pacman-keyring" --lsign-key "$fingerprint"
    cat > "$root/pacman.conf" <<EOF
[options]
Architecture = auto
GPGDir = $root/pacman-keyring
CacheDir = $root/cache
SigLevel = Required DatabaseRequired TrustedOnly
LocalFileSigLevel = Required TrustedOnly
[tensekai]
Server = file://$root/active
EOF
    pkg1=$(find "$v1" -maxdepth 1 -name '*.pkg.tar.zst' -type f)
    pkg2=$(find "$v2" -maxdepth 1 -name '*.pkg.tar.zst' -type f)
    old="$(pacman -Qp "$pkg1")";new="$(pacman -Qp "$pkg2")"
    cp -a "$v1" "$root/unsigned";rm "$root/unsigned/tensekai.db.sig";activate "$root/unsigned"
    if pacman --config "$root/pacman.conf" --noconfirm -Syy; then echo 'Unexpected acceptance of unsigned pacman index' >&2;exit 1;fi
    activate "$v1"
    pacman --config "$root/pacman.conf" --noconfirm -Syy tensekai
    test "$(pacman -Q tensekai)" = "$old"
else
    mkdir "$root/repos.d"
    rpmkeys --import "$v1/archive-key.asc"
    cat > "$root/repos.d/tensekai.repo" <<EOF
[tensekai]
name=Tensekai immutable snapshot test
baseurl=file://$root/active
enabled=1
pkg_gpgcheck=1
repo_gpgcheck=1
skip_if_unavailable=0
gpgkey=file://$v1/archive-key.asc
metadata_expire=0
EOF
    pkg1=$(find "$v1/Packages" -name '*.rpm' -type f);pkg2=$(find "$v2/Packages" -name '*.rpm' -type f)
    old="$(rpm -qp --qf '%{VERSION}-%{RELEASE}' "$pkg1")";new="$(rpm -qp --qf '%{VERSION}-%{RELEASE}' "$pkg2")"
    dnf_local(){ dnf -y --setopt="reposdir=$root/repos.d" --setopt="cachedir=$root/cache" --repo=tensekai "$@"; }
    cp -a "$v1" "$root/unsigned";rm "$root/unsigned/repodata/repomd.xml.asc";activate "$root/unsigned"
    if dnf_local --refresh makecache; then echo 'Unexpected acceptance of unsigned RPM index' >&2;exit 1;fi
    activate "$v1"
    dnf_local --refresh install tensekai
    test "$(rpm -q --qf '%{VERSION}-%{RELEASE}' tensekai)" = "$old"
fi
test -s /etc/tensekai/kamisho.toml
test -s /var/www/tensekai/htdocs/index.html
printf 'retain through signed snapshot upgrade\n' > /var/www/tensekai/htdocs/snapshot-canary.txt
sha256sum /etc/tensekai/kamisho.toml /var/www/tensekai/htdocs/snapshot-canary.txt > "$root/retained.sha256"
activate "$v2"
if [[ "$backend" == arch ]]; then
    pacman --config "$root/pacman.conf" --noconfirm -Syyu
    test "$(pacman -Q tensekai)" = "$new"
else
    dnf_local --refresh upgrade tensekai
    test "$(rpm -q --qf '%{VERSION}-%{RELEASE}' tensekai)" = "$new"
fi
sha256sum -c "$root/retained.sha256"
test ! -e /etc/systemd/system/multi-user.target.wants/tensekai.service
python3 - <<'PY'
import hashlib,json,os,pathlib
root=pathlib.Path('/usr/lib/tensekai');manifest=json.loads((root/'release-manifest.json').read_text())
assert manifest['release']==os.environ['EXPECTED_CORE']
assert all((root/name).is_file() for name in ('tensekai-runtime','tensekai-kami','php-cli','tensekai','php.ini'))
for name,meta in manifest['files'].items():
    path=root/name
    if path.is_file():assert hashlib.sha256(path.read_bytes()).hexdigest()==meta['sha256'],name
PY
printf '%s\n' "TENSEKAI_IMMUTABLE_SIGNED_SNAPSHOT_OK $backend"
