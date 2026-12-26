# Static HTTP, compression and SPA hosting

[Manual index](README.md) · [Configuration reference](configuration.md)

Verified development candidate [72ac727](https://github.com/Tensekai/Tensekai/commit/72ac727f1009447b08ce58e02f03d8a21c56ffcd), [full CI and performance gate](https://github.com/Tensekai/Tensekai/actions/runs/48510100156), [public CLI](https://github.com/Tensekai/Tensekai/actions/runs/48510100197). All three static integration suites passed. [Raw benchmark data](https://github.com/Tensekai/Tensekai/actions/runs/48510100156/artifacts/16386062655). This verifies the automated macroarea, not production readiness or dedicated compression throughput.

## Configure a site

The optional top-level worker `[static]` table is administrator-owned. Static-only sites do not initialize PHP. Set `[php] entrypoints = []` to explicitly disable PHP. The document root must be a strict subdirectory of the application root (default public). Only approved public assets are served, with no symlink following. Configuration changes require worker restart or an approved immutable revision.

| Worker key | Type / default | Valid range and effect |
|---|---|---|
| static.cache_max_age | integer, 0 | 0–31536000 seconds; non-HTML approved assets, HTML always revalidates |
| static.max_file_mib | integer, 1024 | 1–16384 MiB; source and chosen sidecar cap |
| static.stream_timeout_seconds | integer, 900 | 30–3600 seconds; checked on stream demand and read |
| static.gzip | boolean, false | Enable gzip negotiation for eligible static files |
| static.brotli | boolean, false | Enable Brotli negotiation for eligible static files |
| static.precompressed | boolean, true | Prefer eligible fresh sibling .gz/.br for enabled encodings |
| static.index_files | string array, ["index.html"] | 0–16 unique safe HTML basenames (.html/.htm), ordered; empty disables static index |
| static.directory_redirect | boolean, false | GET/HEAD slash redirect for real directories, not rewritten requests |
| static.directory_listing_prefixes | string array, [] | Up to 32 unique canonical ASCII slash-terminated URL prefixes; PHP-free sites only |
| static.spa_prefixes | string array, [] | Up to 32 unique canonical ASCII slash-terminated URL prefixes; PHP-free sites only |
| static.spa_index | string, "/index.html" | Canonical public HTML path |
| static.mime_types | table, {} | Up to 64 new extensions (lowercase alphanumeric, 1–24 characters), lowercase type/subtype <=127 characters; no parameters or built-in overrides |

Example static site (create the indicated public directory and index file first):

```toml
[server]
listen = "127.0.0.1:8080"

[application]
root = "/var/www/htdocs/example.test"

[php]
entrypoints = []

[static]
cache_max_age = 3600
max_file_mib = 1024
stream_timeout_seconds = 900
gzip = true
brotli = true
precompressed = true
index_files = ["home.htm", "index.html"]
directory_redirect = true
directory_listing_prefixes = ["/downloads/"]
spa_prefixes = ["/app/"]
spa_index = "/index.html"

[static.mime_types]
xyz = "application/x-example"
```

Use the existing worker configuration check before activation; see [CLI](cli.md). For a conventional mixed PHP site omit the explicit empty entrypoints list and configure approved PHP entrypoints as needed. SPA and listing do not apply on PHP-enabled sites.

## Cache validators and ranges

GET/HEAD return weak metadata ETags (device, inode, size, modification/change times including nanoseconds), Last-Modified rounded to seconds when available and not future, Cache-Control and Expires. ETags are not content digests or authorization. If-None-Match takes precedence over If-Modified-Since; weak list/wildcard matching can return 304 without a body. HTML always revalidates. Use fingerprinted filenames for long cache lifetimes.

Single byte ranges on identity representation return 206 or 416 for an unsatisfiable range; malformed, multipart or unknown-unit ranges are ignored. HEAD ignores Range. If-Range accepts an exact Last-Modified date at least 60 seconds old; weak tags do not match. 

```sh
curl -I http://127.0.0.1:8080/asset.txt
curl -i -H 'Range: bytes=0-99' http://127.0.0.1:8080/asset.txt
```

## Large files and streaming

The configured file cap applies to source and selected sidecar, including HEAD/range. Larger-than-allowed source returns 404. Selected bodies up to 64 KiB are buffered; larger bodies stream via one demand-driven 64 KiB blocking pread at a time from a pinned descriptor. Admission is retained through the stream and retained bytes. Metadata is checked before/after reads; mutation or read error terminates the response, never falls back to PHP. Prefer atomic deploy replacement. The timeout is checked on demand and read; it is not a guarantee of interrupting an unpolled client connection or blocked filesystem call.

## Gzip and Brotli

Enable either independently. Eligible textual/JSON/manifest/WASM/SVG static types only; already-compressed media, PHP and arbitrary upstream responses are not compressed. Accept-Encoding uses q values; explicit coding beats wildcard; absent header prefers identity; ties prefer br, gzip, identity. Duplicate coding qualities use the minimum. Range prefers identity if acceptable, otherwise returns a full encoded representation. If no representation is acceptable, return 406 no-store. Encoding negotiation uses Vary: Accept-Encoding and representation-specific weak validators; encoded responses do not support byte ranges. Compressed HEAD computes the encoded length.

Precompressed sidecars must be nonempty regular sibling files of an allowed existing source, within cap, not older than the source and not future-dated. Direct .gz/.br requests are not exposed as sidecars. Freshness is a timestamp heuristic, not proof of matching content. Generate trusted variants and publish together atomically.

```sh
gzip -k asset.js
brotli -k asset.js
curl -I -H 'Accept-Encoding: br' http://127.0.0.1:8080/asset.js
```

When no eligible sidecar exists, on-demand compression is bounded to 256 bytes–1 MiB input and four concurrent encoders per process (gzip level 4, Brotli quality 4/window 22). At saturation or outside bounds, negotiate another acceptable representation or return 406. No large dynamic or PHP response compression is claimed.

## MIME, indexes and directory behavior

The built-in MIME allowlist includes common HTML/CSS/JS/JSON/text, image, font, audio/video, PDF, WASM and webmanifest types. Custom MIME entries expose only explicitly configured new extensions; protected, source/config/secret and sidecar extensions are rejected. Values use lowercase letters/digits/underscore/dot/plus/hyphen in type and subtype. No MIME sniffing or content detection; nosniff retained. Do not place private files inside the public tree.

For slash-terminated paths, configured HTML indexes are tried in order. Safe basenames are <=128 characters, ASCII letters/digits/underscore/hyphen/dot, ending .html or .htm, and must pass shared path restrictions. Empty list disables static indexes. Existing PHP fallback remains when appropriate. With directory_redirect enabled, GET/HEAD to a real directory without slash gets 308 preserving the original encoded query, unless rewritten.

## SPA fallback

Explicit opt-in for PHP-free sites, only GET/HEAD, non-rewritten, extensionless missing paths with positive explicit Accept: text/html and configured prefix. Prefixes must be canonical slash-terminated ASCII paths <=512 characters with letters/digits/slash/underscore/hyphen. No wildcard-only Accept, existing objects, unsafe paths, denied routes, or missing dotted assets. The shell is an explicitly configured public HTML file, revalidated and served with Vary: Accept in addition to encoding Vary where applicable. Keep prefixes narrow (e.g. /app/) to avoid API namespace collisions. Index/SPA/redirect targets independently pass pinned Madosho.rules policy: any non-Pass is refused rather than recursively rewritten.

```sh
curl -i -H 'Accept: text/html' http://127.0.0.1:8080/app/account
curl -i http://127.0.0.1:8080/app/missing.js
```

The first request receives the shell if all eligibility conditions hold; the missing asset does not.

## Directory listing

Disabled by default. Enable explicit prefixes using the same prefix constraints as SPA, only for PHP-free sites. A real confined directory without an eligible index can render a listing. GET/HEAD only (405 otherwise); identity encoding only (406 if excluded). no-store, nosniff, restrictive CSP and no-referrer. Uses pinned directory descriptor and Linux /proc/self/fd; max 1024 scanned entries and 256 KiB generated HTML, error/over-limit gives 404. Lists only known static files and safe subdirectories after independent Madosho.rules checks. Hidden/protected names, unknown extensions, symlinks, special and non-UTF8 objects omitted. Escapes HTML and percent-encodes relative links, no parent link or absolute paths. Listing is not authorization. Remove the prefix to disable.

## Troubleshooting and rollback

- 404: check public root, known extension, configured cap, path confinement and Madosho.rules policy; never disable confinement to expose a file.
- 406: check Accept-Encoding, enabled codecs, sidecar freshness and on-demand size/concurrency limits.
- SPA does not load: check PHP is disabled, prefix, HTML Accept and shell path.
- Roll back by restoring the previous approved worker revision or removing optional settings and restarting. Long browser cache lifetimes may survive rollback; use versioned URLs.

## Verification and performance

Sources: [static_http.rs](../../src/static_http.rs), [routing.rs](../../src/routing.rs), [config.rs](../../src/config.rs), [main.rs](../../src/main.rs). Integration coverage: [validators/ranges](../../tests/static_http.py), [stream/compression](../../tests/static_stream_compression.py), [indexes/MIME/listing/SPA](../../tests/static_routes.py). The complete illustrative TOML above is source-reviewed; equivalent individual settings/behaviors were exercised by these suites, not every command or combined example independently.

Original fixed PHP baseline `4f446dc7006d7b8d6c10e1817e3bbeecc186c3db`:

| Workload | RPS | p95 | p99 |
|---|---:|---:|---:|
| /ping C25 | -0.092% | -0.767% | -4.263% |
| /ping C100 | +0.370% | -2.262% | -2.717% |
| /route/172/999999 C25 | -0.294% | -0.323% | -0.896% |

All passed. Dedicated static/compression throughput, enabled-feature costs and stable release audit remain separate release work. Historical batch notes are retained in [STATUS](https://github.com/Tensekai/Tensekai/blob/v0.3.0-rc.1/docs/STATUS.md) and [HTTP roadmap](https://github.com/Tensekai/Tensekai/blob/v0.3.0-rc.1/docs/HTTP-FEATURE-ROADMAP.md).
