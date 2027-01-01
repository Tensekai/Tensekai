# Native Process Manager

[Manual index](README.md) · [CLI](cli.md) · [Configuration](configuration.md)

Verified source [806364a](https://github.com/Tensekai/Tensekai/commit/806364a3efe0079d23a61dd5f855fdc928e8a59e), [full regression and fixed-original benchmark](https://github.com/Tensekai/Tensekai/actions/runs/48930371322), [CLI](https://github.com/Tensekai/Tensekai/actions/runs/48930371289). Automated macroarea acceptance passed; not a production release.

## Purpose and prerequisites

Supervise foreground background services (application sync workers / Workerman, queues and similar commands) without PM2 or Forever. Optional, PHP-free master supervision, independent of HTTP dispatch. No internal cron: use Linux crontab or systemd timers; future Kantei panel manages the real OS entries.

Enable only on a root-launched isolated master with dedicated protected cgroup v2 parent, cpu/memory/pids controllers available, unique unprivileged site UID/GID and canonical root-owned state directory mode 0700. All ancestors must be root-owned and not group/world writable. Create the state directory before starting the master; use the same path across restarts. Do not share a state directory between masters. Example fragments, not a complete host configuration:

```toml
# top level master TOML
process_state_dir = "/var/lib/tensekai/processes"
# existing isolate_users=true and cgroup_parent required
```

For managed PHP register the companion in the existing runtime catalog:

```toml
[runtimes.php85]
binary = "/opt/tensekai/runtimes/php85/runtime"
php_version = "8.5.14"
[runtimes.php85.cli]
binary = "/opt/tensekai/runtimes/php85/php-cli"
sha256 = "REPLACE_WITH_VERIFIED_64_HEX_DIGEST"
```

Full distribution contains php-cli and php-cli.sha256 from the matching native PHP build. Install root-owned protected immutable CLI binary and check its digest against a trusted artifact; the placeholder is not a usable checksum. Master verifies native ELF, digest, exact PHP version, CLI SAPI and ZTS under the site identity. Bare executable php selects that site's startup revision companion, never /usr/bin/php. Site php.ini and approved extension paths are passed to the CLI; implicit ini scanning is disabled. Absolute external executables are also supported; no shell is implicit. The stock CLI does not inherit HTTP worker-specific native functions, caches or database pools. Live HTTP runtime/config changes do not automatically migrate running background services; coordinated deploy/restart and extra-runtime companion installation remain follow-ups.

## Register and operate

```sh
sudo tensekai process start --site app.example.com --name sync --cwd /srv/myapp -- php bin/console app:sync
sudo tensekai process list
sudo tensekai process status --site app.example.com --name sync
sudo tensekai process logs --site app.example.com --name sync --bytes 8192
sudo tensekai process watch --site app.example.com --name sync --after 0
sudo tensekai process restart --site app.example.com --name sync
sudo tensekai process save
sudo tensekai process stop --site app.example.com --name sync
```

Commands above assume default state path. For a different directory use process --state-dir PATH before the subcommand. Start with -- and argv registers a new definition and starts it; start with site/name only starts an existing one. Update supplies a full replacement definition using the same options as registration; only stopped CLI registrations may be updated/deleted. Update leaves the service stopped; start explicitly. Delete retains protected history and logs. TOML definitions must be changed in administrator configuration. Definitions and intent are persisted on transitions; save is an explicit durable checkpoint, not a prerequisite for normal restoration. The master restores desired running services when restarted; intentional stopped and completed/failed jobs remain stopped/terminal. Boot activation requires the OS service manager. No claim of exactly-once effects in application code.

| Registration/update option | Default / constraint |
|---|---|
| --site HOST, --name NAME, --cwd PATH | Required; known site/alias, 1–64 ASCII alphanumeric/underscore/hyphen name starting alphanumeric; absolute cwd |
| -- EXECUTABLE ARGS... | Literal php selector or absolute executable; max 128 args |
| --restart always\|on_failure\|never | CLI always; declarative policy defaults on_failure |
| --max-retries N | 10, 0–1000 |
| --cpu-millis N | 1000, 10–128000; 1000 = one CPU |
| --memory-mib N | 256, 64–1048576 |
| --pids-max N | 64, 16–4096 |
| --env KEY=VALUE | Repeat; CLI default PATH=/usr/bin:/bin; avoid secrets in shell history |
| --log-max-mib N | 8, 1–64 |
| --log-rotations N | 3, 0–8; combined stdout/stderr cap 256 MiB |
| --health-tcp ADDRESS | Disabled unless configured; numeric loopback IP:port |
| --health-interval-ms N | 5000, 500–3600000 |
| --health-timeout-ms N | 1000, 50–5000 and <= interval |
| --health-grace-ms N | 15000, 0–3600000 |
| --health-failures N | 3, 1–100 |
| --health-restart | Opt-in restart with bounded retry policy; incompatible with never |
| --downtime-alert-ms N | 30000, 0 disables, max 86400000 |

Health probes measure TCP reachability, not protocol readiness or ownership of the endpoint. Without health restart they only report health. Logs --stderr selects stderr, --bytes 1–32768 (default 8192). Logs CLI escapes unsafe control characters; API returns base64. Changing retention may prune old logs on stopped update. Max 64 supervised processes per master, each with separate cgroup limits; site HTTP limits do not encompass independent background process cgroups.

## Declarative alternative

Append under the relevant existing [[sites]] entry:

```toml
[[sites.processes]]
auto_start = true
[sites.processes.command]
name = "sync"
executable = "php"
args = ["bin/console", "app:sync"]
cwd = "/srv/myapp"
env = { PATH = "/usr/bin:/bin" }
[sites.processes.command.policy]
restart = "always"
max_retries = 10
initial_delay_ms = 1000
max_delay_ms = 60000
stable_ms = 30000
stop_timeout_ms = 15000
downtime_alert_ms = 30000
[sites.processes.command.logs]
max_mib = 8
rotations = 3
[sites.processes.limits]
cpu_millis = 1000
memory_mib = 256
pids_max = 64
```

auto_start defaults false, command and limits required. Optional command.health table: tcp, interval_ms, timeout_ms, startup_grace_ms, failure_threshold, restart_on_unhealthy (defaults and bounds as above). Initial delay 100–60000 ms; max delay >= initial and <=3600000 ms; stable 1000–86400000 ms; stop timeout 100–300000 ms (master shutdown has separate 30s drain deadline). Policy defaults: restart=on_failure, max_retries=10, initial_delay_ms=1000, max_delay_ms=60000, stable_ms=30000, stop_timeout_ms=15000, downtime_alert_ms=30000. Declarative args/env default empty; optional health disabled. At most 128 env entries and arguments each; each value/argument <=8192 bytes. Log per stream max_mib × (rotations+1) <=128 MiB. Definition environment and arguments together bounded 65536 bytes; no inherited environment. Do not use a daemonizing command as the foreground leader.

## Observation and panel contract

Root-only Unix socket control.sock in state directory; SO_PEERCRED verifies UID 0 both ways. Version 1 JSON, four-byte big-endian length prefix, max 128 KiB frame. Request {version:1,operation:{op:...}}; response {version:1,ok,data}. Local administrative API only, not a tenant-facing network API. Operations: list, save, status, start, stop, restart, register, update, delete, logs, events. Site identity resolved by master, never supplied as a UID/GID by the caller. Status exposes phase, PID, fault, uptime/downtime, health, cgroup counters, php_cli_version and event cursor. Events returns bounded pages (up to 16), next/latest and gap when older events have rotated. Store per-site/process cursor and detect gaps; watch polls and outputs JSON lines. History is root-private bounded JSONL (1 MiB plus four rotations); not a permanent external audit archive. Process stdout/stderr remain private and separate from lifecycle events.

Lifecycle kinds include start_requested, started, spawn_failed, exited, restart_scheduled, restart_limit, stop_requested, kill_requested, stopped, recovered, health_healthy, health_unhealthy, unexpected_exit, downtime_exceeded, memory_limit, pid_limit, supervision_fault. Resource events indicate counter increments, not necessarily OOM death. Recovery means respawn, not application readiness; health remains separate. Supervision faults emit best-effort journal event, otherwise protected diagnostic log. Incident duration is monotonic within the master lifetime. No exact duration across abrupt master death. Panel must independently enforce tenant authorization, deduplicate events, persist delivery receipts, retry and configure providers (Telegram, ntfy, email, webhooks); never expose raw app logs or credentials by default. No notification provider runs in the HTTP path.

## Acceptance and remaining work

CI passed 72 ordinary master tests and separately both privileged fixtures; TENSEKAI_PROCESS_FLEET_OK, TENSEKAI_MANAGED_PHP_CLI_OK, TENSEKAI_MASTER_CRASH_RESTORE_OK. Tested real child lifecycle, separate site lookup, log rotation, failure budget, state restoration, packaged PHP CLI and HTTP master SIGKILL recovery with owned groups. Full previous regression and original fixed direct-PHP benchmark passed. Examples above source-reviewed, not individually executed verbatim. Host reboot/systemd installation acceptance, broader enabled-feature soak, final security hardening and complete release/upgrade handling remain outstanding. No production-ready claim.
