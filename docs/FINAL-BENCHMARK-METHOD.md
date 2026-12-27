# Public benchmark comparator preparation

The final comparison will use exact, qualified Tensekai artifacts after security and release gates, real current Nginx/PHP-FPM and Apache event MPM/PHP-FPM, and the independently maintained FrankenPHP version pinned for the run. Classic compares ordinary per-request framework handling; Isekai compares actual Laravel Octane and the standard Symfony Runtime worker. The comparator preparation checks the exact PHP patch and required extensions, records base image digests and actual software versions. NTS versus ZTS is an inherent implementation difference and will be reported, not hidden. Cairo is not part of the public comparison.

Every measured row must use equal CPU affinity, the same framework/SQL workload and PHP configuration, matched worker counts, dedicated load and database CPUs, full response validation including drained requests, p50/p95/p99, CPU/response and memory measurements. Real SQL latency comparisons use documented 0.5–5ms added delay, no 0ms SQL performance claim. No HTTP response cache substitution. Report failed or slower rows and limits.

The comparator preflight only builds disposable images and verifies version/extension parity; it does not execute a performance benchmark or publish a result. Final qualification must use the exact release manifest and the same comparator digests per matched run.
