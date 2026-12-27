# Installer and updates (Linux APT)

[Manual index](README.md)

Verified on Ubuntu 24.04 amd64, with the distro libpq 16 ABI: [candidate b4d34cd](https://github.com/Tensekai/Tensekai/commit/b4d34cddb8a8fd8cc39f554b72fba7d0ee245295), [full functional regression](https://github.com/Tensekai/Tensekai/actions/runs/48995938368), [CLI](https://github.com/Tensekai/Tensekai/actions/runs/48995938432). This is historical installer evidence. The updated signed APT engineering candidate on PHP 8.5.14 passed the [real default-site and coexistence gate](https://github.com/Tensekai/Tensekai/actions/runs/52141536312); distribution is not published yet. Debian and other Ubuntu versions require their own compatible builds and acceptance.

## Build and install

On the matching Linux amd64 build host, produce a full native release with scripts/build.sh and a trusted manifest SHA256. Build the package as an unprivileged user:

```sh
bash scripts/package-deb.sh 0.0.1 TRUSTED_MANIFEST_SHA256
sudo apt install ./dist/tensekai_0.0.1_amd64.deb
```

The package includes the embedded qualified default PHP runtime, PHP CLI, PHP-free master, launcher, default INI and systemd unit. ELF dependencies are derived from the actual binaries using dpkg-shlibdeps. No external PHP-FPM. Development maintainer metadata must be replaced before publication. Do not mix standalone engineering helpers with an APT installation.

The candidate installation generates a stopped default HTTP site at /var/www/tensekai/htdocs, with a dedicated non-login site identity and protected master/site configuration, immutable runtime path and live runtime catalog. It does not start, enable or bind the service, obtain a certificate, change a firewall, or change another server. Configuration and site files are preserved across upgrades and removal. See the [default installation candidate](default-installation-candidate.md) and [configuration reference](configuration.md).

The default public profile uses TCP 80 with an exact allowlist of localhost, current machine hostname and IPv4 addresses. Review hosts and PHP/site resource limits before deployment. To run HTTPS, configure a valid certificate and the isolated dual 80/443 profile or explicitly enable ACME; installation does not bind TLS without a certificate. Configure additional sites with distinct UID/GID, protected revisions, document roots and exact hosts. Then explicitly activate:

```sh
sudo systemctl enable --now tensekai.service
sudo systemctl status tensekai.service
sudo journalctl -u tensekai.service
```

Systemd delegates cpu, memory and pids controllers to the dedicated service and waits for native readiness notification. Readiness is worker/ingress startup, not a complete application health check. Validate the actual site with HTTP separately.

## Ownership and upgrades

| Path | Owner/purpose |
|---|---|
| /usr/bin/tensekai | dpkg-owned launcher link |
| /usr/lib/tensekai | dpkg-owned native payload |
| /usr/lib/systemd/system/tensekai.service | dpkg-owned unit |
| /etc/tensekai | generated once and retained administrator configuration |
| /etc/tensekai/runtimes | protected runtime catalog and active revision marker |
| /var/www/tensekai/htdocs | initial static site, retained operator content |
| /var/lib/tensekai/logs | protected log-state path; service output uses systemd journal |
| /var/lib/tensekai | root-private state and APT ownership ledger |
| /var/lib/tensekai-runtime/releases/<manifest-sha256> | retained immutable native artifacts |

The preinst refuses foreign directories, standalone ownership and conflicting service/CLI paths. All runtime store ancestors must be protected root-owned directories. Do not relax permissions to bypass it. Upgrading an active service records restart intent, stops it before unpacking and starts it after verification/configuration; brief downtime is expected. Failed start leaves a restart marker; inspect journal and package state, restore a trusted previous package if needed. No automatic APT rollback or physical reboot acceptance. Retain previous trusted .deb packages and backups; explicit downgrade is apt install --allow-downgrades with the previous package. The test uses different package versions containing identical native payload, not a real PHP version upgrade. Remove and purge retain configuration, process state and native store intentionally; explicit backed-up cleanup is the operator's responsibility. No migration from other hosting systems.

## Additional PHP runtimes

Build versioned packages from pinned SDKs with scripts/package-runtime.sh. Schema 2 contains the HTTP runtime, matching ZTS CLI and reviewed portable defaults; SHA256 and exact PHP version verified. Use tensekai package check MANIFEST_TOML SHA256, then tensekai install MASTER_TOML RUNTIME_ID MANIFEST_TOML STORE_DIR SHA256. Catalog additions are explicit; activation/INI override migration is separate; managed process CLI changes require master restart. See [PHP and databases](php-databases.md) and [CLI](cli.md).

## Signed APT snapshot

On a trusted release build host with an externally provisioned signing key, use:

```sh
bash scripts/package-apt-repository.sh /absolute/new/snapshot noble FULL_GPG_FINGERPRINT dist/tensekai_0.0.1_amd64.deb
```

Requires apt-utils, GPG and Python 3. Creates Packages, Packages.gz, Release, InRelease, Release.gpg and public archive-keyring.gpg, verifies signatures and publishes a new local directory without replacement. No private key export or remote publication. Distribute the public key over a trusted channel, configure signed-by explicitly; do not use trusted=yes. Public hosting, key custody/rotation, metadata freshness, actual release signing and final name remain release-engineering work.

Internal standalone inventory/check/plan/stage and transactional selection helpers exist for verification/development; they do not manage APT-owned files and are not an alternative supported public installation channel. Inventory/plan are read-only, stage requires independent trusted manifest digest and protected existing directory. Standalone rollback tested with simulated service control, not real automatic APT rollback.

## Gate

76 ordinary master tests and four privileged fixtures, signed APT lifecycle in clean container, real systemd activation, HTTP response, cgroup membership, active update, restart and removal, native runtime packages and live installation/INI migration passed. Original direct uncached benchmark baseline 4f446dc7006d7b8d6c10e1817e3bbeecc186c3db: ping C25 RPS -4.018%, p95 -0.956%; ping C100 -3.497%, +4.629%; route C25 -2.522%, +3.450%; all pass RPS >=95%, p95 <=110%. [Raw artifact](https://github.com/Tensekai/Tensekai/actions/runs/48995938368/artifacts/16626702323). Examples reviewed against source, not executed verbatim. Production soak, security review and supported distro/reboot/real-version upgrade acceptance remain pending.


The canonical Tensekai package uses a fresh namespace and does not adopt or silently overwrite the historical RC installation. Back up and explicitly migrate administrator configuration if an older preview is installed. The old immutable release remains separately accessible.
