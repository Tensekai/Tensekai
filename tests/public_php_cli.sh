#!/bin/bash
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
mkdir -p "$tmp/package" "$tmp/bin"
install -m 0755 "$root/scripts/tensekai" "$tmp/package/tensekai"
for n in tensekai-runtime tensekai-kami; do
    printf '#!/bin/sh\nprintf "%%s\\n" "%s" "$@"\n' "$n" > "$tmp/package/$n"
    chmod +x "$tmp/package/$n"
done
ln -s "$tmp/package/tensekai" "$tmp/bin/tensekai"
s="$tmp/bin/tensekai"
assert() {
    local expected="$1" actual; shift
    actual=$("$s" "$@") || { printf 'CLI invocation failed: %s\n' "$*" >&2; return 1; }
    if [[ "$actual" != "$expected" ]]; then
        printf 'CLI mismatch: %s\nExpected: %s\nActual: %s\n' "$*" "$expected" "$actual" >&2
        return 1
    fi
}
assert $'tensekai-runtime\n--php-version' version
assert $'tensekai-kami\nruntime-list\nmaster.toml' versions master.toml
assert $'tensekai-kami\nruntime-install\nmaster.toml\nphp85\nmanifest.toml\nstore\nabc' install master.toml php85 manifest.toml store abc
assert $'tensekai-kami\nruntime-package-check\nmanifest.toml\nabc' package check manifest.toml abc
for sub in capture plan stage approve; do
    assert "$(printf 'tensekai-kami\nphp-config-%s\narg with spaces' "$sub")" config "$sub" 'arg with spaces'
done
assert $'tensekai-runtime\n--ini-inventory' config inventory
assert $'tensekai-runtime\n--ini-defaults' config defaults
assert $'tensekai-runtime\n--ini-check\n8.5.13' config validate 8.5.13
assert $'tensekai-runtime\n--check-config\nfile.toml' config check file.toml
assert $'tensekai-kami\ntls-issue\nmaster.toml\nexample.com\nadmin@example.com\n--plan' tls issue master.toml example.com admin@example.com --plan
assert $'tensekai-kami\ntls-issue\nmaster.toml\nexample.com\nadmin@example.com\n--renew' tls issue master.toml example.com admin@example.com --renew
assert $'tensekai-kami\ntls-renew-all\nmaster.toml\n--plan' tls renew-all master.toml --plan
assert $'tensekai-kami\ntls-renew-all\nmaster.toml\n--status' tls renew-all master.toml --status
assert $'tensekai-kami\ntls-issue\nmaster.toml\nexample.com\nadmin@example.com\n--status' tls issue master.toml example.com admin@example.com --status
assert $'tensekai-kami\ntls-failover\nmaster.toml\nexample.com\n--plan' tls failover master.toml example.com --plan
assert $'tensekai-kami\ntls-failover\nmaster.toml\nexample.com\n--prepare' tls failover master.toml example.com --prepare
assert $'tensekai-kami\ntls-failover-all\nmaster.toml\n--plan' tls failover-all master.toml --plan
assert $'tensekai-kami\ntls-failover-all\nmaster.toml' tls failover-all master.toml
assert $'tensekai-kami\ntls-notify\nmaster.toml\n--status' tls notify master.toml --status
assert $'tensekai-kami\ntls-rotate\narg with spaces' tls rotate 'arg with spaces'
assert $'tensekai-kami\ntls-reconcile\narg with spaces' tls reconcile 'arg with spaces'
assert $'tensekai-kami\ntls-challenge-serve\nacme.toml' tls challenge-serve acme.toml
assert $'tensekai-kami\nextension-install\narg' extension install arg
assert $'tensekai-kami\nextension-import\narg' extension import arg
assert $'tensekai-runtime\n--ini-inventory-managed\n8.5.13' extension inventory 8.5.13
assert $'tensekai-kami\n--config\nmaster.toml' host --config master.toml
assert $'tensekai-runtime\nserve\n--config\nsites.toml' serve --config sites.toml
assert $'tensekai-runtime\n--config\npath with spaces' run --config 'path with spaces'
if "$s" runtime-install; then exit 1; fi
if "$s" php version; then exit 1; fi
"$s" --help | grep -q "tensekai install"
if "$s" config unsupported; then exit 1; fi
if "$s" --help | grep -Eiq '(sa''kerserver|sa''kerphp|ph''runner|fra''nner|sa''cker)'; then exit 1; fi
assert $'tensekai-runtime\nreset' reset
rm "$tmp/package/tensekai-runtime"
if "$s" version; then exit 1; fi
assert $'tensekai-kami\nruntime-list\nmaster.toml' versions master.toml
assert $'tensekai-kami\nprocess\nlist' process list
assert $'tensekai-kami\nprocess\nsave' process save
assert $'tensekai-kami\nprocess\nstart\n--site\nexample.com\n--name\nsync\n--cwd\n/srv/app\n--\nphp\nariel\nsync:run' process start --site example.com --name sync --cwd /srv/app -- php ariel sync:run
"$s" --help | grep -q "tensekai process"
if "$s" server process list; then exit 1; fi
test ! -e "$tmp/package/sa""kerphp"
test ! -e "$tmp/package/sa""ker-server"
assert $'tensekai-kami\ninstaller\ninventory' installer inventory
assert $'tensekai-kami\ninstaller\ncheck\npackage\nabc' installer check package abc
assert $'tensekai-kami\ninstaller\nplan\npackage\nabc' installer plan package abc
assert $'tensekai-kami\ninstaller\nstage\npackage\nabc\nstore' installer stage package abc store
assert $'tensekai-kami\ninstaller\ninit\n/opt/tensekai' installer init /opt/tensekai
assert $'tensekai-kami\ninstaller\nstatus\n/opt/tensekai' installer status /opt/tensekai
assert $'tensekai-kami\ninstaller\nselect-initial\n/opt/tensekai\nabc' installer select-initial /opt/tensekai abc
assert $'tensekai-kami\ninstaller\nprovision' installer provision
assert $'tensekai-kami\ninstaller\npublish-host' installer publish-host
assert $'tensekai-kami\ninstaller\nupdate\nabc' installer update abc
assert $'tensekai-kami\ninstaller\nrollback\nabc' installer rollback abc
assert $'tensekai-kami\ninstaller\nrecover' installer recover
if "$s" installer make-manifest package dev; then exit 1; fi
if "$s" installer apply package abc; then exit 1; fi
echo TENSEKAI_PUBLIC_PHP_CLI_OK
