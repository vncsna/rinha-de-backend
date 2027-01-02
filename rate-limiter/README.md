# Rate Limiter Service

Shared rate limiter for HTTP APIs: a small FastAPI decision service backed by
single-node Redis (atomic sliding-window counter via Lua), with two front doors:

- **HTTP JSON** (`POST /v1/check`) for in-app SDK/middleware enforcement.
- **Envoy external rate limit service** (gRPC `ShouldRateLimit`) so Envoy
  sidecars/gateways can enforce limits with no application changes.

Limits can be keyed by **API key** and/or **IP** (independently or together).
The system design lives in [DESIGN.md](DESIGN.md).

## Layout

```
pyproject.toml          # dependencies + dev group + pytest config (uv-managed)
uv.lock                 # locked dependency resolution
app/
  core/                 # models, identity normalization, policy matching, reference algorithm
  core/store/           # Redis store + scripts/check_batch.lua
  adapters/http.py      # FastAPI: POST /v1/check, /healthz, /readyz
  adapters/envoy_rls.py # gRPC RateLimitService adapter
  adapters/proto/       # wire-compatible Envoy RLS proto + generated stubs
  policy_source/        # JSON file or PostgreSQL (NOTIFY + poll, last-known-good)
  main.py               # uvicorn app entry
  echo.py               # tiny upstream API (api1/api2 instances)
sdk/                    # async client + FastAPI middleware helper
policies/dev.json       # sample policies
migrations/             # PostgreSQL policy tables + triggers/audit
envoy/edge.yaml         # Envoy edge LB: single :10000, per-endpoint fail-open/closed routing
envoy/sidecar-api1.yaml # Envoy sidecar for api1 (internal :10000 open, :10001 closed)
envoy/sidecar-api2.yaml # Envoy sidecar for api2 (internal :10000 open, :10001 closed)
scripts/                # verify.sh, seed_policies.py, gen_protos.sh
tests/                  # unit, lua (mock Redis), integration, envoy e2e
evaluation/load/        # load generator (measurement only)
```

## Topology (docker compose)

```
client ──▶ edge (Envoy :10000; per-endpoint fail-open/closed)
             ├──▶ sidecar1 (Envoy) ──▶ api1   ─┐
             └──▶ sidecar2 (Envoy) ──▶ api2    ├─ gRPC ShouldRateLimit ─▶ ratelimiter service
                                                │                              │
                                                └──────────── shared ─────────┴─▶ Redis
```

Both Envoy sidecars call the same rate limiter service (RLS), which holds the
shared counters in Redis, so limits are enforced across both API instances.

## Quick start (local, uv)

```bash
# install uv if needed: https://docs.astral.sh/uv/getting-started/installation/
uv sync

# Redis for local runs
docker compose up -d redis

# Run the service (HTTP :8000, gRPC :50051)
REDIS_URL=redis://127.0.0.1:6390/0 POLICY_FILE=policies/dev.json \
  uv run uvicorn app.main:app --port 8000
```

Or bring up the full topology with Docker Compose (Redis, limiter service,
api1 + api2, sidecar1 + sidecar2, Envoy edge load balancer on `:10000`):

```bash
docker compose up -d --build redis service api1 api2 sidecar1 sidecar2 edge
curl -i -H 'x-api-key: sk_demo' http://127.0.0.1:10000/hello
curl -i -H 'x-api-key: sk_demo' http://127.0.0.1:10000/v1/payments
```

Fail-open vs fail-closed is chosen **by endpoint**, not by port:

| Endpoint | Policies (dev) | If Redis fails (`fail_mode`) | If limiter service is unreachable |
|---|---|---|---|
| `GET /v1/payments*` | `apikey.write` (3/60s), `ip.write` | closed → 429 | closed → 500 |
| everything else, e.g. `GET /hello` | `apikey.read` (5/60s), `ip.read` | open → allowed | open → allowed |

Both behaviors are served from the single edge port `:10000`; the edge routes
`/v1/payments` to the sidecars' fail-closed internal listener and everything
else to their fail-open listener.

