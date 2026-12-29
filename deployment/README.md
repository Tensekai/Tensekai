# Linux service example (trusted loopback only)

Example systemd template, not a public Internet deployment. One service and Unix account per application. Install the verified binary and ini in /opt/tensekai-runtime, readable by the instance account, and put its private configuration in /etc/tensekai-runtime/myapp.toml. Keep the code tree read-only for the service account where practical; grant write permission only to application runtime directories. Example: create system user and group tensekai-runtime-myapp, choose a unique loopback port, configure its root as /srv/sites/myapp, then copy tensekai-runtime@.service to /etc/systemd/system/.

```sh
sudo systemctl daemon-reload
sudo systemctl enable --now tensekai-runtime@myapp
sudo systemctl status tensekai-runtime@myapp
sudo journalctl -u tensekai-runtime@myapp
sudo systemctl restart tensekai-runtime@myapp
```

Do not run as root. The unit restarts on failure and uses SIGTERM. Config updates and persistent source changes require restart; classic PHP source can be atomically replaced with OPcache revalidation. Direct TLS is supported on loopback; no native public multi-domain edge or live config reload yet. The example has not been tested on a deployed system. ProtectHome means /home-based roots are not available with this template. No production endorsement.

## Multiple isolated sites (edge example)

Use one separate Unix account and loopback service per domain, not a shared PHP process. In the v0.3 candidate configure `hosts = ["site-a.example.com"]` under each `[server]` with a unique port. A managed Caddy or Nginx edge may route exact domains to those ports; [Caddyfile.example](Caddyfile.example) shows the routing layout. This is an integration example, not a security-reviewed public deployment. The PHP application must explicitly trust only a controlled edge before using forwarded client addresses/schemes; Tensekai itself does not trust arbitrary forwarded headers. Test TLS, redirects, authentication and cookie flags before external exposure. Validate config with `tensekai-runtime --check-config /etc/tensekai-runtime/site-a.toml`; the actual server startup additionally tests certificate parsing and binding.

## Native multi-site router (v0.4 candidate)

Copy tensekai-runtime-edge.toml to /etc/tensekai-runtime/tensekai.toml and tensekai-runtime-edge.service to the systemd unit directory. Create a dedicated non-root edge user, and separate backend users/services as above. Start the backends on configured loopback ports, check the global route config with `tensekai-runtime check-sites --config /etc/tensekai-runtime/tensekai.toml`, then enable the edge service. Edit the route file atomically and use `systemctl reload tensekai-runtime-edge` to reload host mappings; invalid input keeps the old map. Changes to listener, TLS paths or admission limits require restart. Admin-controlled configs only. The edge overwrites incoming forwarding headers but the PHP application must explicitly configure trusted proxies if it consumes them. Do not expose public traffic or untrusted tenants before review. Current edge supports bounded buffered HTTP, not streaming or upgrades.


## Public CLI first-install preflight (candidate)

Before installing the global `tensekai` executable, run `/bin/bash deployment/check-cli-conflicts.sh` with the actual install user's PATH and check the intended destination separately. This read-only first-install check detects existing files, directories and dangling symlinks across PATH and standard Linux locations, including non-executable files. It does not execute an existing command, change files or grant permission to overwrite. Inspect an interactive user's shell aliases/functions separately (`type -a tensekai` in Bash). It cannot guarantee absence in all custom paths, package namespaces or future installs. On collision, stop global alias installation and use an explicit private absolute path until a naming decision is made. Future installer must use an ownership manifest, atomic no-clobber publication, verified upgrade/uninstall and check the actual destination again; never use force symlinks to replace unrelated system files. Systemd should use an absolute executable path. This is not the full installer and adds no HTTP-path work.

## Native ACME renewal timer (candidate)

Add `acme_email` to each intended Let's Encrypt site in the protected master configuration; omit it for manual certificates. Set the site's protected ACME webroot, verify public HTTP:80 and HTTPS:443 and use the native issuance instructions in [TLS-ROTATION.md](../docs/manual/tls.md). Inspect the sample `tensekai-acme-renew.service` paths (default `/opt/tensekai/tensekai` and `/etc/tensekai/kamisho.toml`) and change them to match the actual installation. Run the offline preflight as root before enabling. Then copy the two unit files into `/etc/systemd/system/` and run:

```sh
sudo /opt/tensekai/tensekai tls renew-all /etc/tensekai/kamisho.toml --plan
sudo systemctl daemon-reload
sudo systemctl enable --now tensekai-acme-renew.timer
sudo systemctl list-timers tensekai-acme-renew.timer
sudo journalctl -u tensekai-acme-renew.service
```

The timer runs twice daily with randomized delay, persistent catch-up, and a single oneshot service. It is not installed or enabled automatically by the current package. Real CA issuance and systemd operation on a deployed host still require validation.

The configurable policy candidate changes the example native ACME timer to hourly with five minutes randomized delay to observe ARI windows. Existing installations must update the unit and reload systemd. See TLS-ROTATION.md for global/site opt-out and fractional policy. The timer is still not automatically installed.

## Scheduled manual-primary failover (phase 4 candidate)

The existing hourly tensekai-acme-renew.timer now prepares/renews native standby material for explicitly opted-in acme_fallback sites without publishing it. For automatic activation/restoration, additionally copy tensekai-tls-failover.service and tensekai-tls-failover.timer to /etc/systemd/system/, adjust the executable/master config paths as needed, and run:

```sh
sudo /opt/tensekai/tensekai tls failover-all /etc/tensekai/kamisho.toml --plan
sudo systemctl daemon-reload
sudo systemctl enable --now tensekai-acme-renew.timer tensekai-tls-failover.timer
sudo systemctl list-timers tensekai-acme-renew.timer tensekai-tls-failover.timer
sudo journalctl -u tensekai-acme-renew.service -u tensekai-tls-failover.service
```

The selector runs every five minutes (local selection, no CA orders); the independent hourly job performs CA requests. Root-only, explicit installation; package does not install/enable units automatically yet. Global/site ACME renewal veto stops native CA orders, not local switching for a configured fallback. Both services share per-webroot locks: same-site CA order or publication can defer selection; other sites still processed. Scheduler, server readiness and lock contention mean timing is best-effort, not a hard deadline. Prefer default 75-minute margin or larger for many sites. Verify accepted revision and served certificate, not just publication-requested. Real systemd/live CA and expiry enforcement pending; see TLS manual.

## TLS notification delivery (candidate)

Optional top-level tls_notifications table in protected master TOML: directory is a dedicated pre-created canonical root-owned 0700 directory with protected ancestors; hook is an optional canonical protected root-owned executable. Create directory with `sudo install -d -m 0700 -o root -g root /var/lib/tensekai/tls-notifications` (ensure parent directories root-owned and not group/world-writable). Configure the hook to accept the absolute JSON event path as its sole argument, send it to your external monitoring/email/webhook service, and return 0 only on success. Hook runs as root, must be administrator-reviewed, uses fixed PATH/LC_ALL and no inherited environment; keep credentials in separate protected configuration, not event JSON or command line. The package supplies no provider-specific hook. Copy the optional notify unit files to /etc/systemd/system, adjust paths, run `sudo systemctl daemon-reload` and `sudo systemctl enable --now tensekai-tls-notify.timer`. Inspect `tensekai tls notify MASTER_TOML --status` and journal. At-least-once delivery; deduplicate downstream by event id. See TLS manual for limits and retention.
