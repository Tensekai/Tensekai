# Isekai cross-language benchmark: Laravel PHP / Rust / Go

Scope: the product owner requested Laravel Rust and Laravel Go in the final
general benchmark, only alongside Isekai. They are independently compiled
native applications, not PHP SAPIs or equivalent isolation implementations.
Do not include them in the Classic table or claim equivalent security.

- Use official Laravel Rust and Go application templates/framework versions
  (current official release series, pin exact source commits and resolved
  dependency locks, record both framework and toolchain version).
- Build release binaries on GitHub Actions. Record binary and deployable
  payload size separately from compiler target/cache/build disk; no target
  directory deployed. Use stock framework HTTP routing and its ordinary
  database APIs, not bare Axum/net/http handlers bypassing Laravel.
- Matched Isekai workload: validated JSON NoSQL route, indexed user lookup,
  paginated search with the same rows/order, transactional CRUD with same
  writes/deletes and durability. Use PostgreSQL and MySQL if the same supported
  driver/data semantics can be demonstrated. No DB 0ms in public table.
- Same disposable database image/version, initial schema and 100 authors /
  10,000 posts, indexed columns, connection budget, loopback latency
  0.5/1/2/5 ms, CPU pinning and C64. Limit Rust/Tokio and Go scheduler to
  assigned CPU budget. Verify exact responses, alternating request identity
  and no residual writes. Match middleware and configuration where possible;
  explicitly disclose differing features and isolation contracts.
- Counterbalance four repetitions within the same runner; report RPS,
  p50/p95/p99, errors, CPU per response, PSS and peak memory. Do not compare
  cross-runner absolute RPS. Report compiler disk only as development cost.
- Test build/start and route semantics before running timed matrix. The
  PHP candidate remains the exact qualified release package. No core changes
  to achieve the comparative target; report actual results even if slower.

Official references: [Laravel Rust](https://laravel.com/rust/docs),
[Laravel Go](https://laravel.com/go/docs), [Rust framework](https://github.com/laravel/rust-framework),
[Go framework](https://github.com/laravel/go-framework).


## Publication scope

The owner has explicitly excluded the Rust/Go database comparison from public README and website tables. Keep the measurements as internal comparative evidence only. NoSQL cross-language results remain optional and require separate owner approval; PHP server comparisons do not claim equivalence to native framework isolation.
