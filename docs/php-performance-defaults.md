# PHP performance defaults and freshness

The shipped PHP policy explicitly enables PHP's default 4 MiB realpath cache
with a 120-second TTL. This holds path metadata, not application data or HTTP
responses. Never remove an administrator's open_basedir to gain speed: PHP
disables the realpath cache when that policy is active.

OPcache stays enabled (128 MiB initial capacity); standalone deployments keep
timestamp validation and revalidate on every request. The realpath TTL is not
a promise of immediate symlink freshness: use authenticated deploy refresh
for a symlink swap or unchanged-mtime replacement; managed immutable revisions
use the Observer's publication and drain protocol.

JIT, larger OPcache tables, preload and longer realpath TTL are not universal
wins. Measure with matched settings and realistic memory constraints before
adopting additional defaults. Preloading requires generation replacement.
Never enable an HTTP response cache as a benchmark optimization.

ISEKAI K128 clears realpath cache allocations before sealing/restoring TSRM.
Do not retain malloc-backed cache heads across worlds or omit this cleanup.
An enabled cache can serve repeated lookups within one logical request, but
cross-request persistence would require independent generation-owned storage
and explicit ownership, path isolation, invalidation and cancellation tests.

References: https://www.php.net/manual/en/ini.core.php#ini.realpath-cache-size
and https://www.php.net/manual/en/opcache.configuration.php
