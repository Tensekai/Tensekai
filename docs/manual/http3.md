# HTTP/3 and QUIC

[Manual index](README.md)

**Automated macroarea verified; not yet a production release.** HTTP/3 is opt-in, uses TLS 1.3 over UDP, and shares the ordinary request pipeline (PHP, static files, access policies, reverse proxy and protected delivery). Existing HTTP/1.1 and HTTP/2 remain available on TCP. No application or PDO changes are needed.

## Standalone local HTTPS

Append to a working TLS site configuration with a nonzero loopback listen address, explicit DNS hosts and certificate/key:

```toml
[server.http3]
max_connections = 128
max_streams = 32
idle_seconds = 30
max_header_bytes = 32768
```

The worker binds UDP on the same IP and port as TCP HTTPS. An absent table disables native H3. Standalone remains loopback-only.

## Managed multi-site HTTPS

In the root-controlled master configuration, enable the shared UDP relay with the existing isolated public TLS mode, cgroup limits, catalog and site deployment configuration. Example fragment (retain all required existing site and runtime configuration):

```toml
listen = "192.0.2.10:443"
tls = true
public_tls = true
isolate_users = true
http3 = true
```

Use the host's actual concrete IP instead of this documentation address. Open the matching UDP port in the firewall in addition to TCP. A wildcard address is not supported by this H3 profile. Enable the worker table shown above separately for each desired TLS satellite; its listen address must agree with the master. The master owns the UDP listener, validates the peer using Retry, classifies the Initial ClientHello and routes by authenticated generation-scoped connection IDs. Private TLS keys remain in the satellites. A worker cannot register arbitrary outbound UDP destinations through the relay. Generation bootstrap travels over a private inherited descriptor, not environment values. Master-level enablement requires a restart; per-site changes can be deployed through the existing approved revision mechanism. Do not enable H3 on a pending initial-TLS site until TLS is activated.

## Limits and behavior

| Worker key | Default | Range |
|---|---:|---:|
| max_connections | 128 | 1–4096 |
| max_streams | 32 | 1–128 |
| idle_seconds | 30 | 5–120 |
| max_header_bytes | 32768 | 4096–65536 |

There are also 256 concurrent H3 request slots and eight streaming upload slots per satellite. Request body limit is 8 MiB; handshake/header resolution 5 seconds, upload deadline 15 seconds, individual response writes 30 seconds. The existing application may buffer input (PHP does); proxy uploads can stream using its configured streaming policy. Request trailers and CONNECT are unsupported. Existing connection admission policy applies when enabled. TLS SNI must agree with HTTP authority. PHP reports SERVER_PROTOCOL=HTTP/3.0 and the actual transport scheme/peer. Address validation and bounded egress are enforced in the managed relay.

Healthy configured HTTPS TCP responses advertise `Alt-Svc: h3=":443"; ma=60` (actual port substituted); no cleartext advertisement. Local drain/failure clears the hint on successful TLS responses. Removing H3 configuration leaves previously cached hints to expire within 60 seconds; TCP fallback remains available. Hot deploy publishes new routing after readiness, keeps old-generation routes while in-flight requests drain, and uses GOAWAY and bounded shutdown; do not promise that all arbitrarily long streams survive retirement.

## Compatibility and operational limits

QUIC v1, concrete single IP, no wildcard/multi-address pktinfo, connection migration/NAT rebinding, ECH routing, 0-RTT, HTTP/3 WebSocket extended CONNECT or WebTransport. Use TCP HTTP/1.1 or HTTP/2 for unsupported transport capabilities. The master relay has bounded classifier, Retry, peer and generation state; QUIC-specific capacity and public network behavior need separate operational testing. No independent security audit is claimed. Historical batch notes are preserved in STATUS and ROADMAP.

## Verification

## HTTP/3 / QUIC — automated macroarea CLOSED (2026-12-11)

Verified source [4eeb4ea](https://github.com/Tensekai/Tensekai/commit/4eeb4ea9e528df2018a469e89967619c4b880211), [full regression and benchmark, attempt 2](https://github.com/Tensekai/Tensekai/actions/runs/48778809644/attempts/2), [PHP CLI](https://github.com/Tensekai/Tensekai/actions/runs/48778809701), [paired artifact](https://github.com/Tensekai/Tensekai/actions/runs/48778809644/artifacts/16523465724). Both workflows passed. SERVER_HTTP3_INGRESS_OK and SERVER_HTTP3_MANAGED_OK; isolated same-port sites, TLS rotation and in-flight old generation, wrong authority, disabling H3 with unrelated site continuity, large PHP upload and private delivery verified. Fixed reference 4f446dc7006d7b8d6c10e1817e3bbeecc186c3db: ping C25 RPS -4.855%, p95 -2.168%, p99 -10.105%; ping C100 -1.807%, +3.022%, +3.596%; route C25 -3.329%, +2.662%, +3.008%; all within original gate. Attempt 1 passed all functionality but failed ping C25 tail latency (RPS -5.054%, p95 +10.738%, p99 +15.498%); same revision and thresholds passed on attempt 2. Retain both results; variability is plausible, not proven. Benchmark screens ordinary uncached direct PHP, not enabled H3 throughput. Consolidated manual and configuration reference completed. Concrete single-IP QUIC v1 profile; no wildcard/multi-address, NAT migration, ECH, 0-RTT, WebTransport or H3 extended CONNECT. Public operational soak, enabled-H3 performance, browser coverage and independent security/dependency review remain release gates. Next: Native Database Multi-Pool, then process/cron, installer/migration/update, production acceptance, final security hardening and stable release.

