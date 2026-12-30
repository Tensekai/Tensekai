# Tensekai runtime glossary

See [How Tensekai works](runtime-architecture.md) for a visual walkthrough. Use this vocabulary consistently in product documentation and on the website. Implementation claims below distinguish the currently qualified unified runtime from experimental or future features.

| Name | Japanese | Meaning in Tensekai |
|---|---|---|
| Tensekai | 転世界 | The complete server and runtime product. One production PHP runtime executable supports both Classic and Isekai, plus a separate management supervisor where needed. |
| Isekai | 異世界 | An isolated PHP execution context: a private PHP/Zend context and its Fiber. Each Isekai is preinitialized. An ordinary synchronous request can use the direct path without creating a new Fiber; I/O waits use cooperative suspension when supported. |
| Tensei | 転生 | Reincarnation/renewal of execution state: admit a request into an Isekai, execute it, restore the verified neutral baseline before admitting the next. This does not replay a request or repeat its external effects. Mandatory restore always runs. |
| Kami | 神 | Management supervisor: Sekai lifecycle, isolated application supervision, runtime catalog, worker generation and controlled restart. |
| Sekai | 世界 | World: an isolated managed hosting space (site/satellite), configured through `[[sites]]` with exact hostnames, its own worker identity and resource limits in the managed isolation profile. One Sekai may contain multiple domains and applications; it is distinct from an Isekai execution context. |
| Kamisho | 神書 | Kami’s protected server-wide TOML configuration: Sekai, runtime catalog and deployment policy. The published v0.3.0 packages name it `/etc/tensekai/master.toml`; use the matching release’s filename. |
| Madosho | 魔導書 | Case-sensitive application configuration file, no extension, in the appropriate private root. Declares Isekai, optional observer files, Kage and explicitly declared stream routes. |
| Madosho.rules | — | Optional separate HTTP rewrite and cache rules file; not a Madosho runtime declaration. |
| Kage | 影 | Shadow restoration source: safely share proven identical read-only baseline pages while writable Zend heaps and request state remain private. This is not a shared mutable bootstrap. The full Blueprint experiment is not production-qualified. |
| Maseki | 魔石 | The official Composer adapters, supplying the neutral application bootstrap and per-request dispatch contract for a framework. Each package lives in its own repository. Laravel, Symfony and framework-free PHP Maseki are published at v0.3.0; consult the tested version and admission matrix. |

## Technical mechanisms that need their own documentation

Use descriptive technical names until additional themed names are chosen. These are not five runtime versions.

| Mechanism | Role / documentation |
|---|---|
| Classic | Ordinary PHP request lifecycle, no persistent Isekai application context; static files bypass PHP. |
| Kage+ (影+) | Startup-only memory optimization: share sealed, verified-zero restoration pages and reclaim neutral zero live pages before write tracking. All writable Isekai state and per-request restoration remain private. Set `kage_plus=false` to retain the older Kage profile. |
| Snapshot / K128 | Mandatory per-request restoration plus bounded tracked-write epochs, supplementary byte-level verification on configured samples. K128 means the epoch coverage mechanism, not request concurrency. See configuration and isolation contracts. |
| Admission | Inspect approved entrypoint and Composer installed package ABI, respect Madosho and ownership boundaries. A client header cannot admit a snapshot. Failed admission before execution uses Classic; never replay an already dispatched request. |
| Observer / hot deploy | Detect approved source changes, retire or refresh the affected app generation, avoid cross-application disruption. See Madosho and deployment manual. |
| Reactor + FIFO | Owner-local readiness scheduling and fair native connection acquisition. A suspended SQL Fiber resumes on validated readiness, not a new Isekai. |
| Native database pools | MySQL/PostgreSQL connections with per-lease cleanup/reset, bounded acquisition, cancellation and drain. See PHP/database manual. |
| Native input / session / shutdown | Read request bodies and multipart uploads, native file sessions, invoke shutdown callbacks and clean resources before restoration. |
| Declared streaming | Explicit Isekai route opt-in for dynamic downloads, SSE and backpressure. Classic streams need no declaration; static downloads remain Rust. |
| Private delivery / Ghost URLs | Confined private file delivery with protected authorization and lifecycle. See private-delivery manual. |
| Static HTTP / access / proxy / load balancing | Independent Rust HTTP mechanisms, caching/static validators, resource limits, routing, reverse proxies and upstream balancing. See corresponding manual chapters. |
| TLS / ACME / HTTP/3 | Transport and certificate management. HTTP/3 needs compatible managed or standalone configuration; do not imply all adapters qualify all combinations yet. |
| Process Manager | Managed foreground services; distinct from PHP Isekai scheduling and Kami supervision. |
| Blueprints | Experimental structured bootstrap-sharing research. Promising controlled proof, not full framework bootstrap qualification. |
| Tensekai Native | Approved separate future macroarea: Rust modules explicitly compiled from the private site folder and callable from PHP. See Native roadmap. |
| Kantei | Separate graphical hosting control panel project; not part of the current server checkpoint. |

New branded names can be approved separately, without changing standard technical names such as TLS, FIFO, PHP or Composer. 
