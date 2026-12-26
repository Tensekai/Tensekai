#!/bin/bash
# Run in a disposable Ubuntu 24.04 container, not on a production host.
set -euo pipefail
[[ "$(id -u)" == 0 && -f /.dockerenv ]]
repo=/test-repo
install -m 0644 "$repo/archive-keyring.gpg" /usr/share/keyrings/saker-test.gpg
printf '%s\n' "deb [signed-by=/usr/share/keyrings/saker-test.gpg] file:$repo noble main" > /etc/apt/sources.list.d/saker-test.list
apt-get update
# Fail closed on foreign config without touching it.
mkdir /etc/saker
echo keep > /etc/saker/sentinel
if DEBIAN_FRONTEND=noninteractive apt-get install -y sakerserver=0.0.1 > /tmp/saker-collision.log 2>&1; then
    echo "unexpected collision acceptance" >&2; exit 1
fi
cat /tmp/saker-collision.log
grep -F "sakerserver: existing unowned path: /etc/saker" /tmp/saker-collision.log
test "$(cat /etc/saker/sentinel)" = keep
rm /etc/saker/sentinel
rmdir /etc/saker
DEBIAN_FRONTEND=noninteractive apt-get install -y sakerserver=0.0.1
test "$(dpkg-query -W -f='${Version}' sakerserver)" = 0.0.1
test "$(sakerserver version)" = 8.5.13
test ! -e /etc/saker/master.toml
test "$(stat -c '%u:%a' /var/lib/saker/processes)" = 0:700
test "$(readlink -f /usr/bin/sakerserver)" = /usr/lib/sakerserver/sakerserver
sha="$(sha256sum /usr/lib/sakerserver/release-manifest.json | cut -d' ' -f1)"
runtime=/var/lib/saker-runtime/releases/$sha
test -x "$runtime/php-cli"
test "$("$runtime/php-cli" -n -r 'echo PHP_VERSION;')" = 8.5.13
echo keep-config > /etc/saker/operator.conf
echo keep-state > /var/lib/saker/processes/operator.state
inode="$(stat -c '%i' "$runtime/php-cli")"
# Package manager owns upgrades. Same payload in two distinct package
# versions tests dpkg lifecycle and retention, not a different PHP release.
DEBIAN_FRONTEND=noninteractive apt-get install -y sakerserver=0.0.2
test "$(dpkg-query -W -f='${Version}' sakerserver)" = 0.0.2
test "$(stat -c '%i' "$runtime/php-cli")" = "$inode"
test "$(cat /etc/saker/operator.conf)" = keep-config
test "$(cat /var/lib/saker/processes/operator.state)" = keep-state
if sakerserver installer update "$sha"; then exit 1; fi
DEBIAN_FRONTEND=noninteractive apt-get install -y --allow-downgrades sakerserver=0.0.1
test "$(dpkg-query -W -f='${Version}' sakerserver)" = 0.0.1
DEBIAN_FRONTEND=noninteractive apt-get remove -y sakerserver
test ! -e /usr/bin/sakerserver
test "$(cat /etc/saker/operator.conf)" = keep-config
test "$(cat /var/lib/saker/processes/operator.state)" = keep-state
test -x "$runtime/php-cli"
DEBIAN_FRONTEND=noninteractive apt-get install -y sakerserver=0.0.2
test "$(cat /etc/saker/operator.conf)" = keep-config
DEBIAN_FRONTEND=noninteractive apt-get purge -y sakerserver
test "$(cat /etc/saker/operator.conf)" = keep-config
test "$(cat /var/lib/saker/processes/operator.state)" = keep-state
echo TENSEKAI_SIGNED_APT_LIFECYCLE_OK
