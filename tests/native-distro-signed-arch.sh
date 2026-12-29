#!/usr/bin/env bash
# Exercise actual signed local repository discovery, install and upgrade.
# The ephemeral key never leaves this disposable qualification container.
set -euo pipefail
[[ "${TENSEKAI_DISPOSABLE_CI:-}" == 1 && "$(id -u)" == 0 && $# == 3 ]]
[[ -f "$1" && -f "$2" ]]
v1="$(realpath "$1")"; v2="$(realpath "$2")"
export EXPECTED_CORE="$3"
[[ "$EXPECTED_CORE" =~ ^[0-9a-f]{40}$ ]]
expected_v1="$(pacman -Qp "$v1")"; expected_v2="$(pacman -Qp "$v2")"
[[ "$expected_v1" == tensekai\ * && "$expected_v2" == tensekai\ * && "$(vercmp "${expected_v1#tensekai }" "${expected_v2#tensekai }")" == -1 ]]
root="$(mktemp -d /tmp/tensekai-signed-repo.XXXXXXXX)"
trap 'gpgconf --kill all || true; rm -rf -- "$root"' EXIT
chmod 0755 "$root"
export GNUPGHOME="$root/signing"
install -d -m 0700 "$GNUPGHOME" "$root/trust"
install -d -m 0755 "$root/repo" "$root/cache"
gpg --batch --pinentry-mode loopback --passphrase '' --quick-gen-key 'Tensekai disposable CI repository' rsa2048 sign 1d
fingerprint="$(gpg --batch --with-colons --list-secret-keys | awk -F: '$1=="fpr" {print $10; exit}')"
[[ "$fingerprint" =~ ^[0-9A-F]{40}$ ]]
gpg --batch --armor --export "$fingerprint" > "$root/ci-public.asc"
pacman-key --gpgdir "$root/trust" --init
# Import the official distro keyring for ordinary dependency resolution.
pacman-key --gpgdir "$root/trust" --populate archlinux
pacman-key --gpgdir "$root/trust" --add "$root/ci-public.asc"
pacman-key --gpgdir "$root/trust" --lsign-key "$fingerprint"
cat > "$root/pacman.conf" <<EOF
[options]
Architecture = auto
GPGDir = $root/trust
CacheDir = $root/cache
SigLevel = Required DatabaseRequired TrustedOnly
LocalFileSigLevel = Required TrustedOnly
[core]
SigLevel = Required DatabaseOptional TrustedOnly
Include = /etc/pacman.d/mirrorlist
[extra]
SigLevel = Required DatabaseOptional TrustedOnly
Include = /etc/pacman.d/mirrorlist
[tensekai-ci]
SigLevel = Required DatabaseRequired TrustedOnly
Server = file://$root/repo
EOF
pac() { pacman --config "$root/pacman.conf" --noconfirm "$@"; }
publish() {
    local file="$1" name
    name="$(basename "$file")"
    cp -- "$file" "$root/repo/$name"
    gpg --batch --pinentry-mode loopback --passphrase '' --local-user "$fingerprint" --detach-sign "$root/repo/$name"
    gpg --batch --verify "$root/repo/$name.sig" "$root/repo/$name"
    repo-add --sign --key "$fingerprint" "$root/repo/tensekai-ci.db.tar.zst" "$root/repo/$name"
    gpg --batch --verify "$root/repo/tensekai-ci.db.sig" "$root/repo/tensekai-ci.db"
}
assert_payload() {
    python3 - <<'PY'
import hashlib,json,os,pathlib
root=pathlib.Path('/usr/lib/tensekai')
manifest=json.loads((root/'release-manifest.json').read_text())
assert manifest['release']==os.environ['EXPECTED_CORE']
for required in ('tensekai-runtime','tensekai-kami','php-cli','tensekai','php.ini'):
    assert (root/required).is_file() and required in manifest['files'],required
for name,meta in manifest['files'].items():
    path=root/name
    if path.is_file():
        assert hashlib.sha256(path.read_bytes()).hexdigest()==meta['sha256'],name
assert pathlib.Path('/etc/tensekai/kamisho.toml').is_file()
assert pathlib.Path('/var/www/tensekai/htdocs/index.html').is_file()
assert not pathlib.Path('/etc/systemd/system/multi-user.target.wants/tensekai.service').exists()
PY
}
! pacman -Q tensekai >/dev/null 2>&1
publish "$v1"
# An otherwise usable unsigned local index must fail before package selection.
mv "$root/repo/tensekai-ci.db.sig" "$root/held-db.sig"
if pac -Syy; then echo 'Unsigned database unexpectedly accepted' >&2; exit 1; fi
mv "$root/held-db.sig" "$root/repo/tensekai-ci.db.sig"
pac -Syy
pac -S tensekai
pacman -Q tensekai | grep -Fx "$expected_v1"
assert_payload
printf 'signed repository retained content\n' > /var/www/tensekai/htdocs/retained.txt
sha256sum /etc/tensekai/kamisho.toml /var/www/tensekai/htdocs/retained.txt > "$root/retained.sha256"
publish "$v2"
# Normal sync/update from the same configured repository, no local -U override.
pac -Syyu
pacman -Q tensekai | grep -Fx "$expected_v2"
assert_payload
sha256sum -c "$root/retained.sha256"
pac -R tensekai
sha256sum -c "$root/retained.sha256"
pac -S tensekai
pacman -Q tensekai | grep -Fx "$expected_v2"
assert_payload
sha256sum -c "$root/retained.sha256"
echo TENSEKAI_SIGNED_PACMAN_REPOSITORY_OK
