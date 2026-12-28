#!/usr/bin/env bash
# Build a native Debian package from the local verified full release.
# Build on the target distribution: ELF ABI dependencies are not portable
# across arbitrary Debian/Ubuntu versions.
set -euo pipefail
cd "$(dirname "$0")/.."
root="$PWD"
[[ $# -eq 2 && "$(id -u)" != 0 && "$(dpkg --print-architecture)" == amd64 ]]
version="$1"; expected="$2"
dpkg --validate-version "$version"
[[ "$version" =~ ^[0-9][A-Za-z0-9.+~:-]*$ && "$version" != *:* ]]
[[ "$expected" =~ ^[0-9a-f]{64}$ ]]
# A public maintainer address must be explicitly supplied for stable builds.
maintainer_email="${TENSEKAI_RELEASE_MAINTAINER_EMAIL:-maintainers@invalid.example}"
[[ "$maintainer_email" =~ ^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$ ]]
if [[ "${TENSEKAI_REQUIRE_PUBLIC_MAINTAINER:-0}" == 1 ]]; then
    [[ "$maintainer_email" != *@invalid.example && "$maintainer_email" != *@example.com && "$maintainer_email" != *@example.org && "$maintainer_email" != *@example.net ]]
fi
maintainer="Tensekai maintainers <$maintainer_email>"
source="$root/dist/tensekai-linux-x86_64"
"$source/tensekai-kami" installer check "$source" "$expected" >/dev/null
mkdir -p "$root/dist"
tmp="$(mktemp -d "$root/dist/.deb.XXXXXXXX")"
trap 'rm -rf -- "$tmp"' EXIT
pkg="$tmp/pkg"
install -d -m 0755 "$pkg/DEBIAN" "$pkg/usr/lib/tensekai" "$pkg/usr/lib/systemd/system" "$pkg/usr/bin" "$pkg/usr/share/doc/tensekai" "$tmp/debian"
for f in tensekai-runtime tensekai-kami php-cli tensekai; do
    install -m 0555 "$source/$f" "$pkg/usr/lib/tensekai/$f"
done
if [[ -f "$source/opcache.so" ]]; then install -m 0555 "$source/opcache.so" "$pkg/usr/lib/tensekai/opcache.so"; fi
for f in php.ini release-manifest.json; do
    install -m 0644 "$source/$f" "$pkg/usr/lib/tensekai/$f"
done
ln -s ../lib/tensekai/tensekai "$pkg/usr/bin/tensekai"
sed 's|/opt/tensekai/current/tensekai-kami|/usr/lib/tensekai/tensekai-kami|; /^# Standalone layout/d' \
    deployment/tensekai.service.example > "$pkg/usr/lib/systemd/system/tensekai.service"
sed 's|/opt/tensekai/tensekai|/usr/bin/tensekai|' deployment/tensekai-acme-renew.service > "$pkg/usr/lib/systemd/system/tensekai-acme-renew.service"
install -m 0644 deployment/tensekai-acme-renew.timer "$pkg/usr/lib/systemd/system/tensekai-acme-renew.timer"
for f in preinst postinst prerm postrm; do
    sh -n "deployment/debian/$f"
    install -m 0755 "deployment/debian/$f" "$pkg/DEBIAN/$f"
done
install -m 0644 LICENSE "$pkg/usr/share/doc/tensekai/copyright"
for notice in "$source"/licenses/*; do install -m 0644 "$notice" "$pkg/usr/share/doc/tensekai/"; done
cat > "$tmp/debian/control" <<EOF
Source: tensekai
Section: httpd
Priority: optional
Maintainer: $maintainer
Standards-Version: 4.6.2

Package: tensekai
Architecture: amd64
Description: Native isolated PHP application server
EOF
elf_args=(-e"$pkg/usr/lib/tensekai/tensekai-runtime" -e"$pkg/usr/lib/tensekai/tensekai-kami" -e"$pkg/usr/lib/tensekai/php-cli")
if [[ -f "$pkg/usr/lib/tensekai/opcache.so" ]]; then elf_args+=(-e"$pkg/usr/lib/tensekai/opcache.so"); fi
deps="$(cd "$tmp" && dpkg-shlibdeps -O "${elf_args[@]}")"
deps="$(printf '%s\n' "$deps" | sed -n 's/^shlibs:Depends=//p')"
[[ -n "$deps" ]]
cat > "$pkg/DEBIAN/control" <<EOF
Package: tensekai
Version: $version
Architecture: amd64
Section: httpd
Priority: optional
Maintainer: $maintainer
Depends: $deps, systemd, coreutils, passwd, hostname
Installed-Size: $(du -sk "$pkg/usr" | cut -f1)
Description: Native isolated PHP application server
 Bundled Rust server and native ZTS PHP runtime with systemd supervision.
 Generates a stopped default HTTP site on a compatible cgroup v2 host.
EOF
# The packaged copy is identical to the independently verified release.
"$source/tensekai-kami" installer check "$pkg/usr/lib/tensekai" "$expected" >/dev/null
dest="$root/dist/tensekai_$version"_amd64.deb
[[ ! -e "$dest" && ! -L "$dest" ]]
dpkg-deb --root-owner-group --build "$pkg" "$tmp/package.deb"
# Hard-link publication cannot overwrite another build.
ln "$tmp/package.deb" "$dest"
printf '%s\n' "$dest"
