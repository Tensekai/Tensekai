# Default installation candidate (unpublished)

The Debian candidate is built from the frozen qualified PHP 8.5.14 package.
Fresh install provisions a root-owned, stopped primary HTTP site on port 80 with
a non-login site identity, protected config and static document root
/var/www/tensekai/htdocs. Known hostname/IPv4 addresses and localhost are
explicitly allowed; unknown names fail closed. The installer does not acquire
ports, enable a service, make certificate requests, change a firewall, or
overwrite an existing unrelated path. HTTPS requires explicit certificate or
ACME configuration (80/443), not a cleartext listener on 443. Create additional
sites with separate identities, roots and exact hosts.

The default site has two PHP owner slots if PHP is present; static-only does
not start PHP threads. Review resource and generation limits before deploying
heavy applications. The standard service uses the systemd journal; its protected administrator log-state directory is /var/lib/tensekai/logs. It does not change the host's /var/log.
A trusted administrator upgrades with the standard package manager. Preserve
existing config, document root, tenant identities, runtime pins and active or
stopped state; remove/purge retain data. The CI exercises two package versions
of the same qualified payload, not a cross-core or PHP migration. Native
distribution packages and public signatures remain unpublished until the
complete release gate (including Kage+ decisions) passes.

## Native HTTPS qualification

The actual Debian candidate passed [native HTTP:80 / HTTPS:443 with two TLS virtual hosts](https://github.com/Tensekai/Tensekai/actions/runs/52143458575), distinct locally trusted test certificates, isolated PHP users, and refusal to start while a foreign listener owned port 443. This is not public Let's Encrypt issuance. For explicitly enrolled real domains use the native ACME procedure in [TLS](tls.md); no CA contact or automatic renewal is enabled by package installation.