## API

### `POST /v1/check`

Evaluates checks atomically and returns an allow decision. HTTP 200 means the
evaluation succeeded (even when `allowed` is false); the caller turns a denial
into a 429.

```bash
curl -s -X POST http://127.0.0.1:8000/v1/check \
  -H 'content-type: application/json' \
  -d '{"checks":[
        {"policy":"apikey.requests","key":"sk_live_abc"},
        {"policy":"ip.requests","key":"203.0.113.7"}
      ]}'
```

```json
{
  "allowed": true,
  "results": [
    {"policy":"apikey.requests","allowed":true,"limit":1000,"remaining":999,"reset_ms":42000,"retry_after_ms":0},
    {"policy":"ip.requests","allowed":true,"limit":60,"remaining":59,"reset_ms":42000,"retry_after_ms":0}
  ]
}
```

- `key` is the raw identity value interpreted by the policy's `identity`
  (`api_key` → SHA-256 hashed by the core; `ip` → normalized/masked).
- Top-level `allowed` is the AND of all checks. If any check fails, **no**
  counter is incremented; a failing policy with `count_denied: true` records
  its own denied hit.
- Raw keys are never echoed, stored in Redis, or logged.
- Limits: 1–16 checks per request, `key` ≤ 256 bytes, `cost` 1–10000.
- Errors: `400` malformed/invalid, `404` unknown policy, `503`-style behavior
  is expressed through each policy's `fail_mode` instead (see below).

`GET /healthz` (liveness) and `GET /readyz` (policy snapshot loaded; reports
Redis reachability without failing readiness).

## Policies

```json
{
  "policies": [
    {
      "id": "apikey.requests",
      "enabled": true,
      "identity": "api_key",
      "match": { "domain": "api", "route": "POST /v1/*" },
      "algorithm": "sliding_window_counter",
      "limit": 1000,
      "window_seconds": 60,
      "cost_default": 1,
      "count_denied": false,
      "fail_mode": "open"
    },
    {
      "id": "ip.requests",
      "enabled": true,
      "identity": "ip",
      "match": { "domain": "api", "route": "POST /v1/*" },
      "limit": 60,
      "window_seconds": 60,
      "mask": { "v4": 24, "v6": 64 },
      "fail_mode": "open"
    }
  ]
}
```

- **Identity** — `api_key` or `ip`. API keys are hashed into
  `apikey:<base64url(sha256("rl:v1:" + raw))>`. IPs are canonicalized and
  optionally masked (`mask.v4` / `mask.v6`); CIDR inputs are accepted.
- **Matching** — `match.route` (`"METHOD /path"`, `*` wildcards) and
  `match.tier` are HTTP/SDK selectors; `match.descriptor` (e.g.
  `{"generic_key": "api.read"}`) is the Envoy descriptor selector.
  Adapter-specific selectors don't cross over (a route-only policy is never
  applied to Envoy descriptors, and a descriptor-only policy is not matched by
  `match_http`). `domain` is shared. An empty `match` applies everywhere.
- **Limits** — `limit` per `window_seconds` (integer 1..86400). Only
  `sliding_window_counter` is implemented; `subwindows > 1` is rejected until
  implemented.
- **Cost** — `cost_default` (≤ limit) and per-check `cost` override; expensive
  routes can consume more than 1 unit.
- **`record_denied` / `count_denied`** — record denied attempts for abuse-style
  limits.
- **`fail_mode`** — `open` (default) allows requests without counting when
  Redis fails; `closed` denies them with `retry_after_ms = window_ms`.
- **`mask`** — only for `identity: "ip"`; `{"v4": 24, "v6": 64}` prefixes.

### Policies from PostgreSQL (system of record)

```bash
psql "$DATABASE_URL" -f migrations/001_rate_limit_policies.sql
DATABASE_URL=postgresql://ratelimiter:ratelimiter@127.0.0.1:5433/ratelimiter \
  uv run python scripts/seed_policies.py policies/dev.json
DATABASE_URL=postgresql://... REDIS_URL=redis://... uv run uvicorn app.main:app
```

