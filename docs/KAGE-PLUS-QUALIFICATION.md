# Kage+ candidate qualification

Kage+ is a startup-only optimization of the existing Kage immutable restoration source. Live worlds are still writable, anonymous, private and independently tracked. No per-request reclamation, no COW live-state sharing, no reduction in the restore or verification contract. A sealed process-local zero object backs fully verified zero runs in the read-only restoration image; independently checked zero live pages may be reclaimed before write tracking is armed. The startup kernel self-test checks sparse-page write accounting. Kage+ uses the existing Madosho admission and can be disabled with `kage_plus=false` while retaining legacy Kage.

## Evidence before integration
[Extended same-runner qualification](https://github.com/Tensekai/Tensekai/actions/runs/52151690987), exact PGO source 7f3f469a799092497e6db1dca57497aab3d36c16, compared against e1310221cb9bfd84c724231c9086a1419feb43e8. Five 12-second windows each arm with 128 worlds, four owners, C128, identical fixture per framework. Medians:
- Laravel NoSQL PSS 830073 → 486611 KiB, RPS 12165.05 → 12168.49; SQL RPS +0.47%.
- Symfony NoSQL PSS 845185 → 390910 KiB, RPS 11682.87 → 11754.72; SQL RPS −0.07%.
- Median paired ratios and ratios of medians satisfy 0.99 throughput and 1.10 p99 limits. All requests checked.
- Actual wide Laravel cooperative workload: all 128 worlds each served at least 129 requests, PSS 812974 → 499484 KiB. Observer generation replacement observed, but both frozen and trial exhibited brief transition interruptions; not a seamless hot deploy claim.
- Earlier COW live mapping rejected due to throughput losses; older zero-reclaim-only configuration did not consistently satisfy the budget. No names or environment trial controls in production candidate.

The integrated dependency and ingress candidate must pass canonical lifecycle, streaming, native DB, the matched checkpoint comparison and full-world coverage before release. These measurements are engineering evidence, not public benchmark claims or a global security guarantee.

## Integrated candidate evidence

Exact integrated PGO source 89f6988754ad273137ee61858a6add7c89714648, [CI 52153632632](https://github.com/Tensekai/Tensekai/actions/runs/52153632632): all canonical functional and wide-world gates passed; paired five-window comparison against the frozen reference satisfies the 1% throughput budget. Laravel NoSQL PSS 830272 → 486072 KiB and RPS −0.28%; Symfony 844734 → 389766 KiB and RPS +1.74%; SQL approximately +0.05% for both. Wide Laravel workload visited all 128 worlds (at least 129 requests each), PSS 813241 → 498048 KiB. The old standalone in-place observer still has a reload gap.

Protected primary native HTTP/TLS immutable staging is separately exercised with the stock PHP Maseki. Engineering source f8c570497a0e6d754dc62462b70af8e644c8ebbe, [CI 52157786429](https://github.com/Tensekai/Tensekai/actions/runs/52157786429): 128 prewarmed contexts per generation, 28 successful cutover probes, active old-generation request completed, adjacent Classic site unchanged, site cgroup peak 562790400 bytes (approximately 537 MiB). This is for the PHP-pure fixture under the protected two-generation reserve, not a universal one-gigabyte site claim. Final exact PGO qualification follows.
