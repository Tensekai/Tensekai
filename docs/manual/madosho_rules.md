# Madosho.rules reference — implemented grammar

`Madosho.rules` is the optional routing DSL; it is **not** the private `Madosho` TOML application declaration. The canonical release candidate reads this filename only. Previous preview names are not loaded; historical private files remain denied over HTTP.

[Manual index](README.md) · Sources: src/madosho_rules.rs, src/madosho_rules_live.rs, src/http_cache.rs, src/routing.rs, src/main.rs. This reference supersedes historical Madosho.rules design examples.

## File and matching

Place the exact file `Madosho.rules` in the private application root (not public). It is automatically discovered, compiled in memory and reloaded; no engine-on directive or semicolons. UTF-8, one directive per line; blank lines and full-line # comments are supported. Inline comments are not supported. Commands/keywords are case-sensitive Title-case, flags uppercase and comma-separated without whitespace. Double-quote a token containing whitespace; escaped double quote is recognized within a quoted token. Regex uses Rust regex (no lookaround or pattern backreferences), applied to the normalized path with leading slash, not query or hostname. Anchor explicitly with ^ and $. Use capture groups $1 through $9 if present in the pattern; $$ represents a literal dollar. Captures are encoded when expanded. Query captures cannot inject additional query separators. Targets must be local absolute paths starting with one slash, no fragment, literal percent encoding in target path, external URL or traversal. Expanded targets are validated again.

## Routing directives

| Directive | Arguments | Behavior |
|---|---|---|
| `Deny REGEX [NC]` | Pattern; optional NC | Deny original or rewritten target regardless of rule order |
| `Rewrite REGEX /target [FLAGS]` | Pattern and local target, optional query | Internal rewrite |
| `Redirect REGEX /target [FLAGS]` | Pattern and local target | Client redirect, default 302 |
| `Return STATUS` | 204, 403, 404, 410 or 503 | Terminal status within current condition |
| `When CONDITION {` | Condition plus opening brace | Nested conditional scope; close with standalone } |

Evaluation first checks all matching Deny rules (including scoped rules), then first applicable non-Deny rule in file order; checks Deny again against rewritten destination. Single pass: no rewrite loop, no automatic second pass. L and END are accepted terminal flags but all rewrites/redirects already terminate in this implementation. Admin filesystem and entrypoint constraints remain absolute.

| Flag | Valid for | Meaning |
|---|---|---|
| NC | Deny, Rewrite, Redirect | Case insensitive rule regex |
| QSA | Rewrite, Redirect | Append original query to explicit target query |
| QSD | Rewrite, Redirect | Discard original query (explicit target query retained) |
| L / END | Rewrite, Redirect | Terminal; aliases in current single-pass engine |
| R=301 / 302 / 303 / 307 / 308 | Redirect only | Redirect status |

Without a target query, original query is preserved unless QSD. A target query replaces original unless QSA. QSA and QSD conflict; duplicates and unsupported flags reject the entire file. Conditions: `File`, `Directory`, `Method GET` (uppercase method), `Path REGEX`, optional `Not` before an atom, combined with `And` and `Or`; And binds more tightly than Or, nested scopes AND together. File/Directory use confined public-root checks; unsafe probes deny. No arbitrary scripting or shell.

### Products, redirects, restricted paths

```apache
Deny ^/private(?:/|$)
Redirect ^/old-page$ /new-page [R=301,L]
Rewrite ^/products/([0-9]+)$ /index.php?id=$1 [L,QSA]
When Method POST And Path ^/legacy/ {
    Return 410
}
```

/products/42?lang=it becomes /index.php?id=42&lang=it internally. The browser retains the original URL. /old-page?lang=it redirects to /new-page?lang=it. /private/x denied. Only configured PHP entrypoints can execute.

### PHP front controller, nested API and static SPA

```apache
When Path ^/api(?:/|$) {
    When Not File And Not Directory {
        Rewrite ^/api(?:/.*)?$ /api/index.php [L]
    }
}
When Not File And Not Directory {
    Rewrite ^/.*$ /index.php [END]
}
```

For this example configure /index.php and /api/index.php in [php].entrypoints. More specific rules must precede catch-all. Ordinary PHP applications with /index.php also have built-in front-controller behavior; no Madosho.rules required for that default. Static SPA (separate example, only static deployment):

