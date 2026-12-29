#!/usr/bin/env bash
# Ephemeral signed local RPM repository; no keys or packages are published.
set -euo pipefail
[[ "${TENSEKAI_DISPOSABLE_CI:-}" == 1 && "$(id -u)" == 0 && $# == 3 ]]
v1="$(realpath "$1")"; v2="$(realpath "$2")"
[[ -f "$v1" && -f "$v2" ]]
export EXPECTED_CORE="$3"
[[ "$EXPECTED_CORE" =~ ^[0-9a-f]{40}$ ]]
expected_v1="$(rpm -qp --qf '%{VERSION}-%{RELEASE}' "$v1")"; expected_v2="$(rpm -qp --qf '%{VERSION}-%{RELEASE}' "$v2")"
[[ "$expected_v1" != "$expected_v2" ]]
root="$(mktemp -d /tmp/tensekai-signed-rpm.XXXXXXXX)"
trap 'gpgconf --kill all || true; rm -rf -- "$root"' EXIT
chmod 0755 "$root"
export GNUPGHOME="$root/signing"
install -d -m 0700 "$GNUPGHOME"
install -d -m 0755 "$root/repo" "$root/repos.d" "$root/cache"
gpg --batch --pinentry-mode loopback --passphrase '' --quick-gen-key 'Tensekai disposable CI repository' rsa3072 sign 1d
fingerprint="$(gpg --batch --with-colons --list-secret-keys | awk -F: '$1=="fpr" {print $10; exit}')"
[[ "$fingerprint" =~ ^[0-9A-F]{40}$ ]]
gpg --batch --armor --export "$fingerprint" > "$root/ci-public.asc"
rpmkeys --import "$root/ci-public.asc"
cat > "$root/repos.d/tensekai-ci.repo" <<EOF
[tensekai-ci]
name=Tensekai disposable CI repository
baseurl=file://$root/repo
enabled=1
gpgcheck=1
repo_gpgcheck=1
gpgkey=file://$root/ci-public.asc
metadata_expire=0
skip_if_unavailable=0
EOF
dnf_local() {
    dnf -y --setopt="reposdir=/etc/yum.repos.d,$root/repos.d" --setopt="cachedir=$root/cache" "$@"
}
publish() {
    local file="$1" name
    name="$(basename "$file")"
    cp -- "$file" "$root/repo/$name"
    if rpmsign --help 2>&1 | grep -q -- --key-id; then
        rpmsign --define '_openpgp_sign gpg' --key-id "$fingerprint" --addsign "$root/repo/$name"
    else
        rpmsign --define "_gpg_name $fingerprint" --define "_signature gpg" --define "_gpg_digest_algo sha256" --addsign "$root/repo/$name"
    fi
    rpmkeys --checksig --verbose "$root/repo/$name"
    createrepo_c "$root/repo"
    gpg --batch --yes --pinentry-mode loopback --passphrase '' --local-user "$fingerprint" --armor --detach-sign --output "$root/repo/repodata/repomd.xml.asc" "$root/repo/repodata/repomd.xml"
    gpg --batch --verify "$root/repo/repodata/repomd.xml.asc" "$root/repo/repodata/repomd.xml"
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
! rpm -q tensekai >/dev/null 2>&1
publish "$v1"
mv "$root/repo/repodata/repomd.xml.asc" "$root/held.asc"
if dnf_local --disablerepo="*" --enablerepo=tensekai-ci --refresh makecache; then echo 'Unsigned repository metadata unexpectedly accepted' >&2; exit 1; fi
mv "$root/held.asc" "$root/repo/repodata/repomd.xml.asc"
dnf_local --disablerepo="*" --enablerepo=tensekai-ci --refresh makecache
dnf_local install tensekai
rpm -q --qf '%{VERSION}-%{RELEASE}\n' tensekai | grep -Fx "$expected_v1"
assert_payload
printf 'signed repository retained content\n' > /var/www/tensekai/htdocs/retained.txt
sha256sum /etc/tensekai/kamisho.toml /var/www/tensekai/htdocs/retained.txt > "$root/retained.sha256"
publish "$v2"
dnf_local --refresh upgrade tensekai
rpm -q --qf '%{VERSION}-%{RELEASE}\n' tensekai | grep -Fx "$expected_v2"
assert_payload
sha256sum -c "$root/retained.sha256"
dnf_local remove tensekai
sha256sum -c "$root/retained.sha256"
dnf_local install tensekai
rpm -q --qf '%{VERSION}-%{RELEASE}\n' tensekai | grep -Fx "$expected_v2"
assert_payload
sha256sum -c "$root/retained.sha256"
echo TENSEKAI_SIGNED_DNF_REPOSITORY_OK