- Triggers on `rate_limit_policies` emit `NOTIFY policies_changed` and write
  `policy_audit` rows; the service also polls every `POLICY_REFRESH_SECONDS`
  (default 10 s).
- Reloads compile a new immutable snapshot atomically. Invalid policies are
  rejected and the last known good snapshot is kept; if PostgreSQL is
  unreachable at runtime the last snapshot keeps serving; a cold start with no
  database uses an empty default snapshot (fail-open for Envoy descriptors,
  `readyz` reports 503 until a real snapshot loads).
- Changing only a policy's `limit`/`window_seconds` keeps its counters
  (same Redis key); changing the algorithm starts fresh counters.

## SDK / middleware

```python
from fastapi import FastAPI
from sdk import RateLimiterClient, rate_limit_middleware, request_checks

app = FastAPI()
limiter = RateLimiterClient("http://ratelimiter:8000", timeout=0.1)

app.middleware("http")(
    rate_limit_middleware(
        limiter,
        request_checks(
            api_key_policy="apikey.requests",
            ip_policy="ip.requests",
            api_key_header="x-api-key",
            # client_ip=my_trusted_ip_resolver,  # behind a trusted proxy
        ),
        fail_mode="open",   # limiter unreachable -> allow (or "closed" -> 429)
    )
)
```

- On allow: adds `RateLimit-Limit`, `RateLimit-Remaining`, `RateLimit-Reset`
  and `RateLimit-Policy` headers (from the most restrictive check).
- On deny: returns `429 {"detail": "rate limit exceeded"}` with `Retry-After`
  (seconds, ceil of `retry_after_ms`) and the same headers.
- `default_client_ip` uses the direct connection address only; behind a
  trusted proxy supply your own resolver (never trust raw `X-Forwarded-For`).
- `fail_mode="closed"` on client transport errors returns `429` with
  `Retry-After: 1`.

## Envoy integration (Envoy edge LB + 2 sidecars + 2 APIs)

`envoy/edge.yaml` is the Envoy edge load balancer with a single public
listener on `:10000`. It routes **by endpoint**:

- `/v1/payments*` → `sidecars_closed` cluster (round-robins
  `sidecar1:10001`, `sidecar2:10001` — sidecars' fail-closed internal
  listener, `failure_mode_deny: true`).
- everything else → `sidecars_open` cluster (round-robins
  `sidecar1:10000`, `sidecar2:10000` — sidecars' fail-open internal listener,
  `failure_mode_deny: false`).
- `use_remote_address: true` appends the client address to `X-Forwarded-For`;
  routes retry once on `connect-failure,refused-stream` so a dead sidecar
  fails over to the other instance.

Envoy has no per-route `failure_mode_deny` flag (it is a property of the
filter/listener), so the two sidecar listeners are internal plumbing; the
public contract is endpoint-based (`/v1/payments` closed, everything else
open) and the client only ever uses `:10000`.

`envoy/sidecar-api1.yaml` and `envoy/sidecar-api2.yaml` are Envoy sidecars, one
per API instance (`api1:9000`, `api2:9000`). Each configures:

- `envoy.filters.http.ratelimit` with `domain: api`, gRPC cluster `ratelimit`
  (HTTP/2, our `:50051`), `enable_x_ratelimit_headers: DRAFT_VERSION_03`.
- Two internal listeners (selected by the edge per endpoint, not published to
  clients):
  - `:10000` — `failure_mode_deny: false` (fail-open when the RLS is down),
  - `:10001` — `failure_mode_deny: true` (returns 500 when the RLS is down).
- Routes: `/v1/payments` emits `generic_key=api.write` (policies
  `apikey.write`/`ip.write`, `fail_mode: closed`); `/` emits
  `generic_key=api.read` (policies `apikey.read`/`ip.read`, `fail_mode: open`).
- `use_remote_address: true`, `xff_num_trusted_hops: 1` — trusts the single
  edge Envoy hop so `masked_remote_address` is computed from the client address
  the edge forwarded.
