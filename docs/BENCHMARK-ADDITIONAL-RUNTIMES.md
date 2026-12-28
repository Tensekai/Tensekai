# Additional final runtime comparisons

Requested 28 December 2026. Compare Cairo and RoadRunner on the same actual framework workload, not historic measurements from different hardware. The primary PHP release tables should clearly distinguish Classic from Isekai; optional broader comparisons have their own scope, complete recorded numbers and limitations.

- Laravel: genuine Octane FrankenPHP worker and Octane RoadRunner worker; Cairo official Laravel integration / Cairo Octane driver as supported by the pinned version. Record precisely which execution mode is used. Test Cairo's request-isolated mode if available, and distinguish it from a normal warm worker.
- Symfony: supported official Cairo Symfony runtime and RoadRunner Symfony integration where compatible. Do not replace the framework with a hand-coded raw HTTP handler.
- Cairo Classic: compare only a documented true Classic execution mode with the Classic workload, if the pinned release supports it. RoadRunner's persistent worker is not a Classic comparator.
- Same framework and PHP version when supported, document version differences if not, identical route/query/payload semantics, JIT settings, real DB durability and latency, CPU and connection/worker budgets, C64, counterbalanced repetitions, request validation and unmodified safety gates. Preserve raw measurements and any failed configurations.
- Use exact released versions and official sources, record hashes and settings, never compare stale RPS against new runs. No fabricated wins, no blanket claims about competing isolation.
- Laravel Rust/Go: optional cross-language comparison only in Isekai section, separate workload-labelled table. Present numeric results privately to the owner first. The owner explicitly excludes native Rust/Go database results from the public tables; NoSQL remains optional pending approval. Technical records remain reproducible. If a comparison is omitted from a short marketing table, avoid an implication of having beaten every tested competitor.

References: [Laravel Octane](https://laravel.com/php/docs/master/octane), [Cairo modes](https://github.com/cairophp/docs/blob/main/guides/choose-a-mode.md), [Cairo official docs](https://github.com/cairophp/docs).

### Database fairness

The pinned Cairo Laravel integration 0.5.1 documents that its pool's full session reset defaults to false. PostgreSQL `reset=true` uses `DISCARD ALL` and restores configured settings; for MySQL it does not pool native PDO connections under that full-reset policy. Tensekai has mandatory native session restoration. Preserve the default Cairo measurements, also measure its documented full-reset configuration and database statement counters, and distinguish session reset parity from broader memory isolation parity. [Exact Cairo source](https://github.com/cairophp/laravel/blob/v0.5.1/src/Database/DatabasePools.php), [PostgreSQL reset](https://github.com/cairophp/laravel/blob/v0.5.1/src/Database/PostgresSettings.php).
