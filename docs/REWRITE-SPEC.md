> Historical design record. For the actual implemented Madosho.rules syntax and examples, use [the current reference](manual/madosho_rules.md). Older Madosho.rules names and proposed flags below are not the current grammar.

# Madosho.rules — language design draft
Status: design proposal only, parser not implemented. User decision 2026-12-04 supersedes earlier uppercase and .phrunner-routes proposals. Exact filename Madosho.rules (uppercase PH, lowercase runner, uppercase F), no leading dot or extension. Title-case directives and keywords (Rewrite, Redirect, Deny, Return, When, Not, File, Directory, And, Or); uppercase bracket flags [L,QSA]. No Apache/Nginx/Caddy drop-in compatibility claim.

## Discovery and ownership
Automatically discover Madosho.rules in each application's private root, outside public document root, in both standalone and hosting modes. No global routing file required. Admin config determines app root, optional explicit file override, domain/UID, permitted capabilities and upstreams; tenant may edit their own Madosho.rules without administrator intervention or server restart. An absent file on initial startup uses the safe default front controller. Never serve Madosho.rules even if misplaced under public root or reached through rewrite or alias. Admin security policy always enforced, before and after rewrite. Tenant cannot override vhost ownership, TLS, OS identity, resource ceilings, executable policy, protected files, filesystem boundary, other sites or arbitrary upstreams. Tenant edits do not require privileged config writes. Validate files under tenant permissions with race-safe path resolution; enforce bounded file size and compile resources.

## Recommended hybrid syntax (illustrative)
Simple directives one per line, braces for condition scopes, optional nesting with explicit And/Or/Not precedence and bounded depth. No mandatory semicolon, global enclosing block, or RewriteEngine On. UTF-8, blank lines and # full-line comments. Formal tokenization and quoting to be finalized before implementation; regex/replacement spaces require quoted strings. Conditions apply only within their block. Rules evaluated in written order, with immutable admin denies independent of tenant rule order.

```apache
Deny ^/private(?:/|$)
Redirect ^/old-page$ /new-page [R=301,L]
Rewrite ^/products/([0-9]+)$ /product.php?id=$1 [L,QSA]

When Not File And Not Directory {
    Rewrite ^/.*$ /index.php [END]
}

When Method POST {
    When Path ^/api/v1/ {
        Rewrite ^/api/v1/(.*)$ /index.php?route=$1 [END,QSA]
    }
}
```

Examples illustrate proposed syntax only. Place specific conditional rules before terminal catch-all in real configurations. Product.php requires future public entrypoint policy. Conditions should inspect current normalized path, method, allowed host/query/header values, file/directory beneath authorized document root. Define scope, precedence, evaluation order, quote/escape rules, case sensitivity and diagnostics precisely. No shell or arbitrary code.

Proposed flags: L stop current pass; END terminate all routing passes; NC case-insensitive regex; QSA append original query; QSD discard original query; R=301/302/303/307/308 explicit redirect; F 403; G 410; OR condition alternative only if retained alongside explicit Or (avoid redundant/ambiguous grammar). Final semantics (including whether/how internal rewrites trigger another pass, default query handling, conflicts, capture escaping) to be specified and tested before release. Unknown flags/directives are errors. Choose documented regex dialect, bounded compilation and matching, bounded passes/nesting; Rust regex does not support lookaround/backreferences in patterns. Only authorized public PHP entrypoints may execute, never serve source. Reject unsafe targets, traversal, response splitting and unauthorized external redirects or proxy destinations.

## Hot reload
Read and compile once on startup, keep immutable per-app snapshot in RAM. Monitor parent directory (create, modify, atomic rename, delete), debounce, validate and atomically publish new snapshot for that app only. In-flight requests retain pinned old snapshot. No PHP worker or gateway restart for ordinary routing edits. User-approved availability policy: if the first Madosho.rules is missing or invalid and there is no previously accepted snapshot, use the built-in front controller rather than returning HTTP 500 or refusing site activation. Never partially apply invalid rules. On invalid updates keep the last valid snapshot; on correction atomically activate the new valid snapshot. A deletion after successful activation must not silently remove protective rules; use an explicitly documented removal policy (a valid empty file can intentionally reset tenant routing). All administrator denies, filesystem restrictions, entrypoint policy and site isolation apply independently even during fallback. Tenant-defined denies/auth/redirects in a never-valid file are not enforced: prominently warn in diagnostics and docs. Security-critical sites may require an explicit administrator strict fail-closed policy instead of availability fallback. Admin server configuration validation remains strict. Watcher overflow reconciliation, manual admin/authorized site reload, hot reload concurrency tests, limits against tenant resource exhaustion. No per-request parsing, filesystem checks only as required by rules and access policy.

