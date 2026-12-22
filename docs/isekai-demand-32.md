# Isekai SQL hot-path qualification

The runtime scheduler candidate uses the existing TOML schema, not a second
configuration type:

```toml
[server]
php_threads = 4
max_inflight = 128

[php]
persistent = true

[php.isekai]
count = 32
prewarm = 32
adaptive = true
```

The existing defaults of the `[php.isekai]` table are 32 worlds, prewarm
equal to count, adaptive enabled. In the original owner qualification all
configured worlds must be initialized before ingress. The accepted range
is 1–32; one world is the serial control. The protected buffered managed
admission is still separate until its scheduler ABI and gates qualify;
these settings are not a license to bypass that boundary.

The 50933979424 matrix confirmed the 32-slot owner and K128 saturation, but
framework comparisons used four slots per owner. The next comparison runs
the 32-slot owner with the same real framework, PHP SDK, database fixture,
CPU allocation, admission and load as the serial and four-slot controls.
The no-SQL route is named by workload, not database fixture; connection
acquisition and SQL are separate cases. All comparisons are within a job.

Runtime invariants:
- Native wait registration occurs only when driver I/O is not ready.
- The original direct owner still has complete Zend restoration and
  cancellation-aware native waits. Its optional adaptive hint affects
  scheduling only, never application output, replay or isolation.
- Owner-local readiness tickets retain a duplicate FD, absolute deadline,
  generation and cancellation checks. Observations from one poll are
  delivered once; local ready age measures observation-to-resume, not the
  unobservable kernel transition while PHP is running.
- A DB lease is never published before verified reset or a proved untouched
  authenticated baseline. Do not infer session cleanliness from SQL prefixes.
- The parked live Zend continuation is not yet a qualified snapshot.
  Boot-time preborn objects and guarded native stack mappings can remove
  allocations while retaining ordinary Zend destruction/full stack erasure.

No route scanner is enabled by this work.
