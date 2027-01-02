# Results and Verification Log

## Initial implementation — 2027-01-01

Environment: local Linux host, Python 3.14 environment managed by uv
(`pyproject.toml` + `uv.lock`; service image `python:3.12-slim` with uv),
Docker Compose stacks with `redis:7-alpine`, `postgres:16-alpine`,
`envoyproxy/envoy:v1.39-latest` (Envoy edge load balancer + two sidecars) and
two API instances (`api1`, `api2`). Single machine; numbers are indicative
only, not capacity guarantees.

### `scripts/verify.sh all`

| Suite | Command | Result |
|---|---|---|
| Static | `compileall` + pytest collection | pass |
| Unit/property | `pytest -m unit` | 63 passed |
| Lua mock harness | `lua5.1 tests/lua/run.lua app/core/store/scripts/check_batch.lua` | 27 checks passed |
| Integration (Redis + Postgres) | `pytest -m integration` | 23 passed |
| Envoy end-to-end | `pytest -m envoy` vs real Envoy v1.39 | 6 passed |
| Load | `evaluation/load/loadgen.py`, 2000 checks, concurrency 50, unique keys, `apikey.requests` policy | see below |

`scripts/verify.sh all` exits 0.

What the suites cover:

- **Unit**: sliding-window reference (boundaries, rollover, multi-window gap,
  retry-after across boundary, cost, `count_denied`), Hypothesis properties
  (estimate bounds, `≤ 2×limit` trailing-window bound vs sliding-log oracle,
  smooth traffic stays within limit), identities (hashing, IPv4/IPv6
  normalization, masking, rejection), policy validation/matching (HTTP and
  Envoy selectors are adapter-specific), limiter (fail modes, unknown policy,
  disabled policy, batch AND, duplicate/validation errors), Envoy RLS proto
  mapping (descriptors, missing entries, hits_addend, quota_mode echo/reject,
  Retry-After header, unknown domain), Lua harness runner.
- **Lua harness**: deterministic mocked `TIME` cases A–J — first request, weighted
  previous, deny without write, batch all-or-nothing, `record_denied`,
  rollover, batch allow, multi-window reset, error replies with no writes,
  cost > 1 and cost > limit.
- **Integration (Redis)**: atomic concurrency (200 concurrent checks, limit 50
  → exactly 50 allowed), batch all-or-nothing checked via hash state, TTL
  expiry, rollover shift, `NOSCRIPT` fallback, wrong-type key error,
  unreachable Redis → typed store error.
- **Integration (HTTP/SDK)**: allow/deny contract and headers, no raw key echo
  or Redis storage, counter inspection after batch denial, validation/error
  codes (400/404), disabled policy, fail-mode open/closed with Redis down,
  `/healthz` + `/readyz`, in-process gRPC server over a real channel (RLS +
  health), SDK middleware for API-key and IP limits, keyless request still
  IP-limited, client fail modes.
- **Integration (Postgres)**: NOTIFY hot reload, poll fallback, invalid update
  rejected keeping last-known-good snapshot, audit rows, renamed/broken table
  keeps serving, cold start with unavailable DB uses default snapshot,
  HTTP + Postgres hot reload keeps counters when only the limit changes.
- **Envoy e2e (Envoy edge LB :10000 → 2 Envoy sidecars → api1/api2)**: API-key
  descriptor limit + `x-ratelimit-*` headers + `Retry-After` on 429; keyless
  requests IP-limited with masked `/24` key; the edge round-robins across both
  `api1` and `api2` while both sidecars share counters (same Redis key);
  counters shared between `/v1/check` and Envoy; `/v1/payments` uses its own
  `apikey.write`/`ip.write` policies; per-endpoint fail open/closed through
  the single edge port: with the limiter service stopped, `/hello` returns 200
  and `/v1/payments` returns 500; with Redis stopped, `/hello` (open policy)
  returns 200 and `/v1/payments` (closed policy) returns 429, then recovers
  after Redis restarts.

### Load measurement (2000 checks, concurrency 50, unique keys)

From `/tmp/opencode/verify/rate-limiter/load.json` (service container over
loopback, load generator on host):

```json
{
  "requests": 2000,
  "concurrency": 50,
  "wall_seconds": 5.2644,
  "throughput_rps": 379.9,
  "allowed": 2000,
  "denied": 0,
  "errors": 0,
  "latency_ms": {"p50": 83.97, "p95": 396.46, "p99": 636.38},
  "unique_keys": true
}
```

Notes/limitations: the load generator adds a fresh Redis key per request and
was run in a shared local Docker environment; the p50/p99 figures reflect the
whole stack (host → container uvicorn → Redis Lua) and have not been tuned.
Use this as a smoke measurement, not an SLO.
