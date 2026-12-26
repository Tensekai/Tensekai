#!/bin/bash
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/package" "$tmp/bin"
install -m 0755 "$root/scripts/sakerserver" "$tmp/package/sakerserver"
for n in phrunner phrunner-master; do
    printf '#!/bin/sh\nprintf "%%s\\n" "%s" "$@"\n' "$n" > "$tmp/package/$n"
    chmod +x "$tmp/package/$n"
done
ln -s "$tmp/package/sakerserver" "$tmp/bin/tensekai"
s="$tmp/bin/tensekai"
assert() {
    local expected="$1" actual; shift
    actual=$("$s" "$@") || { printf 'CLI invocation failed: %s\n' "$*" >&2; return 1; }
    if [[ "$actual" != "$expected" ]]; then
        printf 'CLI mismatch: %s\nExpected: %s\nActual: %s\n' "$*" "$expected" "$actual" >&2
        return 1
    fi
}
assert $'phrunner\n--php-version' version
assert $'phrunner-master\nruntime-list\nmaster.toml' versions master.toml
assert $'phrunner-master\nruntime-install\nmaster.toml\nphp85\nmanifest.toml\nstore\nabc' install master.toml php85 manifest.toml store abc
assert $'phrunner-master\nruntime-package-check\nmanifest.toml\nabc' package check manifest.toml abc
for sub in capture plan stage approve; do
    assert "$(printf 'phrunner-master\nphp-config-%s\narg with spaces' "$sub")" config "$sub" 'arg with spaces'
done
assert $'phrunner\n--ini-inventory' config inventory
assert $'phrunner\n--ini-defaults' config defaults
assert $'phrunner\n--ini-check\n8.5.13' config validate 8.5.13
assert $'phrunner\n--check-config\nfile.toml' config check file.toml
assert $'phrunner-master\ntls-issue\nmaster.toml\nexample.com\nadmin@example.com\n--plan' tls issue master.toml example.com admin@example.com --plan
assert $'phrunner-master\ntls-issue\nmaster.toml\nexample.com\nadmin@example.com\n--renew' tls issue master.toml example.com admin@example.com --renew
assert $'phrunner-master\ntls-renew-all\nmaster.toml\n--plan' tls renew-all master.toml --plan
assert $'phrunner-master\ntls-renew-all\nmaster.toml\n--status' tls renew-all master.toml --status
assert $'phrunner-master\ntls-issue\nmaster.toml\nexample.com\nadmin@example.com\n--status' tls issue master.toml example.com admin@example.com --status
assert $'phrunner-master\ntls-failover\nmaster.toml\nexample.com\n--plan' tls failover master.toml example.com --plan
assert $'phrunner-master\ntls-failover\nmaster.toml\nexample.com\n--prepare' tls failover master.toml example.com --prepare
assert $'phrunner-master\ntls-failover-all\nmaster.toml\n--plan' tls failover-all master.toml --plan
assert $'phrunner-master\ntls-failover-all\nmaster.toml' tls failover-all master.toml
assert $'phrunner-master\ntls-notify\nmaster.toml\n--status' tls notify master.toml --status
assert $'phrunner-master\ntls-rotate\narg with spaces' tls rotate 'arg with spaces'
assert $'phrunner-master\ntls-reconcile\narg with spaces' tls reconcile 'arg with spaces'
assert $'phrunner-master\ntls-challenge-serve\nacme.toml' tls challenge-serve acme.toml
assert $'phrunner-master\nextension-install\narg' extension install arg
assert $'phrunner-master\nextension-import\narg' extension import arg
assert $'phrunner\n--ini-inventory-managed\n8.5.13' extension inventory 8.5.13
assert $'phrunner-master\n--config\nmaster.toml' host --config master.toml
assert $'phrunner\nserve\n--config\nsites.toml' serve --config sites.toml
assert $'phrunner\n--config\npath with spaces' run --config 'path with spaces'
if "$s" runtime-install; then exit 1; fi
if "$s" php version; then exit 1; fi
"$s" --help | grep -q "tensekai install"
if "$s" config unsupported; then exit 1; fi
rm "$tmp/package/phrunner"
if "$s" version; then exit 1; fi
assert $'phrunner-master\nruntime-list\nmaster.toml' versions master.toml
assert $'phrunner-master\nprocess\nlist' process list
assert $'phrunner-master\nprocess\nsave' process save
assert $'phrunner-master\nprocess\nstart\n--site\nexample.com\n--name\nsync\n--cwd\n/srv/app\n--\nphp\nariel\nsync:run' process start --site example.com --name sync --cwd /srv/app -- php ariel sync:run
"$s" --help | grep -q "tensekai process"
if "$s" --help | grep -Eiq "(sakerserver|sakerphp|phrunner|franner)"; then exit 1; fi
assert 
if "$s" server process list; then exit 1; fi
test ! -e "$tmp/package/sakerphp"
test ! -e "$tmp/package/saker-server"
assert $'phrunner-master\ninstaller\ninventory' installer inventory
assert $'phrunner-master\ninstaller\ncheck\npackage\nabc' installer check package abc
assert $'phrunner-master\ninstaller\nplan\npackage\nabc' installer plan package abc
assert $'phrunner-master\ninstaller\nstage\npackage\nabc\nstore' installer stage package abc store
assert $'phrunner-master\ninstaller\ninit\n/opt/saker' installer init /opt/saker
assert $'phrunner-master\ninstaller\nstatus\n/opt/saker' installer status /opt/saker
assert $'phrunner-master\ninstaller\nselect-initial\n/opt/saker\nabc' installer select-initial /opt/saker abc
assert $'phrunner-master\ninstaller\nprovision' installer provision
assert $'phrunner-master\ninstaller\npublish-host' installer publish-host
assert $'phrunner-master\ninstaller\nupdate\nabc' installer update abc
assert $'phrunner-master\ninstaller\nrollback\nabc' installer rollback abc
assert $'phrunner-master\ninstaller\nrecover' installer recover
if "$s" installer make-manifest package dev; then exit 1; fi
if "$s" installer apply package abc; then exit 1; fi
echo TENSEKAI_PUBLIC_PHP_CLI_OK
phrunner\nreset' reset
if "$s" server process list; then exit 1; fi
test ! -e "$tmp/package/sakerphp"
test ! -e "$tmp/package/saker-server"
assert $'phrunner-master\ninstaller\ninventory' installer inventory
assert $'phrunner-master\ninstaller\ncheck\npackage\nabc' installer check package abc
assert $'phrunner-master\ninstaller\nplan\npackage\nabc' installer plan package abc
assert $'phrunner-master\ninstaller\nstage\npackage\nabc\nstore' installer stage package abc store
assert $'phrunner-master\ninstaller\ninit\n/opt/saker' installer init /opt/saker
assert $'phrunner-master\ninstaller\nstatus\n/opt/saker' installer status /opt/saker
assert $'phrunner-master\ninstaller\nselect-initial\n/opt/saker\nabc' installer select-initial /opt/saker abc
assert $'phrunner-master\ninstaller\nprovision' installer provision
assert $'phrunner-master\ninstaller\npublish-host' installer publish-host
assert $'phrunner-master\ninstaller\nupdate\nabc' installer update abc
assert $'phrunner-master\ninstaller\nrollback\nabc' installer rollback abc
assert $'phrunner-master\ninstaller\nrecover' installer recover
if "$s" installer make-manifest package dev; then exit 1; fi
if "$s" installer apply package abc; then exit 1; fi
echo SAKER_PUBLIC_PHP_CLI_OK
