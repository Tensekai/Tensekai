# Final README and website presentation

The top-level README follows this sequence, in English:

1. Tensekai overview and verified installation: package channels, APT install
   and upgrade commands, default PHP 8.5, native service setup, virtual hosts,
   no automatic service activation on installation, TLS configuration,
   explicit startup, reverse-proxy example. Only publish commands/URLs that
   are actually available and tested.
2. **Classic Mode:** explain conventional PHP requests, Rust ingress,
   optimized lifecycle and native database pooling; show the Classic
   benchmark table immediately afterward.
3. **Isekai Mode:** explain the persistent neutral bootstrap, each isolated
   world, request dispatch/reset, Kage and Kage+ sharing of immutable pages,
   native database scheduling and Observer/hot deploy. Explain boundaries,
   evidence, memory and performance tradeoffs, instead of absolute safety
   claims.
4. Glossary in the Isekai section: brand/name, Japanese spelling, English
   gloss, precise engineering meaning. Use approved brand spelling 転世界
   (Tensekai, creative name), 転生 (Tensei, reincarnation), 異世界 (Isekai,
   another world), 神 (Kami, deity), 魔導書 (Madosho, grimoire), 魔石
   (Maseki, magic stone), 影 (Kage, shadow) and Kage+ (enhanced shadow).
   Also document Observer and other confirmed public concepts. Glosses
   are conceptual labels, not invented Japanese dictionary definitions.
5. **Isekai benchmark table:** numeric RPS for every eligible comparator. Add
   RoadRunner and Cairo qualified results as appropriate, with isolation and
   runtime mode and database reset policy disclosed. The native Rust/Go
   database comparisons are private only; do not publish them. A separate
   NoSQL cross-language table within Isekai requires explicit owner approval. Distinguish workload equivalence from security/isolation
   equivalence. Preserve technical results for all valid measurements.
6. Detailed configuration/maintenance documentation, reproducible benchmark
   and safety evidence, license and contribution links.

## Benchmark table rules

Use separate Classic and Isekai tables; show every RPS value in each row,
not just Tensekai numbers and vague comparative adjectives. Include explicit
workload, framework and versions, database type/delay, concurrency/CPU and
same-run measurements. Use a portable green/red/neutral indicator beside
each comparison result in GitHub Markdown (e.g. 🟢/🔴/⚪) and use the same
semantic colors on the website. If Tensekai beats one comparator but loses
another, mark each individual comparison truthfully. No missing test is a
win. Show absolute RPS in every comparator column and directly link raw
results; put p95/p99, CPU and memory in adjacent detailed tables if the main
table would be too wide. Colors must be accompanied by a textual legend so
they are not the only signal. Document significant differences in behavior
and isolation. For Laravel Isekai, document the standard hot router and the
optional compiled route cache separately; do not silently compare mismatched
route-cache configurations between warm-worker competitors. Keep a separate
compiled-route performance result and the unchanged compatibility contract.

README and website must use the same verified dataset and source version
rather than manually maintaining different benchmark claims. Final numbers
and installation commands are populated only after the relevant empirical
and publication gates are satisfied.
