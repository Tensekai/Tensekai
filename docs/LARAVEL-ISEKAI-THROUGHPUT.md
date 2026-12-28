# Laravel Isekai throughput: regression diagnosis and recovery

**Release gate remains open pending same-run original probe reproduction and all relevant qualification.**
Do not publish a lower-performing package, relax mandatory restoration, or
describe a restricted CI callback as the ordinary installed product.

| Exact artifact or deployment condition | RPS | Evidence |
| --- | ---: | --- |
| Historic probe, PHP 8.5.13, four shared cores | 22,525 | [Original CI](https://github.com/Tensekai/Tensekai/actions/runs/50703564905) |
| Final PGO, restricted probe method | 23,003 | [Probe repeat](https://github.com/Tensekai/Tensekai/actions/runs/52205344486) |
| Dec 26 real package, compiled routes, shared four cores | 9,214 | [Matched bisection](https://github.com/Tensekai/Tensekai/actions/runs/52207740518) |
| Dec 27 real package, compiled routes, same runner | 9,225 | Same matched bisection |
| Final real package, compiled routes, same runner | 9,156 | Same matched bisection |
| Final real package, compiled routes, shared four cores | 17,450 | [Matched route configuration](https://github.com/Tensekai/Tensekai/actions/runs/52208609841) |
| Final real package, hot in-memory router, same runner | **28,663** | Same matched route configuration |

The last two rows were four repetitions, C64, shared four CPU cores, same
qualified runtime 2fcd05b1de87e299173bec9b34ba3757cde6d05a, official adapter
81b70ebcfbaf1384ad6fc2be3f71a53091a64d59, identical validated request/response,
real 128-world Isekai and Kage+, zero errors across 1,852,527 timed requests.
CPU per response fell from 203.77 to 117.15 us and PSS from 506,568 to
481,125 KiB. Different allocated runners can differ substantially; compare
within a matched run.

## Diagnosis

The early restricted probe dispatches on four owner stacks, whereas normal
production registers in the qualified scheduler (4 x 32 worlds). The
[native phase report](https://github.com/Tensekai/Tensekai/actions/runs/52208235406)
confirmed all measured NoSQL production requests used the direct path with
zero Fiber jobs or waits. The Dec 26 actual production CI pre-generated
Laravel package/service manifests with neutral kernel bootstrap, no route
cache. Final comparison introduced route:cache. Laravel's compiled route
collection supports serialized closures;
[Route::runCallable](https://github.com/laravel/framework/blob/v13.46.0/src/Illuminate/Routing/Route.php)
deserializes them during dispatch. Normal in-memory routes remain hot in
Isekai. The measured effect is the complete route configuration, not an
isolated deserialization timing.

## Recovery and qualification

* Keep the stock warm Laravel router as a representative Isekai benchmark
  profile; generate neutral package/service manifests before the Observer
  captures deployment. Normal official Maseki entrypoint, no special probe.
* Keep compiled route cache supported, independently measured. Match route
  policy across worker comparators. Disclose Classic's conventional config.
* Preserve restoration, isolation, DB cleanup, session, metadata, streaming
  and hot deploy. Repeat actual comparison on original methodology and
  qualify before final claims. Retain raw RPS, errors, CPU/PSS, topology and
  both route configurations.
