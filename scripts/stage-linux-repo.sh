#!/usr/bin/env bash
# Build signed package repository staging only. No Pages deploy or registry writes.
set -euo pipefail
backend="${1:?apt, rpm or arch}"
[[ "$backend" == apt || "$backend" == rpm || "$backend" == arch ]]
test "$FINGERPRINT" = E838057B812A0773D5804EA58302BE8D184F49AD
test -n "$SIGNING_KEY" && test -n "$SIGNING_PASSPHRASE"
base=https://github.com/Tensekai/Tensekai/releases/download/v0.3.0
mkdir -p original pages
(cd signed
 test "$(gpg --show-keys --with-colons archive-keyring.gpg | awk -F: '$1=="fpr"{print $10;exit}')" = "$FINGERPRINT"
 gpgv --keyring "$PWD/archive-keyring.gpg" SHA256SUMS.asc SHA256SUMS
 sha256sum -c SHA256SUMS)
for f in SHA256SUMS SHA256SUMS.asc archive-keyring.gpg; do curl --proto '=https' --proto-redir '=https' -fsSL --retry 3 "$base/$f" -o "original/$f"; done
cmp original/archive-keyring.gpg signed/archive-keyring.gpg
(cd original; gpgv --keyring "$PWD/archive-keyring.gpg" SHA256SUMS.asc SHA256SUMS)
fetch_original() {
    local file="$1"
    curl --proto '=https' --proto-redir '=https' -fsSL --retry 3 "$base/$file" -o "original/$file"
    (cd original; awk -v f="$file" '$2==f {print; n++} END {if(n!=1) exit 1}' SHA256SUMS | sha256sum -c -)
}
umask 077
export GNUPGHOME="$(mktemp -d)"
trap 'gpgconf --kill all || true; rm -rf -- "$GNUPGHOME"' EXIT
printf '%s' "$SIGNING_PASSPHRASE" > "$GNUPGHOME/pass"
printf '%s\n' "$SIGNING_KEY" | gpg --batch --pinentry-mode loopback --passphrase-file "$GNUPGHOME/pass" --import
unset SIGNING_KEY SIGNING_PASSPHRASE
gpg --batch --with-colons --list-secret-keys "$FINGERPRINT" | awk -F: '$1=="fpr"{print $10;exit}' | grep -Fx "$FINGERPRINT"
export TENSEKAI_APT_SIGNING_PASSPHRASE_FILE="$GNUPGHOME/pass"
sign() {
    gpg --batch --yes --pinentry-mode loopback --passphrase-file "$GNUPGHOME/pass" --local-user "$FINGERPRINT" --digest-algo SHA256 "$@"
}
# Explicit signing primes the isolated agent cache used by rpmsign.
printf '%s\n' 'Tensekai repository staging key check' > "$GNUPGHOME/check"
sign --detach-sign "$GNUPGHOME/check"
case "$backend" in
 apt)
    mkdir -p pages/apt
    for suite in noble resolute; do
        old=tensekai_0.3.0-1_${suite}_amd64.deb
        new=tensekai_0.3.0-2_${suite}_amd64.deb
        fetch_original "$old"
        bash scripts/package-apt-repository.sh "$PWD/pages/apt/$suite" "$suite" "$FINGERPRINT" "original/$old" "signed/$new"
        grep -Fx 'Version: 0.3.0-2' "pages/apt/$suite/dists/$suite/main/binary-amd64/Packages"
        grep -Fx 'Version: 0.3.0-1' "pages/apt/$suite/dists/$suite/main/binary-amd64/Packages"
    done
    cmp pages/apt/noble/archive-keyring.gpg pages/apt/resolute/archive-keyring.gpg
    cp pages/apt/noble/archive-keyring.gpg pages/apt/archive-keyring.gpg
    ;;
 rpm)
    target=pages/rpm/fedora/44/x86_64
    mkdir -p "$target"
    fetch_original tensekai-0.3.0-1.x86_64.rpm
    cp original/tensekai-0.3.0-1.x86_64.rpm signed/tensekai-0.3.0-2.x86_64.rpm "$target/"
    gpg --batch --armor --export "$FINGERPRINT" > pages/rpm/archive-keyring.asc
    rpm --import pages/rpm/archive-keyring.asc
    for f in "$target"/*.rpm; do
        rpmsign --define '_openpgp_sign gpg' --key-id "$FINGERPRINT" --addsign "$f"
        rpm -Kv "$f"
    done
    createrepo_c "$target"
    sign --armor --detach-sign --output "$target/repodata/repomd.xml.asc" "$target/repodata/repomd.xml"
    gpgv --keyring "$PWD/signed/archive-keyring.gpg" "$target/repodata/repomd.xml.asc" "$target/repodata/repomd.xml"
    cat > pages/rpm/tensekai.repo <<'REPO'
[tensekai]
name=Tensekai signed Fedora repository
baseurl=https://tensekai.github.io/Tensekai/rpm/fedora/$releasever/$basearch/
enabled=1
gpgcheck=1
repo_gpgcheck=1
gpgkey=https://tensekai.github.io/Tensekai/rpm/archive-keyring.asc
REPO
    ;;
 arch)
    target=pages/arch/x86_64
    mkdir -p "$target"
    fetch_original tensekai-0.3.0-1-x86_64.pkg.tar.zst
    cp original/tensekai-0.3.0-1-x86_64.pkg.tar.zst signed/tensekai-0.3.0-2-x86_64.pkg.tar.zst "$target/"
    gpg --batch --armor --export "$FINGERPRINT" > pages/arch/archive-keyring.asc
    for f in "$target"/*.pkg.tar.zst; do sign --detach-sign "$f"; gpgv --keyring "$PWD/signed/archive-keyring.gpg" "$f.sig" "$f"; done
    repo-add "$target/tensekai.db.tar.zst" "$target/tensekai-0.3.0-1-x86_64.pkg.tar.zst" "$target/tensekai-0.3.0-2-x86_64.pkg.tar.zst"
    for db in "$target/tensekai.db.tar.zst" "$target/tensekai.files.tar.zst"; do
        sign --detach-sign "$db"
        gpgv --keyring "$PWD/signed/archive-keyring.gpg" "$db.sig" "$db"
    done
    # Pages requires actual files, not symlinks to archive names.
    for alias in tensekai.db tensekai.files; do
        cp -L "$target/$alias" "$target/$alias.tmp"
        mv -fT "$target/$alias.tmp" "$target/$alias"
        cp "$target/$alias.tar.zst.sig" "$target/$alias.sig"
        gpgv --keyring "$PWD/signed/archive-keyring.gpg" "$target/$alias.sig" "$target/$alias"
    done
    ;;
esac
chmod -R a+rX pages
echo "SIGNED_LINUX_REPOSITORY_STAGED $backend"
