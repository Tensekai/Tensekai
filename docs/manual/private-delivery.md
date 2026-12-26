# Protected internal and dynamic file delivery

[Manual index](README.md) · Verified automated candidate: [6ecbd30](https://github.com/Tensekai/Tensekai/commit/6ecbd308fcd243291ae3a522772a271bfa5f3782) · [CI](https://github.com/Tensekai/Tensekai/actions/runs/48752435558). Historical candidate notes remain in ROADMAP/STATUS.

## Worker configuration

```toml
[private_delivery]
allow_php = true
ghost_links = true
max_file_mib = 1024
stream_timeout_seconds = 900
max_inflight = 16
dynamic_spool_mapping = "files"
[private_delivery.mappings]
files = "private/downloads"
```

All optional as a table; allow_php and ghost_links default false. Ghost links require allow_php; dynamic_spool_mapping is optional, requires ghost_links and an existing mapping. Mappings: 1–16 distinct named disjoint existing directories relative to application root, outside public, no symlinks. Limits: max_file_mib 1–16384 (default1024), stream_timeout_seconds 30–3600 (default900), max_inflight 1–128 (default16). Apply via restart or approved revision. Paths are ASCII confined relative mapping paths; no dot segments/hidden files/PHP-like targets, symlinks, special files or hard-link aliases. PHP is trusted to authorize every grant. Never pass arbitrary user input as a file path.

## Direct authorized file response

```php
// Authenticate and authorize the requested file first.
if (($_SERVER['SERVER_PRIVATE_DELIVERY'] ?? '0') === '1') {
    header('X-Server-Internal: files/report.pdf');
    exit;
}
// Otherwise use a separately configured Nginx internal alias, Apache
// mod_xsendfile, or authorized PHP streaming fallback.
```

GET/HEAD and completed HTTP 200 PHP response only, no flushing; original body/headers replaced. Server streams from pinned regular descriptor, with range support, attachment filename, application/octet-stream, nosniff, no-referrer, private/no-store, no filesystem validators. No public path. Duplicate/malformed control or disabled feature fails closed; old X-Tensekai-Internal fails closed; X-Accel-Redirect and X-Sendfile are stripped, not implemented. Control headers stripped from inbound CGI and proxy/response boundaries. PHP cache bypassed for sites enabling allow_php. SERVER_SOFTWARE remains Tensekai/0.1 for compatibility; capability variables and explicit deployment settings are preferable to software-name detection.

## Ghost downloads

HTTPS-only, reserved /_server/download/<43-character token>, 256-bit random token. PHP functions return string relative URL or false; revoke returns bool. Check function_exists on portable deployments. SERVER_GHOST_DOWNLOADS=1 when enabled and effective HTTPS; otherwise 0. Options table:

| Option | Default | Constraint |
|---|---|---|
| ttl | 300 | integer 1–86400 seconds |
| max_downloads | 1 | integer 1–100 |
| resume | true | bool; true only with max_downloads=1 |
| bind_session | true | bool; per-link browser proof, not app-session validation |
| bind_ip | false | bool; effective trusted IP |

```php
// API endpoint: authenticate JWT/session and authorize file first.
$url = server_create_download('files/report.pdf', ['ttl'=>300, 'max_downloads'=>1, 'resume'=>true, 'bind_session'=>true]);
if ($url === false) { http_response_code(503); return; }
header('Content-Type: application/json');
echo json_encode(['url'=>$url]);
```

```js
const response = await axios.get('/api/download', {headers: {Authorization: 'Bearer ' + jwt}, withCredentials: true});
window.location.assign(new URL(response.data.url, response.request.responseURL || window.location.origin));
```

For separate same-site API origin, explicitly resolve URL against that API origin; credentials include, exact CORS origin and Access-Control-Allow-Credentials true required. Cross-site cookies may be blocked. Issuance adds a host-only Secure HttpOnly SameSite=Lax cookie scoped to the link; never expose proof in JSON. Browser navigation does not carry custom Authorization. Cookie proves possession of issuing browser, not continued login; revoke on logout if required. bind_session=false creates a shareable bearer link. Direct X-Server-Internal returns bytes instead of JSON; JWT-authenticated fetch/axios needs Blob/stream handling. Neither link design prevents copying already received bytes.

HEAD non-consuming; GET acquires exclusive lease. Single-use resume counts union of emitted byte ranges; no parallel acquisition; no-resume requires full transfer. At most max_downloads+128 successful lease acquisitions (partial/cancelled included); TTL and revoke checked during emission. Completion means server emitted bytes, not client wrote to disk; buffered/in-flight bytes cannot be recalled. Expired/consumed/revoked/wrong proof returns 404; concurrent transfer 409, invalid range 416, capacity 503 where applicable. Unknown or failed issuance returns false. Revoke using server_revoke_download($url) from trusted app logic; protect that endpoint.

## Generated downloads

```php
$url = server_create_download_from_data($pdfBytes, 'report.pdf', ['ttl'=>300]);
```

Binary-safe, zero-length supported; filename safe ASCII alphanumeric/dot/underscore/hyphen, no initial dot, max255. Max64 MiB per call and max_file_mib. <=1 MiB sealed anonymous memfd; larger Linux O_TMPFILE in configured spool mapping (no named fallback, supported filesystem required). Per-process anonymous quotas 64 MiB memory/512 MiB disk, KiB accounting. Larger files: generate incrementally in confined private application storage then use file API. Native incremental creation API not implemented. Descriptor cleanup on expiry/consumption/revocation/last reference; local periodic cleanup 15 seconds. PHP string creation itself uses PHP memory.

## Shared master registry

Opt-in `shared_downloads = true` in the existing master [[sites]] entry; isolated users and cgroups required. One registry of 256 grants per site, anonymous quotas 64 MiB/512 MiB shared across generations. Inherited private Unix descriptor broker, no filesystem path in RPC. File descriptor pins original file; metadata changes invalidate grant. Hot deploy and satellite restart preserve unused grants and completed range accounting; crash with active uncertain lease revokes it. Master restart invalidates registry. Disabled worker feature or smaller current size limit denies old grant; changing mapping configuration alone is not retroactive revocation. Separate master hosts do not share grants; route to issuing origin or provide external architecture. Broker failure never falls back to local grants. Standalone and non-shared sites use process-local registry. Quotas do not replace OS/cgroup limits.

Existing site ingress controls remain active; reserved namespace bypasses application rewrite and PHP/proxy routing. Optional structured worker logging adds fixed events download_issued, download_authorized, download_denied, download_consumed, download_revoked; no raw token, proof, filename or query. Existing access log records body outcome, not disk receipt. No actual browser CORS acceptance or separate-host distribution verified.


## Private & Dynamic File Delivery — automated macroarea CLOSED (2026-12-11)

Verified source [6ecbd30](https://github.com/Tensekai/Tensekai/commit/6ecbd308fcd243291ae3a522772a271bfa5f3782); [full regression and benchmark](https://github.com/Tensekai/Tensekai/actions/runs/48752435558), [PHP CLI](https://github.com/Tensekai/Tensekai/actions/runs/48752435520), [raw paired results](https://github.com/Tensekai/Tensekai/actions/runs/48752435558/artifacts/16504352761). Both workflows green; SERVER_PRIVATE_DELIVERY_OK, SERVER_GHOST_DELIVERY_OK, registry/wire/master broker tests and managed post-deploy range/revoke/restart fixture passed. Original fixed baseline 4f446dc7006d7b8d6c10e1817e3bbeecc186c3db: ping C25 RPS -4.168%, p95 -2.103%, p99 -10.088%; ping C100 +1.207%, -0.278%, +0.631%; route C25 -1.554%, +1.776%, +2.812%; all passed. This is direct uncached PHP screening, not feature-enabled download throughput. Consolidated manual and TOML reference below/linked; examples source-reviewed, not all verbatim browser tests. No live cross-site browser/CORS test, multi-host token replication, client disk receipt or production-readiness claim. Dedicated operational soak and final security gate remain. Next HTTP/3 QUIC, optional process/cron, installer/migration/update, production acceptance and final security hardening before release.