### Per-application error log
Exact proposed name Madosho.rules.errors.log in the private application root, created on first validation/read/reload failure. Append records, never truncate on normal startup, reload or recovery. Timestamp with timezone, severity, file name, line/column where known, bounded sanitized diagnostic/error code, and action taken (default front controller or last valid snapshot). No request URLs, credentials, environment, raw sensitive source or cross-site details. Log once per failed revision rather than per request; suppress repeated watcher events and cap diagnostic sizes. Optional recovery informational record. Log writable by the isolated tenant service identity, never a privileged gateway following tenant-controlled paths; use safe directory-relative no-symlink open, regular file validation, O_APPEND, restrictive permissions and bounded resource usage. Never serve this log, even if misplaced or reached through rewrite. Exclude log from reload watch triggers; log write failure must not break valid routing and should be reported via tenant-scoped service diagnostics. Document admin-configurable size/retention and safe rotation (append within active file, do not grow forever). Tests: invalid first file, failed update, corrected update, restart, per-site isolation, log append, invalid path/symlink, unavailable log, duplicate events, deletion and admin denies surviving every fallback. No implementation yet.

## Reference documentation
Version grammar and reference every supported directive, condition, flag, variable, capture, precedence, argument, default, error, conflict and security limit. Include executable standalone/hosting examples, migration guide from common Apache/Nginx/Caddy rules, and regression tests. Do not advertise until implemented and verified.

## Shared path policy prerequisite (pending CI)
The new routing.rs normalizer will be shared by Madosho.rules before and after rewrite. Decode percent encoding once, preserve raw REQUEST_URI, reject ambiguous separators, dot/hidden/vendor/config paths, repeated slashes and unauthorized PHP-like paths. Static opens use pinned public directory/openat2 with no symlink following. File/Directory conditions and rewritten targets must use a consistent confined policy; do not reintroduce check-then-open races or bypass admin denies. No Madosho.rules parser implemented yet.

## Unified static/PHP integration (planned)
No explicit static mode required. Existing allowed public static files served directly; approved nested PHP entrypoints (e.g. /api/index.php) executable even without root index.php. Rewrite may select approved script and effective query; preserve original REQUEST_URI, actual SCRIPT_FILENAME/SCRIPT_NAME/PHP_SELF and documented query semantics. No PHP controller means no PHP fallback; explicit SPA index.html rewrite possible. Tenant rules cannot authorize arbitrary executable/uploaded scripts, native Rust/WASM, arbitrary upstreams or bypass admin file boundaries. See STATIC-SITES.md.

## Future Madosho.rules name and restart-safe diagnostics (owner reconfirmed)

Retain Madosho.rules during development; future public name Madosho.rules (exact casing), and Madosho.rules.errors.log in the private application root after the official rebrand. Invalid syntax never turns a functioning static or PHP site into an automatic blanket 500. Retain validated last-good routing, or safe default static/front-controller if no valid revision exists; cache off during uncertain policy. Protected last-good state across restart, strict independent admin boundaries, error logging and future panel integration specified in [hosting control plane](HOSTING-CONTROL-PLANE.md). No parser implemented yet.


## Explicit header cache exclusions

```
Cache On
Cache Prefix /products TTL=60
NoCache Header X-JWT
NoCache Header X-Session-Token
```

Cache Headers On and Off have been removed. Only explicitly selected routes can be cached, even if an unconfigured response contains Cache-Control: public. Cached response headers are stored together with the body; HTTP freshness directives only constrain eligibility and TTL, never select an unconfigured route. NoCache Header NAME is a global absolute presence veto for both incoming request and origin response; names are case-insensitive valid HTTP field names, max 128 bytes, combined route/header rules max 64. Duplicate/invalid declarations reject the complete policy; values are not matched. The whole response bypasses cache lookup on a request veto and is not stored on a response veto. Headers themselves are not removed or changed. Existing built-in credential exclusions and public-response requirement cannot be overridden; unknown request headers continue to bypass under the current conservative request allowlist. New response vetoes additionally cover Authorization, Proxy-Authorization, X-API-Key and X-Auth-Token. Policy reload fences existing entries and in-flight fills. A cache hit cannot predict a changed origin response without executing PHP; use NoCache for all sensitive endpoints and purge after data changes. No automatic recognition of JWT strings in arbitrary response bodies. Validation pending on feat/cache-explicit-only, derived from the optimization candidate. NoCache Header remains optional and independent of route selection. Built-in Authorization/Cookie/Set-Cookie vetoes remain mandatory; authenticated per-principal caching is explicitly out of scope by owner decision. Public cache only.
