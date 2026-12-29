#!/usr/bin/env bash
# Tensekai official APT setup for Ubuntu amd64; intentionally does not start the service.
# Download and review this file before running it with sudo.
set -euo pipefail
fail() { printf 'Tensekai: %s\n' "$*" >&2; exit 1; }
[[ "$(id -u)" == 0 ]] || fail "Run with sudo bash install.sh"
[[ -r /etc/os-release ]] || fail "Cannot identify the operating system"
. /etc/os-release
[[ "${ID:-}" == ubuntu ]] || fail "This installer supports Ubuntu only"
suite="${VERSION_CODENAME:-}"
case "$suite" in noble|resolute) ;; *) fail "Unsupported Ubuntu release: $suite";; esac
[[ "$(dpkg --print-architecture)" == amd64 ]] || fail "This installer supports amd64 only"
base=https://tensekai.github.io/Tensekai/apt
expected=E838057B812A0773D5804EA58302BE8D184F49AD
keyring=/usr/share/keyrings/tensekai-archive-keyring.gpg
sourcefile=/etc/apt/sources.list.d/tensekai.sources
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
cat > "$tmp/tensekai.sources" <<EOF
Types: deb
URIs: $base/$suite/
Suites: $suite
Components: main
Architectures: amd64
Signed-By: $keyring
EOF
# Never overwrite an existing administrator-created source or symlink.
if [[ -e "$sourcefile" || -L "$sourcefile" ]]; then
  [[ -f "$sourcefile" && ! -L "$sourcefile" ]] && cmp -s "$sourcefile" "$tmp/tensekai.sources" ||
    fail "Existing $sourcefile differs. Review it manually; no change made."
fi
if [[ -L "$keyring" || (-e "$keyring" && ! -f "$keyring") ]]; then
  fail "Existing keyring is not a regular file; review it manually."
fi
if ! command -v curl >/dev/null || ! command -v gpg >/dev/null || [[ ! -s /etc/ssl/certs/ca-certificates.crt ]]; then
  apt-get update
  apt-get install -y --no-install-recommends ca-certificates curl gpg
fi
curl --proto '=https' --proto-redir '=https' --tlsv1.2 -fsSL "$base/archive-keyring.gpg" -o "$tmp/archive-keyring.gpg"
fingerprint=$(gpg --batch --show-keys --with-colons "$tmp/archive-keyring.gpg" | awk -F: '$1=="pub"{n++} $1=="fpr"&&!f{f=$10} END{if(n!=1||!f)exit 1;print f}')
[[ "$fingerprint" == "$expected" ]] || fail "Signing-key fingerprint does not match"
if [[ -e "$keyring" ]]; then
  cmp -s "$keyring" "$tmp/archive-keyring.gpg" || fail "Existing $keyring differs. Review it manually; no change made."
else
  install -m 0644 "$tmp/archive-keyring.gpg" "$keyring"
fi
if [[ ! -e "$sourcefile" ]]; then install -m 0644 "$tmp/tensekai.sources" "$sourcefile"; fi
apt-get update
if dpkg-query -W -f='${db:Status-Status}' tensekai 2>/dev/null | grep -qx installed; then
  printf 'Tensekai is already installed. No automatic upgrade or restart performed.\n'
else
  apt-get install -y tensekai
fi
dpkg-query -W -f='Tensekai package: ${Version}\n' tensekai
printf '\nInstalled. The installer does not start or enable Tensekai. Review /etc/tensekai/kamisho.toml (existing installations may retain master.toml) and port availability.\n'
printf 'When ready: sudo systemctl start tensekai.service\n'
