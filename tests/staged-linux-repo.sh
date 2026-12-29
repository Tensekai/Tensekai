#!/usr/bin/env bash
# Disposable container only. Exercise the exact staged persistent signing key/repo.
set -euo pipefail
test "${TENSEKAI_DISPOSABLE_CI:-}" = 1
test "$(id -u)" = 0
test ! -e /etc/tensekai/kamisho.toml
key=E838057B812A0773D5804EA58302BE8D184F49AD
backend="$1"
case "$backend" in
 apt)
   suite="$2"
   apt-get update -qq
   apt-get install -y -qq ca-certificates gnupg
   install -m 0644 /repo/apt/archive-keyring.gpg /usr/share/keyrings/tensekai-archive-keyring.gpg
   printf 'deb [signed-by=/usr/share/keyrings/tensekai-archive-keyring.gpg] file:/repo/apt/%s/ %s main\n' "$suite" "$suite" > /etc/apt/sources.list.d/tensekai.list
   printf 'path-include=/usr/share/doc/tensekai/*\npath-include=/usr/share/doc/tensekai/*/*\npath-include=/usr/share/doc/tensekai/*/*/*\n' > /etc/dpkg/dpkg.cfg.d/zz-tensekai-notice-ci
   apt-get update -qq
   apt-get install -y -qq tensekai=0.3.0-1
   test "$(dpkg-query -W -f='${Version}' tensekai)" = 0.3.0-1
   ;;
 rpm)
   cat > /etc/yum.repos.d/tensekai.repo <<'EOF'
[tensekai]
name=Tensekai staged
baseurl=file:///repo/rpm/fedora/44/x86_64/
enabled=1
gpgcheck=1
repo_gpgcheck=1
gpgkey=file:///repo/rpm/archive-keyring.asc
EOF
   dnf -y install tensekai-0.3.0-1
   test "$(rpm -q --qf '%{VERSION}-%{RELEASE}' tensekai)" = 0.3.0-1
   ;;
 arch)
   pacman-key --init
   pacman-key --add /repo/arch/archive-keyring.asc
   pacman-key --lsign-key "$key"
   cat >> /etc/pacman.conf <<'EOF'

[tensekai]
SigLevel = Required DatabaseRequired
Server = file:///repo/arch/x86_64/
EOF
   pacman -Sy --noconfirm
   pacman -U --noconfirm /repo/arch/x86_64/tensekai-0.3.0-1-x86_64.pkg.tar.zst
   pacman -Q tensekai | grep -Fx 'tensekai 0.3.0-1'
   ;;
 *) exit 1;;
esac
test -f /etc/tensekai/kamisho.toml
test -f /var/www/tensekai/htdocs/index.html
test ! -e /etc/systemd/system/multi-user.target.wants/tensekai.service
printf 'retain exact staged repository\n' > /var/www/tensekai/htdocs/retained.txt
sha256sum /etc/tensekai/kamisho.toml /var/www/tensekai/htdocs/retained.txt > /tmp/retained.sha256
case "$backend" in
 apt)
   apt-get install -y -qq --only-upgrade tensekai
   test "$(dpkg-query -W -f='${Version}' tensekai)" = 0.3.0-2
   test -f /usr/share/doc/tensekai/php-source-components/php-source-notice-inventory.json
   ;;
 rpm)
   dnf -y upgrade tensekai
   test "$(rpm -q --qf '%{VERSION}-%{RELEASE}' tensekai)" = 0.3.0-2
   test -f /usr/share/licenses/tensekai/php-source-components/php-source-notice-inventory.json
   ;;
 arch)
   pacman -Syu --noconfirm tensekai
   pacman -Q tensekai | grep -Fx 'tensekai 0.3.0-2'
   test -f /usr/share/licenses/tensekai/php-source-components/php-source-notice-inventory.json
   ;;
esac
sha256sum -c /tmp/retained.sha256
test ! -e /etc/systemd/system/multi-user.target.wants/tensekai.service
echo EXACT_SIGNED_REPOSITORY_UPGRADE_OK "$backend"
