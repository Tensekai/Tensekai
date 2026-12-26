#!/usr/bin/env bash
# Disposable Ubuntu 24.04 CI runners may ship a newer PGDG libpq.
# Build against the distribution ABI instead of weakening dpkg dependencies.
set -euo pipefail
. /etc/os-release
[[ "$ID" == ubuntu && "$VERSION_ID" == 24.04 && "$GITHUB_ACTIONS" == true ]]
sudo tee /etc/apt/preferences.d/tensekai-noble-libpq >/dev/null <<'EOF'
Package: libpq5 libpq-dev
Pin: release o=Ubuntu,n=noble
Pin-Priority: 1001
EOF
sudo apt-get update
apt-cache policy libpq5 libpq-dev
# PGDG clients/servers may depend on the newer libpq. No host database is
# used in CI (integration tests run their own containers).
remove=()
while IFS=$'\t' read -r name version status; do
    [[ "$status" == ii* && "$version" == *pgdg* ]] || continue
    case "$name" in libpq5|libpq5:*|libpq-dev|libpq-dev:*) ;; *) remove+=("$name-");; esac
done < <(dpkg-query -W -f='${binary:Package}\t${Version}\t${db:Status-Abbrev}\n')
sudo apt-get install -y --allow-downgrades libpq5 libpq-dev "${remove[@]}"
dpkg-query -W -f='${Package} ${Version}\n' libpq5 libpq-dev
[[ "$(dpkg-query -W -f='${Version}' libpq5)" == 16.* ]]
[[ "$(dpkg-query -W -f='${Version}' libpq-dev)" == 16.* ]]
[[ "$(pg_config --version)" == "PostgreSQL 16."* ]]