- Per-route descriptors:
  - API key: `generic_key=api.read` + `x-api-key` header entry →
    policies `apikey.read` (5 / 60 s in `policies/dev.json`).
  - IP: `generic_key=api.read` + `masked_remote_address` (/24 IPv4, /64 IPv6)
    → policy `ip.read` (10 / 60 s, masked identity).
- `Retry-After` on 429 is returned by the RLS adapter via
  `response_headers_to_add` (works on Envoy without
  `enable_retry_after_header`, verified on v1.39). Envoy emits
  `x-ratelimit-limit/remaining/reset`; `x-envoy-ratelimited: true` is set on
  429.
- The RLS adapter receives descriptors over gRPC, maps them to policies in the
  snapshot, hashes API keys / normalizes IPs, calls the same atomic Lua batch
  as `/v1/check`, and responds with per-descriptor statuses
  (`limit_remaining`, `duration_until_reset`, informational `current_limit`).
  `hits_addend` (request or descriptor level) maps to `cost`. `quota_mode`
  `DEFAULT`/`CHECK_AND_CONSUME` is echoed; `CHECK`/`CONSUME` are rejected with
  `INVALID_ARGUMENT`.
- Missing identity entries skip that policy (e.g. no `x-api-key` → only the IP
  descriptor is checked). Unmatched descriptors/domains return `OK`.
- Proto note: `app/adapters/proto/envoy_rls.proto` is a wire-compatible subset
  of the Envoy RLS protocol (same package, message names and field numbers);
  regenerate stubs with `scripts/gen_protos.sh`.

## Verification

```bash
scripts/verify.sh static       # compileall + pytest collection
scripts/verify.sh unit         # unit + property tests, no external services
scripts/verify.sh lua          # Lua mock-Redis harness for check_batch.lua
scripts/verify.sh integration  # real Redis + Postgres via compose (project ratelimiter-test)
scripts/verify.sh envoy        # real Envoy + service + echo via compose (project ratelimiter-envoy)
scripts/verify.sh load         # measurement only, writes /tmp/opencode/verify/rate-limiter/load.json
scripts/verify.sh all          # everything above
```

- Run `uv sync` first (or pass `PYTHON=/path/to/python`); the script uses
  `.venv/bin/python` created by uv.
- Requires Docker for `integration`/`envoy`/`load`; the script fails loudly if
  Docker is unavailable rather than silently skipping. Service-dependent
  tests skip only when run directly with `pytest` without `REQUIRE_SERVICES=1`.
- JUnit XML and load results are written to
  `/tmp/opencode/verify/rate-limiter/` (override with `VERIFY_ARTIFACTS_DIR`).
- Integration/envoy projects use host ports `6390` (Redis), `5433` (Postgres),
  `8000`/`50051` (rate limiter service), `10000` (Envoy edge LB).
- The envoy e2e tests assert the edge distributes requests across both
  `api1`/`api2` instances, both sidecars share counters in Redis, and
  `/v1/payments` vs `/hello` show closed vs open behavior both when Redis is
  stopped and when the limiter service is stopped (all via the single edge
  port).
- `tests/lua/run.lua` runs deterministic boundary/batch/all-or-nothing cases
  against a mocked `redis.call`/`TIME`.

## Status and limitations

See [RESULTS.md](RESULTS.md) for measured results and [DESIGN.md](DESIGN.md)
§12 for open design items. Notable v1 limits:

- Sliding-window counter only (`subwindows` ring not yet implemented; only 1).
- Envoy adapter supports `DEFAULT`/`CHECK_AND_CONSUME` quota modes only;
  `CHECK`/`CONSUME` two-step modes are rejected.
- gRPC/HTTP ports are plain (no TLS/mTLS termination in this repo); deploy on a
  private network or front with mTLS.
- Per-endpoint algorithm overrides and most-specific-match precedence are
  designed but not implemented.
- Load-test numbers are single-machine Docker measurements, not capacity
  guarantees.
