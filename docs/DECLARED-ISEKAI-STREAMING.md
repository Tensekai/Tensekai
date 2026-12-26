# Declared Isekai streaming qualification candidate

Streaming is off by default. In an admitted application's own Madosho, declare exact paths (not prefixes or wildcards):

```toml
isekai=true
streaming_routes=["/api/events", "/exports/report"]
```

The original request path is matched before PHP dispatch. No client header can enable streaming; static files remain on the Rust path. A normal buffered API uses the original learned direct/Fiber scheduler. A declared stream uses the same prewarmed worlds, bounded native cooperative writes, a queue of 8 chunks of at most 64 KiB, application-private IPC framing, and completion only after mandatory world restoration. Actual streams force supplementary verification for that world only. On client disconnect, errors, idle timeout or backpressure timeout, the response is interrupted rather than replayed; other worlds can continue. Dynamic session mutation once stream headers commit is not allowed. A native file session already opened in the same request is deliberately refused before stream commitment; use a separate authenticated request or framework session facilities with a verified lifecycle. HTTP headers cannot authorize internal delivery after commitment. Stream size is bounded to 256 MiB and duration to 120 seconds; subsequent release may add administrator-controlled limits.

This candidate is not a release: actual Laravel/Symfony qualification, mixed topology, backpressure/cancellation, and matched NoSQL gates must pass. Never claim this route API is production ready while any required gate is red. 
