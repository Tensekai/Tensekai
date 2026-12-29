#!/usr/bin/env bash
# Native package managers use the same protected, stopped default site contract.
set -euo pipefail
cd "$(dirname "$0")/.."
root="$PWD"
[[ $# == 3 && "$(id -u)" != 0 ]]
backend="$1";revision="$2";expected="$3"
[[ "$backend" == rpm || "$backend" == pacman ]]
[[ "$revision" =~ ^[1-9][0-9]*$ && "$expected" =~ ^[0-9a-f]{64}$ ]]
# An explicit core tag is mandatory for publication. The default remains
# the previously qualified local engineering package convention only.
rpm_version=0.3.0;rpm_release="0.$revision.rc3";arch_version=0.3.0rc3;arch_release="$revision"
if [[ -n "${TENSEKAI_CORE_RELEASE_TAG:-}" ]]; then
    mapping="$(python3 scripts/core-release-version.py "$TENSEKAI_CORE_RELEASE_TAG" --revision "$revision")"
    read -r rpm_version rpm_release arch_version arch_release < <(python3 -c 'import json,sys;m=json.load(sys.stdin);print(m["rpm_version"],m["rpm_release"],m["arch_pkgver"],m["arch_pkgrel"])' <<< "$mapping")
fi
source="$root/dist/tensekai-linux-x86_64"
"$source/tensekai-kami" installer check "$source" "$expected" >/dev/null
tmp="$(mktemp -d "$root/dist/.native-package.XXXXXXXX")"
trap 'rm -rf -- "$tmp"' EXIT
payload="$tmp/payload"
install -d -m 0755 "$payload/usr/lib/tensekai" "$payload/usr/lib/systemd/system" "$payload/usr/bin" "$payload/usr/share/licenses/tensekai"
for f in tensekai-runtime tensekai-kami php-cli tensekai; do install -m 0555 "$source/$f" "$payload/usr/lib/tensekai/$f"; done
for f in php.ini release-manifest.json; do install -m 0644 "$source/$f" "$payload/usr/lib/tensekai/$f"; done
if [[ -f "$source/opcache.so" ]]; then install -m 0555 "$source/opcache.so" "$payload/usr/lib/tensekai/opcache.so"; fi
ln -s ../lib/tensekai/tensekai "$payload/usr/bin/tensekai"
sed 's|/opt/tensekai/current/tensekai-kami|/usr/lib/tensekai/tensekai-kami|; /^# Standalone layout/d' deployment/tensekai.service.example > "$payload/usr/lib/systemd/system/tensekai.service"
sed 's|/opt/tensekai/tensekai|/usr/bin/tensekai|' deployment/tensekai-acme-renew.service > "$payload/usr/lib/systemd/system/tensekai-acme-renew.service"
install -m 0644 deployment/tensekai-acme-renew.timer "$payload/usr/lib/systemd/system/tensekai-acme-renew.timer"
install -m 0644 LICENSE "$payload/usr/share/licenses/tensekai/"
cp -a "$source/licenses/." "$payload/usr/share/licenses/tensekai/"
if grep -q "The PHP License, version 3.01" "$source/licenses/PHP-LICENSE"; then
    test -s "$source/licenses/ZEND-LICENSE"
    php_license_id="PHP-3.01 AND LicenseRef-Zend-2.00"
elif grep -q "The PHP Group and Contributors" "$source/licenses/PHP-LICENSE" && grep -q "Redistribution and use in source and binary forms" "$source/licenses/PHP-LICENSE"; then
    php_license_id="BSD-3-Clause"
else
    echo "Unrecognized PHP license; review required" >&2; exit 1
fi
"$source/tensekai-kami" installer check "$payload/usr/lib/tensekai" "$expected" >/dev/null
python3 packaging/native-distro/adapt-lifecycle.py "$backend" "$tmp/scripts"
for f in "$tmp/scripts/"*; do sh -n "$f"; done
if [[ "$backend" == rpm ]]; then
    top="$tmp/rpm"
    mkdir -p "$top"/{SOURCES,SPECS,BUILD,BUILDROOT,RPMS,SRPMS}
    tar -C "$payload" -czf "$top/SOURCES/payload.tar.gz" .
    spec="$top/SPECS/tensekai.spec"
    # EL9 distro libpq lacks the required pipeline entry points; depend on the qualified PGDG library.
    extra_requires=""
    if ( . /etc/os-release; [[ "${VERSION_ID%%.*}" == 9 && ( "$ID" == almalinux || "$ID" == centos || "$ID" == rocky ) ]] ); then
        extra_requires="Requires: libpq5"
    fi
    cat > "$spec" <<EOF
Name: tensekai
Version: $rpm_version
Release: $rpm_release
Summary: Native isolated PHP application server
License: MIT AND $php_license_id
BuildArch: x86_64
Source0: payload.tar.gz
Requires: systemd, coreutils, shadow-utils, hostname
$extra_requires
%global debug_package %{nil}
%global _build_id_links none
# Exact independently checked release executables must not be rewritten.
%global __os_install_post %{nil}
%description
Native Tensekai package for the corresponding distribution ABI.
%install
mkdir -p %{buildroot}
tar -xf %{SOURCE0} -C %{buildroot}
%files
/usr/bin/tensekai
/usr/lib/tensekai/
/usr/lib/systemd/system/tensekai.service
/usr/lib/systemd/system/tensekai-acme-renew.service
/usr/lib/systemd/system/tensekai-acme-renew.timer
/usr/share/licenses/tensekai/
%pre -p /bin/sh
EOF
    { printf '%s\n' 'if [ "$1" -gt 1 ]; then set -- upgrade; else set -- install; fi'; sed 's/%/%%/g' "$tmp/scripts/preinst"; printf '%s\n' '%post -p /bin/sh' 'set -- configure'; sed 's/%/%%/g' "$tmp/scripts/postinst"; printf '%s\n' '%preun -p /bin/sh' 'if [ "$1" = 0 ]; then set -- remove; else set -- upgrade; fi'; sed 's/%/%%/g' "$tmp/scripts/prerm"; printf '%s\n' '%postun -p /bin/sh' 'if [ "$1" = 0 ]; then set -- remove; else set -- upgrade; fi'; sed 's/%/%%/g' "$tmp/scripts/postrm"; } >> "$spec"
    rpmbuild -bb --define "_topdir $top" "$spec"
    file="$(find "$top/RPMS" -type f -name '*.rpm')"
    test -f "$file"; cp "$file" "$root/dist/"
else
    # libalpm PreTransaction hooks can abort upgrades/removals before
    # unpacking. New installations still require the preflight receipt.
    install -d -m 0755 "$payload/usr/share/libalpm/hooks"
    install -m 0555 "$tmp/scripts/preinst" "$payload/usr/lib/tensekai/package-preflight"
    install -m 0555 "$tmp/scripts/prerm" "$payload/usr/lib/tensekai/package-preremove"
    cat > "$payload/usr/share/libalpm/hooks/tensekai-upgrade.hook" <<'HOOK'
[Trigger]
Operation = Upgrade
Type = Package
Target = tensekai
[Action]
Description = Verify Tensekai upgrade and pause active package services
When = PreTransaction
Exec = /usr/lib/tensekai/package-preflight upgrade
AbortOnFail
HOOK
    cat > "$payload/usr/share/libalpm/hooks/tensekai-remove.hook" <<'HOOK'
[Trigger]
Operation = Remove
Type = Package
Target = tensekai
[Action]
Description = Pause Tensekai package services before removal
When = PreTransaction
Exec = /usr/lib/tensekai/package-preremove remove
AbortOnFail
HOOK
    cat > "$tmp/PKGBUILD" <<EOF
pkgname=tensekai
pkgver=$arch_version
pkgrel=$arch_release
pkgdesc='Native isolated PHP application server'
arch=('x86_64')
license=('MIT' '$php_license_id')
depends=('systemd' 'coreutils' 'shadow' 'inetutils' 'gcc-libs' 'openssl' 'curl' 'libxml2' 'oniguruma' 'icu' 'postgresql-libs' 'libzip' 'libjpeg-turbo' 'libpng' 'freetype2' 'libsodium' 'sqlite')
options=('!strip' '!debug')
install=tensekai.install
package() { cp -a "\$startdir/payload/." "\$pkgdir/"; }
EOF
    hook="$tmp/tensekai.install"
    { for item in 'pre_install preinst install' 'post_install postinst configure' 'pre_upgrade preinst upgrade' 'post_upgrade postinst configure' 'pre_remove prerm remove' 'post_remove postrm remove'; do
        read -r fun script arg <<< "$item"
        printf '%s() (\nset -- %s\n' "$fun" "$arg"
        cat "$tmp/scripts/$script"
        printf ')\n'
      done; } > "$hook"
    bash -n "$hook"
    (cd "$tmp"; PKGDEST="$root/dist" makepkg --nodeps --noconfirm --force)
fi
