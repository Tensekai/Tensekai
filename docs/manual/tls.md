# TLS, native ACME and certificate lifecycle

[Manual index](README.md) · [Historical implementation checkpoints](https://github.com/Tensekai/Tensekai/blob/v0.3.0-rc.1/docs/TLS-ROTATION.md)

The automated HTTPS/TLS/ACME macroarea passed full CI and the closing benchmark on 2026-12-10, including controlled Pebble real HTTP-01/ARI issuance and live supervisor activation. The exact v0.3.0 signed Ubuntu APT package subsequently passed the native dual HTTP/HTTPS and ACME timer lifecycle gates; the project host has been installed via APT and serves HTTPS with a production Let's Encrypt certificate following native staging verification. The installed opt-in renewal timer is active; a future real renewal has not yet been observed. External notification provider delivery and independent security review remain separate. Later sections retain implementation-phase descriptions for historical context; the closing verification and current APT status supersede their candidate/CI-pending status. This is not independent certification for every public deployment.

## Manual certificates

Worker [server.tls] certificate and private_key point to protected PEM files outside app root. Standalone listens only loopback; public master controls exact SNI/Host routing and each satellite terminates TLS. In dual mode choose https-only or both; redirect_https on TLS-only site handles bodyless HTTP GET/HEAD. No automatic redirect on both. See [configuration](configuration.md). For administrator rotation:

```sh
sudo tensekai tls rotate /etc/tensekai/kamisho.toml shop.example.com /root/certs/fullchain.pem /root/certs/key.pem /etc/ssl/certs/ca-certificates.crt site-cert-v2.toml
```

Absolute canonical protected root paths; source key private 0600, validate matching key, trust chain, hostname aliases and remaining validity. New immutable site-group-readable copy and revision, guarded publication and readiness; old certificate remains until successful generation change. Reconcile is idempotent on same leaf, requires later expiry for distinct leaf except initial pending mode. Rotate can intentionally replace with a shorter valid cert. Inspect accepted state; command success means publication requested.

## Let's Encrypt

Use dual public HTTP:80 / HTTPS:443, isolated runtime catalog, protected hot deploy, unique root-owned ACME webroot and valid public DNS aliases. Ensure external challenge reachability and CAA authorization. Create .well-known/acme-challenge under webroot with root-owned traversable nonwritable directories, token files 0644. Reserved GET challenge path before Madosho.rules/cache/PHP, validates token, no-store, no PHP fallback. HTTPS-only site challenge handled on shared HTTP ingress; dual application site handled per HTTP request including keepalive.

For first issuance without any certificate use site transport="both", initial_tls=true, acme_webroot, worker server.listen equal to HTTPS endpoint but omit server.tls. HTTP works, HTTPS rejects until validated certificate revision. Once active a certificate-free revision is rejected. See complete example in configuration.md. Do not use this mode for an application that cannot serve HTTP before TLS activation.

```sh
sudo tensekai tls issue /etc/tensekai/kamisho.toml shop.example.com admin@example.com --plan
sudo tensekai tls issue /etc/tensekai/kamisho.toml shop.example.com admin@example.com --dry-run
sudo tensekai tls issue /etc/tensekai/kamisho.toml shop.example.com admin@example.com
```

Plan offline; dry-run contacts staging, never deploys; normal command requests production certificate for all aliases, agrees to CA terms. Native Rust instant-acme pinned 0.8.5, no Certbot required; system OpenSSL and CA bundle remain used for certificate validation. --certbot and --certbot-dry-run explicitly use separately installed Certbot. State is private mode 0700 per-lineage directory adjacent to deploy revisions; account files 0600 separated production/staging, bounded order, exclusive webroot lock, challenge cleanup, unique issued key/cert. Hard kill can leave token file requiring administrator cleanup. Never serve the private state directory. Failed issuance/activation does not overwrite accepted generation. Real CA issuance not yet verified in CI.

## Automatic renewal

acme_email on site enrolls ACME management; manual certs not enrolled by default. Administrator installs example tensekai-acme-renew.service/.timer and enables timer after verifying paths:

```sh
sudo tensekai tls renew-all /etc/tensekai/kamisho.toml --plan
sudo systemctl daemon-reload
sudo systemctl enable --now tensekai-acme-renew.timer
sudo journalctl -u tensekai-acme-renew.service
```

The qualified v0.3.0 Ubuntu APT package already installs the timer and service units, stopped by default. Confirm their presence and paths before enabling. On historical standalone installs, verify and install the provided example units yourself. renew-all checks enrolled sites, isolates per-site failure and reports aggregate exit status. Current policy candidate changes timer to hourly with jitter. Older verified checkpoint uses 30 days before expiry and twice-daily timer.

Candidate root policy, one-line inline TOML:

```toml
acme_renewal = { enabled = true, strategy = "ari", percent = 67 }
```

Optional site override:

```toml
acme_renewal = { enabled = true, strategy = "percent", percent = 75 }
```

Global off vetoes site on; default on for enrolled sites. percent is elapsed validity, 50–90, default 67. 75% of 90-day validity is 67.5 days after notBefore; 75% of 45 days is 33.75. Safety margin scales with actual validity. ARI for receipt-backed production leaves uses persisted randomized target and CA retry-after, replacement identifier; other certificates use fractional fallback. ARI failure uses cached schedule or percent. No guarantee of public CA success; verify DNS/CAA, system time, account state and journal, accepted revision and served cert. Durable retry and journal alerts are implemented in the next candidate below; outbound notification delivery remains pending.

## Planned — not valid configuration yet

Automatic Certificate Failover: explicit manual-primary + native ACME standby; prepare before expiry (proposed 14 days configurable), keep manual priority until needed, separate renewal and validation, restore valid manual replacement automatically by default. No plaintext downgrade, fail closed if neither valid. Future Kantei can manage global/site renewal and delegate scoped settings to authorized customers; no existing panel API/controls. No DNS-01/wildcards or full end-to-end CA tests yet. These items must be documented here with exact implemented parameters and CI before being called complete.

## Automatic retry and status (candidate)

When an automatic order is due, Tensekai persists attempt state before the CA call, in root-only 0600 `renewal-attempt.json` inside the private lineage directory. The state is keyed by accepted leaf SHA-256 or `pending`. A crash or failure cannot reset the delay; successive attempts use 1, 2, 4, 8, 16, then 24 hours, with up to 15 minutes jitter capped at 24 hours. The hourly timer may observe the retry later. A different accepted leaf resets the sequence. Do not remove state to bypass CA limits. Explicit administrator issuance is separate. Issuance success records PublicationRequested, not verified deployment. Existing marker/readiness guards still apply. Corrupt or unsafe state fails closed. CA order-specific Retry-After is implemented in the following candidate; ARI refresh Retry-After remains separate. Automatic reuse is implemented by the following candidate; some failure cases still require manual reconciliation.

```sh
sudo tensekai tls renew-all /etc/tensekai/kamisho.toml --status
sudo tensekai tls issue /etc/tensekai/kamisho.toml shop.example.com admin@example.com --status
sudo journalctl -u tensekai-acme-renew.service
```

Status is read-only/offline and reports accepted leaf validity, strategy estimate, pending and retry outcome (Unix seconds); it does not contact the CA or assert live socket state. Journal events: TENSEKAI_ACME_ALERT with level pending, expired, critical (<=24h), warning (<=7 days), or renewal-failed; TENSEKAI_ACME_RETRY_DEFERRED includes attempts and next retry; TENSEKAI_ACME_PUBLICATION_REQUESTED marks successful request. Events may repeat on periodic checks; use system monitoring to deliver notifications. No email/webhook or panel notification delivery yet. Automatic failover is under development in the checkpoint below. Tests cover bounded backoff math, expiry levels and persisted interrupted order deferral without network; CI pending.

## Reuse after a failed certificate publication (candidate)

Automatic native orders persist a private `issued-recovery.json` receipt after storing the certificate/key and native leaf receipt, before asking the supervisor to publish. Receipt binds current accepted leaf (or pending first activation), master and worker configuration hashes and exact issued file hashes. At the next due retry, intact matching material is reused locally (`TENSEKAI_ACME_RECOVER_ISSUED`) rather than creating another CA order. The existing key/chain/hostname/expiry checks and expected source under publication lock still apply. This is not a bypass of trust or readiness. Different accepted leaf means a new lifecycle; expired or <=5-minute-valid recovery material is not reused. Changed configuration with the same leaf, tampered or missing material requires administrator review; no automatic new order in that case. Keep lineage state root-private; do not edit receipts or delete backoff to force orders. If a marker is pending or rejected, restore the accepted marker as documented before retry. Explicit administrative `tls reconcile` can deploy independently verified issued material. The small interval before a durable receipt is written (e.g. crash before files reach disk) cannot be recovered automatically. No new CLI flags or TOML settings. Offline tests deliberately reject a self-signed recovered certificate under production CA trust and detect tampering; positive real CA lifecycle remains open. CI pending.

## CA-imposed retry deadlines (candidate)

Native ACME observes error response `Retry-After` before the library converts it into an error. Accept decimal delay seconds or HTTP-date; keep the latest valid deadline if several are present. HTTP 429 or 503 with no valid header imposes one hour. Store the deadline (Unix seconds) in protected 0600 `production-ca-retry.json` or `staging-ca-retry.json` within the site's lineage directory. CA deadlines can exceed 24h; do not cap them to local exponential retry. Both the local retry and applicable CA hold must allow a new order. Native manual issue/dry-run and ARI also respect their environment's hold. Local already-issued material can still be reconciled; a CA hold alone does not increase local retry count. No new user-facing settings. `tensekai tls renew-all MASTER_TOML --status` prints `TENSEKAI_ACME_CA_RETRY_STATUS ... until=... deferred=true|false` for production. Journal `TENSEKAI_ACME_CA_RETRY_AFTER` / `TENSEKAI_ACME_CA_RETRY_DEFERRED` indicate the hold. Do not delete state to bypass rate limits. Root-only state corruption fails closed. If persistence fails, the operation fails; investigate disk errors before retrying. Holds are per lineage and environment, not a global guarantee against shared CA limits; external Certbot retains its own behavior. Parser and offline protected-state tests added; actual CA HTTP error/transport tests and end-to-end issuance remain pending. No arbitrary CA URLs or changes to trust policy.

## Manual-primary failover: protected selector (phase 1 candidate)

Opt in per site, without ordinary `acme_email`. This initial phase uses administrator-provisioned standby material; native Let's Encrypt standby issuance, automatic scheduling/renewal and fail-closed enforcement when both expire are **not yet implemented**. Use a test environment. Example within an existing compatible site:

```toml
[sites.acme_fallback]
email = "admin@example.com"
primary_certificate = "/etc/tensekai/certs/shop-manual.pem"
primary_private_key = "/etc/tensekai/certs/shop-manual.key"
standby_certificate = "/etc/tensekai/certs/shop-standby.pem"
standby_private_key = "/etc/tensekai/certs/shop-standby.key"
prepare_days = 14
activation_margin_minutes = 75
auto_restore = true
```

Paths canonical protected and immutable; private keys 0600. Optional trust_ca is a protected administrator-approved CA bundle for the two pre-provisioned pairs (default system trust); native ACME trust is unchanged. The standby may be omitted as a pair, but preparation-due is only an indication in phase 1. A valid primary is preferred outside the activation margin. During margin, a valid standby may replace it; use the lead time to avoid waiting for expiry. Restoration occurs when a new valid configured primary replaces the expired one while standby active and auto_restore=true; false keeps a usable standby, but restores a valid primary if standby becomes unusable. Never silently classify an unknown active leaf; reconcile configuration explicitly. Do not change standby paths while an older standby is still active without explicit reconciliation. No valid eligible certificate produces a critical error without publishing (existing revision remains; explicit server fail-closed expiry guard is a future requirement).

```sh
sudo tensekai tls failover /etc/tensekai/kamisho.toml shop.example.com --plan
sudo tensekai tls failover /etc/tensekai/kamisho.toml shop.example.com --apply
```

Default is read-only plan, no CA call. Apply publishes a validated revision only when a switch is needed; existing host/key/trust/expiry checks and source hash under publication lock apply. Expiry need not extend active certificate when switching lineages. Inspect actual accepted marker and served certificate; publication-requested is not activation. If marker is pending/rejected, resolve before retry. No automatic timer in phase 1. Offline fixture uses a private trust bundle and simulated acceptance; live switching and native standby CA lifecycle remain pending. CI pending.

## Native Let's Encrypt standby preparation (phase 2 candidate)

Omit both `standby_certificate` and `standby_private_key` in the opt-in `[sites.acme_fallback]` table. With the manual primary accepted, invoke:

```sh
sudo tensekai tls failover /etc/tensekai/kamisho.toml shop.example.com --prepare
sudo tensekai tls failover /etc/tensekai/kamisho.toml shop.example.com --plan
```

`--prepare` checks the preparation lead time and global/site `acme_renewal.enabled`; before due it is a no-op. On first due issuance the native production client uses a distinct standby lineage/account, its own CA hold and persistent local retry/recovery. All aliases, public system trust, key match, validity and unchanged source are verified before committing private `standby.json`; no worker marker change. A previously valid standby is reused, not reissued. Plan/apply can use that native standby with the same existing selection/rotation checks. `trust_ca` applies to manual/pre-provisioned pairs only; native standby always uses system CA trust. If explicit standby paths are set, `--prepare` rejects (no implicit replacement). Corrupt state or source mismatch requires admin review. Logs TENSEKAI_TLS_STANDBY_READY, NOT_DUE, DISABLED, CA_DEFERRED and RETRY_DEFERRED identify outcome; READY means stored, not activated. No new TOML keys. Independent standby renewal (including if expired), automatic scheduler and live fail-closed switching remain subsequent work. Offline tests exercise protected CA hold and untrusted/tampered material; positive real CA issuance remains unverified. CI pending.

## Independent native standby renewal (phase 3 candidate)

The existing `tls failover MASTER_TOML HOST --prepare` now also renews a committed native standby. Its own validity interval is used, not that of the manual primary. The existing global/site `acme_renewal` policy controls enablement and strategy (`ari` or `percent`, fallback 67% elapsed); expired/near-expiry standby is due but still respects local retry and CA-imposed hold. Valid material not due is reused. The new leaf must extend previous expiry, differ from primary and old standby, and pass system trust, hostname and key checks. Prior committed pointer is archived by leaf fingerprint before the atomic replacement; native material is retained privately. If the previous standby is still active, `--plan` reports `active=previous-standby` and `action=refresh-standby` unless restoration of a valid manual primary takes priority. `--apply` requests the corresponding protected revision; unknown leaves remain rejected. Preparing/renewing never changes the active revision itself. Use prepare then apply after checking state; actual activation requires supervisor acceptance. Logs TENSEKAI_TLS_STANDBY_RENEW_POLICY and TENSEKAI_TLS_STANDBY_ALERT show scheduling and expiration. No new config keys or flags. Archive cleanup, periodic orchestration, explicit fail-closed expiry and positive live CA tests remain pending. Offline tests cover CA hold on expired standby and rejection of untrusted refresh material; CI pending.

## Scheduled standby and local failover (phase 4 candidate)

Enable the existing hourly renewal timer and optional independent five-minute local failover timer (see [deployment instructions](../../deployment/README.md)). Hourly `tls renew-all` prepares/renews native standby where explicit standby paths are absent and effective CA renewal is enabled; explicit pre-provisioned standby is skipped. `tls failover-all MASTER_TOML` applies local selection, refresh and restoration for opted-in fallback sites, never contacts CA; `--plan` or `--status` reads and validates local selection without writes. Separate services prevent slow orders on unrelated sites from delaying local switches. Same-site issuance/publication locks still may defer work; timers are best-effort, not hard real-time. Retain default 75-minute margin or larger for many sites. A global/site CA renewal veto stops orders but does not disable local selection on opted-in fallback sites; remove fallback configuration to disable automatic local selection (explicitly reconcile the active pair first). Batch output TENSEKAI_TLS_FAILOVER_SITE / SITE_FAILED / SUMMARY; per-site failures continue and aggregate nonzero. Publication requested is not actual acceptance. No new TOML fields. Example units must be installed/enabled by root; no automated package installation yet. Explicit server-side fail-closed expiry guard, real CA/live systemd/acceptance and external notifications remain open. CI pending; closing macroarea benchmark mandatory.

## Optional rejection of expired certificates (candidate)

Default `reject_expired = false` preserves normal TLS behavior: clients that validate a served expired certificate typically display a warning; an unverified client may still connect. To require server-side rejection, set in the worker TOML:

```toml
[server.tls]
certificate = "/etc/tensekai/certs/site.pem"
private_key = "/etc/tensekai/certs/site.key"
reject_expired = true
```

Strict mode checks the exact loaded leaf at certificate selection for new TLS handshakes, refuses before notBefore or at/after notAfter and when the clock is unavailable, disables TLS resumption and early data. Existing connections are not forcibly closed; no per-HTTP-request check. This is a leaf time validity policy, not chain trust/revocation verification. TLS missing or malformed certificate/key still cannot establish HTTPS; pending managed first issuance remains separately supported. Applies to managed HTTPS/dual worker and direct TLS, not legacy edge. HTTP transport is unchanged and no automatic downgrade occurs. Use an approved immutable revision/hot deploy or restart to change this setting; rotation preserves it. If a valid fallback has already been activated, its own leaf validity is checked. Offline integration tests use intentionally unverified clients, an expired/default site, expired/strict site and valid strict site; real CA lifecycle still pending. CI pending. No intermediate benchmark.

## External TLS notifications (candidate)

Opt in at master level, before `[[sites]]`:

```toml
[tls_notifications]
directory = "/var/lib/tensekai/tls-notifications"
hook = "/usr/local/sbin/tensekai-tls-alert"
```

Pre-create dedicated root-owned 0700 directory and keep ancestors protected. Hook is optional, protected canonical root-owned executable. Without it events remain queued. External email/webhook/monitoring integration is an administrator-supplied executable (no provider bundled), invoked as root with only absolute private JSON path as argument, PATH=/usr/bin:/bin, LC_ALL=C, no inherited environment/stdin/output. Return 0 only after acceptance; use protected provider credentials outside queue. Events schema v1: id, host, kind, optional detail and expires (Unix seconds), created (Unix seconds); no private keys, email or CA account credentials. Kind includes active-warning/critical/expired, standby-warning/critical/expired, certificate-pending, renewal-failed, standby-failed, failover-failed/unavailable, failover-publication-requested (not activation). Scheduled failures and active/standby expiry observed during applicable renewal/selection operations; disabled non-fallback renewals are not actively monitored by this feature. Plan/status never enqueue. Dedup by host/kind/detail/expiry and UTC hour (warning UTC day); may repeat at bucket boundary. Queue max 4096 JSON events, failures to queue are logged nonfatal. Independent delivery up to 16 oldest pending per invocation, ten-second hook timeout plus one-second termination grace, retries unsuccessful on subsequent runs; delivered IDs retained 48h and cleaned on delivery runs. At least once: deduplicate by id at receiver if a process crashes between successful external send and local receipt. No notification hook runs in serving or renewal/selector process. Optional five-minute sample timer, explicit installation; see deployment README.

```sh
sudo tensekai tls notify /etc/tensekai/kamisho.toml --status
sudo tensekai tls notify /etc/tensekai/kamisho.toml
```

No full monitoring guarantee: failed queue writes, absent scheduler or hook, and disabled CA policy can prevent alerts. Inspect journal and outbox status. CI pending; actual provider/systemd deployment remains unverified.

### Controlled CA integration (candidate)

CI runs a disposable pinned Pebble CA with actual HTTP-01 validation, local test DNS, an ephemeral API trust root and the existing standalone responder. It exercises the shared issuance code, renewal order, account reuse, ARI, chain/key/hostname checks, recovery and standby history; only the Rust test binary can connect to this local test CA. Production/staging endpoints and platform verification are unchanged. Never install test CA roots into system trust. No new CLI or configuration. CI pending; live supervised deployment acceptance and public Let's Encrypt staging on an operator-controlled domain still need validation, plus final macroarea benchmark.

### Real issued certificate activation acceptance

The targeted Pebble lifecycle passed. Full CI now reuses those actual CA-issued multi-domain pairs in a live isolated supervisor test: first activation from pending, matching exact leaf and trust on both aliases, renewal, stable unrelated site, challenge availability, wrong key rejection, idempotent same leaf and older-leaf veto. Ephemeral root/private keys remain runner-local and are cleaned up, not artifacts. The test exercises real issuance followed by actual administrator reconciliation, not public Let's Encrypt scheduling. The closing candidate must pass full functional and fixed-baseline performance checks. An administrator must separately test public staging on their DNS/HTTP-reachable domain and deployed timers/hooks; no public domain or production account is available in CI. No new public configuration or commands.

## HTTPS / TLS / ACME — automated macroarea CLOSED (2026-12-10)

[x] Full native TLS/public dual ingress, rotation and initial activation, Let's Encrypt native client, ARI/percentage scheduling, persistent retry and recovery, manual-primary/native standby failover and independent timers, optional expiry rejection, notification outbox, real Pebble issuance/replacement and live multi-SAN supervisor acceptance. Exact verified candidate f8319e8fc296571286b8b71e31abb971421cb965; full CI [48482360097](https://github.com/Tensekai/Tensekai/actions/runs/48482360097), CLI 48482360056, all green including actual CA activation and paired benchmark. Fixed original baseline 4f446dc7006d7b8d6c10e1817e3bbeecc186c3db: /ping C25 RPS -0.069%, p95 +0.563%, p99 +5.058%; /ping C100 RPS -0.433%, p95 +0.401%, p99 +0.434%; /route/172/999999 C25 RPS -0.034%, p95 0%, p99 -1.256%. All passed. [Raw results](https://github.com/Tensekai/Tensekai/actions/runs/48482360097/artifacts/16371683143). This is a direct uncached PHP regression gate, not a TLS throughput benchmark. Public Let's Encrypt staging on an operator-controlled DNS-reachable domain, installed systemd timers and actual external notification provider remain operational acceptance items before stable production release. Track tokio AsyncFd::new deprecation/I/O safety audit before release; no change in this checkpoint. Automated HTTPS macroarea complete; no claim of public deployment validation or production readiness.