```apache
When Not File And Not Directory {
    Rewrite ^/.*$ /index.html [L]
}
```

### Forwarding Authorization

```apache
Authorization Off
```

On (default) or Off, once, top-level only. Off disables forwarding the Authorization header to PHP; it is not Basic Auth or authentication. Worker [php].forward_authorization is a separate admin setting; the Madosho.rules cannot override an administrator's disabled forwarding.

## Public response cache

Cache is off unless explicitly enabled and a matching route is selected. All directives top-level.

```apache
Cache On
Cache Exact /catalog TTL=120
Cache Prefix /products TTL=60
Cache Match ^/news/[0-9]+$ TTL=300
NoCache Exact /products/availability
NoCache Prefix /account
NoCache Match ^/admin(?:/|$)
NoCache Header X-JWT
NoCache Header X-Session-Token
```

| Form | Purpose |
|---|---|
| Cache On / Cache Off | Once, default off |
| Cache Exact PATH TTL=N | Exact path, seconds 1–86400 |
| Cache Prefix PATH TTL=N | Path-segment prefix |
| Cache Match REGEX TTL=N | Rust regex |
| NoCache Exact/PREFIX/Match (spell `Prefix`) | Absolute route veto; no TTL |
| NoCache Header NAME | Case-insensitive header presence veto on request and response |

Use exact spelling `NoCache Exact`, `NoCache Prefix`, `NoCache Match`. `Cache Headers On/Off` is removed; `/product/:id` is not a parameter syntax: use regex. Selection uses original normalized path: exact > longest prefix > unique regex. Equal-priority ambiguity bypasses. NoCache matches original and effective paths regardless of order. Header veto checks presence, not values. Cache rules do not remove headers. Authentication/cookies and other unsafe conditions override user rules.

PHP must explicitly declare a public response, e.g.:

```php
header('Cache-Control: public, s-maxage=60');
header('Content-Type: application/json');
echo json_encode(['products' => []]);
```

Only eligible anonymous GET, bounded complete HTTP 200 and explicit public response intent are cached; TTL is limited by s-maxage or max-age. Cookies, authorization, conditional/range requests, unknown request headers, Vary, response encodings, Set-Cookie, private/no-store/no-cache and other unsafe cases bypass. Connection-nominated headers can cause bypass. Query, authority, effective route, protocol and selected request headers contribute to key; HTTP and HTTPS are separate. Cache is per process, 32 MiB / 1024 entries / 1 MiB body; not a shared durable storage. Age can confirm hits. Never cache personalized, authenticated or sensitive URLs. No automatic JWT-body detection.

Current PHP API:

```php
tensekai_cache_purge('/products/42'); // bool; exact normalized path, not a pattern
tensekai_cache_clear();              // bool; current process cache
```

Purge after data changes; authorize application-side callers. Both operations fence in-flight fills. A public CLI cache clear/purge command is planned, not currently routed by tensekai. Do not assume cache survives deployment.

## Reload and diagnostics

Atomic replacement recommended; native watcher checks changes and periodically reconciles. Valid updates replace the snapshot and invalidate cache. Invalid update retains last-good rules but disables cache; invalid/missing first file uses built-in routing, not blanket 500. Deleting a previously valid file does not intentionally reset it; use a valid empty file to reset. In managed isolated mode `persist_madosho_rules = true` enables protected last-good state across restarts; without it, in-memory state is not durable. Tenant rules that were never valid are not enforced, so do not put mandatory administrator security boundaries only in Madosho.rules.

Errors append to private `Madosho.rules.errors.log` (0600, bounded 1 MiB; rotate safely outside public root). Example format:

```text
ts_unix_ms=1780000000000 severity=ERROR file=Madosho.rules line=4 code=E_PATTERN action=last-good
```

Check permissions and service logs if diagnostics unavailable. Current limits: 16 KiB file, 64 routing rules, 32 blocks, depth 4, 8 condition atoms, 32 tokens/line, 1024-byte regex, 2048-byte target, 8192-byte output; cache route/header rules share a separate 64-rule limit, header name <=128 bytes. Unknown directives or malformed quoting/conditions fail validation. Not Apache .htaccess-compatible; no F/G, external redirect, arbitrary variables, proxy, custom error page, compression or Basic Auth directives yet. Those require future documented features.
