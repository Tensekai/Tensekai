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
