# Kage Blueprint — future isolated experiment

## Objective

Generate the application bootstrap once per application generation instead of
executing the application factory independently inside every Isekai world.
This is an evolution of Kage, not a replacement for the qualified request
rollback contract.

The first qualified Kage implementation deduplicates **sealed restoration
source pages only**. Each live Zend arena remains private and resident; byte
equality is checked when sharing a source page. This avoids copy-on-write on
the hot request path but still requires each world to initialize.

## Proposed design

1. Create a dedicated neutral bootstrap-builder world before admitting HTTP
   requests. The app owns its explicit side-effect-free warmup hook. Never
   replay a real request to create a blueprint.
2. Freeze a versioned blueprint for that exact app, PHP ABI, dependencies,
   Madosho and deployment generation. Publish only after complete validation.
3. Split the captured graph by **typed ownership**:
   - truly immutable code/metadata/interned data that Zend explicitly permits
     to be shared, backed by read-only sealed mappings;
   - mutable objects, zvals, refcounts, allocators, runtime cache slots,
     superglobals, TSRM state, native resources and Fiber metadata private to
     each world. Reconstruct from a typed representation and validated
     relocation/reference records, using the receiving world's addresses.
4. Do not copy a raw Zend heap to a different virtual address and guess
   pointers by scanning for matching integers. Do not let a world access
   another world's mutable memory. Do not share credentials, request data,
   session state, native connections or user-defined mutable objects.
5. The builder accepts no HTTP requests. A failed or unsupported blueprint
   falls back to the existing qualified per-world initialization **before**
   the app accepts traffic. Never replay an executed request.

## Hot deploy

Observer retires the blueprint with its app generation. Build and validate the
next blueprint independently; new worlds must bind only to that generation.
In-flight work keeps its original generation until a clean drain. No cross-app
or cross-generation reuse, even if files appear identical.

## Qualification

Keep this experiment independent of process pools and the production Kage
setting. Compare the same runtime, real application, PHP build and runner:
existing Kage versus blueprint. Measure actual bootstrap execution count,
read-only/shared versus private PSS, startup and reload time, RPS, p95/p99,
CPU, native resource/DB ownership, fatal recovery, cancellation, security
canaries and K128 across Laravel, Symfony and PHP-native. Prove independent
worlds and no persistent references to the builder before enabling by default.
The per-request rollback and configured supplementary restore verification
remain mandatory.

No claim of production support until those properties are proven.
