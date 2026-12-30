# How Tensekai works

[Manual index](README.md) · [Glossary](runtime-glossary.md) · [Madosho](madosho.md) · [Performance tuning](tuning.md)

Tensekai (転世界) takes inspiration from the worlds and reincarnation of Japanese isekai stories. The fictional idea is the naming metaphor, not a security model: the actual isolation is implemented by explicit Zend state ownership, restoration, bounded resources and supervised lifecycle checks.

## 1. One runtime, two ways to execute PHP

```mermaid
flowchart TD
    A[HTTP request] --> B[Rust listener and route policy]
    B --> C{Public static asset?}
    C -->|Yes| D[Rust static delivery]
    C -->|No| E[Resolve approved PHP entrypoint]
    E --> F{Qualified Isekai application?}
    F -->|No| G[Classic PHP execution owner]
    F -->|Yes| H[Isekai application owner]
    G --> I[Fresh PHP request lifecycle]
    H --> J[Tensei: select and execute Isekai]
    I --> K[HTTP response]
    J --> K
```

Static assets do not invoke Zend. PHP is executed natively, not translated into Rust. Classic runs the ordinary PHP startup/request/shutdown lifecycle and can use native DB pools. Isekai requires the official supported Maseki and an eligible guarded entrypoint in a private application with Madosho. The server resolves admission before doing application work. **A request that already executed is never replayed in Classic.**

A mixed Sekai (managed site) can contain a Classic endpoint and multiple admitted Isekai applications. This is a routing/application boundary within the Sekai's trust boundary, not a replacement for independent OS users and resource groups for distinct tenants. Use a separate Sekai isolation boundary for unrelated tenants.

## 2. Kami supervises Sekai (世界)

A Sekai means a world or managed hosting space. It is the tenant-level boundary, not a request context: one Sekai may have multiple associated domains and applications. In the isolated managed profile, each has its own Unix UID/GID, worker configuration and resource limits. The `[[sites]]` configuration syntax is unchanged. Inside a Sekai, Classic and qualified Isekai applications may coexist.

```mermaid
flowchart TD
    K[Kami: trusted supervisor] --> S1[Sekai A]
    K --> S2[Sekai B]
    S1 --> C[Classic owner threads]
    S1 --> A[Isekai application A]
    S1 --> B[Isekai application B]
    A --> W1[Private app Isekai]
    B --> W2[Private app worlds]
    S2 --> O[Separate Sekai identity and resources]
```

In the qualified mixed-app profile, admitted Isekai applications run in distinct child ownership boundaries; the Sekai routes requests to them through private IPC and ordinary Classic work remains separate. If an admitted child fails isolation or retires, the affected application can be restarted without repeating the failed request or taking down unrelated sites. The exact behavior depends on supervised configuration; a standalone single-app process has no unrelated applications to preserve. Do not describe the experimental multiprocess scaling pool as a current default.

Kami controls Sekai runtime selection, instance lifecycle, approved generations, resource limits and readiness. Real public multi-tenant operation needs deliberately configured system users, cgroups, TLS, protected config and independent deployment qualification. See [configuration](configuration.md).

## 3. Maseki prepares an Isekai

```mermaid
flowchart TD
    A[Madosho requests Isekai] --> B[Validate the actual front controller]
    B --> C[Verify official Composer package and ABI]
    C --> D[Execute neutral app bootstrap]
    D --> E[Prepare all Isekai before accepting work]
    E --> F[Retain private context and read-only baseline]
    F --> G[Ready for real requests]
```

A Maseki is not an alternative HTTP server. It separates a framework's neutral bootstrap and per-request handler while allowing the normal front controller to run in Classic. The optional neutral initialization callback may prepare immutable/read-only services. It must not use actual user credentials, external writes or arbitrary real routes. Tensekai does not create fake customer requests to train production bootstrap. Application warmup is distinct from benchmark warmup.

## 4. Tensei executes and renews an Isekai

```mermaid
flowchart TD
    A[Admit actual request] --> B[Select available Isekai]
    B --> C[Install request-specific metadata]
    C --> D[Run request handler]
    D --> E{Eligible I/O wait?}
    E -->|Yes| F[Suspend Fiber: Reactor and FIFO]
    F --> G[Run other eligible Isekai work]
    G --> H[Resume original Fiber when ready]
    H --> D
    E -->|Complete| I[Finalize response and resources]
    I --> J[Mandatory private-state restore]
    J --> L{Supplementary check due?}
    L -->|Yes| M[Verify sampled baseline bytes]
    L -->|No| N[Eligible for reuse]
    M -->|Pass| N
    M -->|Fail| O[Retire failing execution boundary]
    N --> B
```

The diagram is conceptual: direct synchronous requests avoid unnecessary Fiber allocation, and eligible database operations can use the preallocated Fiber. The scheduler (Reactor and FIFO) coordinates appropriate waits; a Fiber is cooperative and does not itself add a CPU core. Native DB pools own physical connections and reset/discard leases independently of restoring PHP memory.

The mandatory restoration happens on every admitted request before reuse. The default supplementary verification is one check per 1024, configurable within the supported profile. It is additional detection, not the only isolation mechanism. Do not label it as proof of no possible leak, or turn off mandatory state reset.

Streaming routes are explicitly declared in Madosho for Isekai. Ordinary buffered requests do not pay the full streaming-specific path. A stream may retain its Isekai/Fiber until completion or disconnect; no request-header override can authorize it. Static ranges bypass PHP. Classic supports ordinary dynamic streaming without the Isekai declaration.

## 5. Kage shares only proven read-only state

```mermaid
flowchart TD
    R[Read-only identical snapshot pages] --> A[Isekai A restoration source]
    R --> B[Isekai B restoration source]
    R --> C[Isekai C restoration source]
    A --> X[Private writable request context A]
    B --> Y[Private writable request context B]
    C --> Z[Private writable request context C]
```

Kage means shadow. The same proven identical immutable baseline pages may be shared, but the runtime does not expose writable PHP objects or credentials across Isekai. The shadow restoration source is not a universal shared mutable Zend heap. A complete one-bootstrap model (Blueprint) is an experimental direction; it must demonstrate correctness, RAM improvement and unchanged throughput before it can replace the checkpoint.

## 6. Observer refreshes application generations

When the watched source or approved extra files change, the Observer initiates generation replacement at the supported application boundary. New work is admitted only into a ready generation, old work drains subject to a bounded deadline. Managed immutable deployment and rollback require protected admin configuration. Merely changing a PHP class in an already initialized Zend heap cannot be treated as a safe hot swap.

Use [Madosho](madosho.md) for the source scope, [TOML configuration](configuration.md) for worker/Kami settings, and [tuning](tuning.md) for why each resource setting matters.
