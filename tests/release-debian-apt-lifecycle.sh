#!/bin/bash
# Run in a disposable native Debian container, not on a production host.
set -euo pipefail
[[ "$(id -u)" == 0 && -f /.dockerenv ]]
repo=/test-repo
: "${DEB_V1:?}" "${DEB_V2:?}" "${PHP_VERSION:?}"
install -m 0644 "$repo/archive-keyring.gpg" /usr/share/keyrings/tensekai-test.gpg
printf '%s\n' "deb [signed-by=/usr/share/keyrings/tensekai-test.gpg] file:$repo ${TENSEKAI_APT_SUITE:?} main" > /etc/apt/sources.list.d/tensekai-test.list
apt-get update
# Fail closed on foreign config without touching it.
mkdir /etc/tensekai
echo keep > /etc/tensekai/sentinel
if DEBIAN_FRONTEND=noninteractive apt-get install -y "tensekai=$DEB_V1" > /tmp/tensekai-collision.log 2>&1; then
    echo "unexpected collision acceptance" >&2; exit 1
fi
cat /tmp/tensekai-collision.log
grep -F "tensekai: existing unowned path: /etc/tensekai" /tmp/tensekai-collision.log
test "$(cat /etc/tensekai/sentinel)" = keep
rm /etc/tensekai/sentinel
rmdir /etc/tensekai
DEBIAN_FRONTEND=noninteractive apt-get install -y "tensekai=$DEB_V1"
test "$(dpkg-query -W -f='${Version}' tensekai)" = "$DEB_V1"
test "$(tensekai version)" = "$PHP_VERSION"
test -f /etc/tensekai/kamisho.toml
test -f /var/www/tensekai/htdocs/index.html
test -f /etc/tensekai/runtimes/current
test "$(stat -c '%u:%a' /var/lib/tensekai/processes)" = 0:700
test "$(readlink -f /usr/bin/tensekai)" = /usr/lib/tensekai/tensekai
sha="$(sha256sum /usr/lib/tensekai/release-manifest.json | cut -d' ' -f1)"
runtime=/var/lib/tensekai-runtime/releases/$sha
test -x "$runtime/php-cli"
test "$("$runtime/php-cli" -n -r 'echo PHP_VERSION;')" = "$PHP_VERSION"
echo keep-config > /etc/tensekai/operator.conf
echo keep-state > /var/lib/tensekai/processes/operator.state
inode="$(stat -c '%i' "$runtime/php-cli")"
# Package manager owns upgrades. Same payload in two distinct package
# versions tests dpkg lifecycle and retention, not a different PHP release.
DEBIAN_FRONTEND=noninteractive apt-get install -y "tensekai=$DEB_V2"
test "$(dpkg-query -W -f='${Version}' tensekai)" = "$DEB_V2"
test "$(stat -c '%i' "$runtime/php-cli")" = "$inode"
test "$(cat /etc/tensekai/operator.conf)" = keep-config
test "$(cat /var/lib/tensekai/processes/operator.state)" = keep-state
if tensekai installer update "$sha"; then exit 1; fi
DEBIAN_FRONTEND=noninteractive apt-get install -y --allow-downgrades "tensekai=$DEB_V1"
test "$(dpkg-query -W -f='${Version}' tensekai)" = "$DEB_V1"
DEBIAN_FRONTEND=noninteractive apt-get remove -y tensekai
test ! -e /usr/bin/tensekai
test "$(cat /etc/tensekai/operator.conf)" = keep-config
test "$(cat /var/lib/tensekai/processes/operator.state)" = keep-state
test -x "$runtime/php-cli"
DEBIAN_FRONTEND=noninteractive apt-get install -y "tensekai=$DEB_V2"
test "$(cat /etc/tensekai/operator.conf)" = keep-config
DEBIAN_FRONTEND=noninteractive apt-get purge -y tensekai
test "$(cat /etc/tensekai/operator.conf)" = keep-config
test "$(cat /var/lib/tensekai/processes/operator.state)" = keep-state
echo TENSEKAI_SIGNED_APT_LIFECYCLE_OK
