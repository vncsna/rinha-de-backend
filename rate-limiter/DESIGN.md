# Rate Limiter Service — System Design

Status: Draft (design only, no implementation yet)

Decisions locked for this revision:

- **Algorithm:** sliding window counter
- **State:** single-node Redis, shared by all app replicas
- **Stack:** Python + FastAPI + Redis (plus a gRPC adapter for Envoy)
- **Shape:** central decision service with two front doors: HTTP JSON for
  in-app middleware/SDK, and Envoy's external rate limit gRPC protocol
  (`RateLimitService.ShouldRateLimit`) so Envoy sidecars/gateways can enforce
- **Identity dimensions:** rate limiting by **IP** and by **API key** (both
  simultaneously when a request has both)

---

## 1. Problem and scope

A shared rate limiter that lets multiple services ask "may this request
proceed?" and enforces limits per identity (API key, user, IP, tenant, route).

**Goals**

- Enforce configurable request-rate limits with low overhead on the hot path.
- Centralized counters so limits hold across all replicas of a calling service.
- Simple policy model that can be stored, versioned, and hot-reloaded.
- Limit by IP and by API key — independently and in combination.
- Work both for plain FastAPI services (SDK/middleware) and for Envoy
  sidecars/gateways (external rate limit service protocol).
- Predictable, documented behavior under failure (Redis down, policy store down).

**Non-goals (for v1)**

- Multi-region / globally distributed counters (single Redis, single region).
- Billing-grade metering or exact accounting.
- DDoS protection at the network layer (this is application-level limiting).
- Per-request idempotency (a retried check may consume quota twice; accepted for v1).

**Assumptions**

- Limiter service and Redis are on the same host/network; internal, trusted
  callers only (mTLS or private network).
- Losing counters on Redis restart is acceptable: limits briefly relax, then
  self-heal within one window.
- Traffic is roughly smooth within a window; adversarial burst patterns are
  handled conservatively as described in §3.4.

---

## 2. Architecture

The limiter has a **protocol-agnostic core** (policy matching → descriptor →
identity → Redis Lua) and **two thin front doors**:

```mermaid
flowchart LR
    subgraph InApp[In-app enforcement]
        MW[Client middleware / SDK] -->|POST /v1/check| API[HTTP adapter<br/>FastAPI]
    end
    subgraph Edge[Envoy sidecar / gateway]
        E[Envoy HTTP filter<br/>envoy.filters.http.ratelimit] -->|gRPC ShouldRateLimit| RLS[Envoy RLS adapter<br/>RateLimitService]
    end
    API --> CORE[Core evaluator<br/>policies + identity + batch]
    RLS --> CORE
    CORE -->|EVALSHA + Lua| R[(Redis<br/>counters, TTL)]
    CORE -.->|compiled snapshot, refresh| PG[(PostgreSQL<br/>policy store)]
```

- **Enforcement points** — either:
  - **Envoy** sidecar/gateway: the built-in `envoy.filters.http.ratelimit`
    filter builds descriptors from route config and calls our RLS adapter over
    gRPC; Envoy returns `429`/headers itself. No app code changes.
  - **Client middleware/SDK** in a calling service: identifies the client,
    calls `POST /v1/check`, adds `RateLimit-*` headers, returns `429` on deny.
- **Decision service** — stateless; hosts both adapters (HTTP on one port,
  gRPC on another, same event loop, same core, same Redis client). Multiple
  replicas allowed. See §5 for the Envoy mapping.
- **Core evaluator** — resolves matched policies, normalizes identities
  (hashes API keys, normalizes IPs), and sends one atomic batch to Redis.
- **Redis** — holds counters and TTLs. Source of truth for rate state.
- **PostgreSQL** — system of record for policy configuration. The service
  keeps a compiled in-memory snapshot and refreshes it (see §7).

The point of the two front doors: policy logic and counters stay in one place,
while the enforcement mechanism is whatever the deployment already has —
Envoy at the edge/sidecar, or an SDK in the app. Both paths make the same
`(policy, identity) → allowed?` decision against the same Redis counters,
so limits are shared and enforced consistently regardless of entry point.

---

## 3. Algorithm: sliding window counter

### 3.1 State and formula

For a policy with window length `W`, limit `L`, and cost `c` (tokens per
request, default 1):

- Counters live in two adjacent fixed windows: `prev` (previous window) and
  `curr` (current window), with `ws` = current window start.
- At time `now`, with `elapsed = now - ws`:

```
estimate = prev * (W - elapsed) / W + curr
```

`prev` is weighted by how much of the previous window overlaps the trailing
`W` interval; `curr` counts exactly. Allow iff `estimate + c <= L`.

- If allowed (or `count_denied` is enabled), `curr += c`.
- On a new window (`ws` advanced by exactly `W`): `prev = curr; curr = 0`.
- If more than one window passed (idle key): `prev = curr = 0`.

Example (`L = 100`, `W = 60s`): 40 requests in the previous window, 30s into
the current window → estimate `= 40 * 0.5 + curr`.

### 3.2 Key layout in Redis

One hash per `(policy_id, identity)` key:

```
key:   rl:<policy_id>:<algorithm>:<identity>
       e.g. rl:apikey.requests:sliding_window_counter:apikey:<sha256-base64url>
            rl:ip.requests:sliding_window_counter:ip:203.0.113.0/24
hash:  ws    <window start, epoch ms>
       prev  <int>
       curr  <int>
ttl:   2 * W + 1s   (bounded by PEXPIRE; old keys vanish)
```

- The identity value is already normalized (hashed API key, canonical/masked
  IP) — see §4.4. Redis never holds raw API keys.
- The algorithm is part of the key namespace: changing a policy's algorithm
  starts fresh counters and the old key expires by TTL, while changing only
  limit/window keeps the same key.
- If Redis Cluster is ever needed, wrap the policy+identity portion in a
  Redis hash tag so all checks for one key land in one slot (not needed on
  single-node today).
- Window start and window boundary are derived from **Redis server `TIME`**
  inside the script; the caller never supplies timestamps.
- TTL of `2W` is enough for the previous window's data to still exist when
  it is next read; keys idle longer are simply re-initialized.
- `maxmemory-policy` should be `volatile-ttl` (or `volatile-lru`) so only
  expiring keys are evicted; eviction still means limits relax, so alert on
  memory pressure. Do **not** use `noeviction` (writes fail → limiter errors).

### 3.3 Atomicity: Lua script via `EVALSHA`

#### Why atomicity matters (ELI5)

A check is a **read → think → write**:

1. read the counter ("you've used 99 of 100"),
2. decide ("allowed, this is 100"),
3. write the new value (`curr = 100`).

If two app replicas (or two requests in the same replica) do this at the same
time with plain separate Redis commands, here is what happens:

```
Replica A: read 99            Replica B: read 99
Replica A: 99 + 1 = 100 → OK  Replica B: 99 + 1 = 100 → OK
Replica A: write 100          Replica B: write 100
```

Both requests were allowed, but the counter says 100, not 101. The limit
leaked. Worse, if both read 99 and both write 100, or a slow writer overwrites
a newer value, the counter can drift either way. This is a classic
read-modify-write race.

A **Lua script** solves it by making Redis run the whole read-think-write as
**one indivisible step**. Think of a single bank teller behind one window:

- You hand over your withdrawal slip. While the teller is checking your
  balance, subtracting, and stamping the receipt, **nobody else is served**.
- Other customers wait in line; when they reach the window they see the
  *updated* balance. Nobody ever sees a half-finished transaction.
- Atomic here means **"no one else interleaves"**, not "rollback on error".
  If a script hits a runtime error *after* a write, that write stays. So our
  scripts validate arguments first and write last, and are simple enough that
  they cannot fail half-way (see "rules" below).

So: **Redis executes one command or one script at a time.** A Lua script is
just one command from Redis's point of view. That single-threaded execution
is what makes it atomic; we are not relying on locks, transactions, or
optimistic retries.

Why not the alternatives:

| Approach | Why not |
|---|---|
| `GET` then `INCR`/`SET` from the client | Race described above. |
| `WATCH` + `MULTI`/`EXEC` | Correct, but needs a retry loop on conflict; more round trips and worse under contention. |
| `INCR` alone | Works for a dumb fixed-window counter, but can't do the weighted sliding-window estimate + conditional consume atomically in one step. |
| A lock in the app | Distributed locks are slower and can fail; unnecessary when Redis can do it. |

**One script, one decision.** Everything happens inside that single Lua
execution:

1. `TIME` — Redis's own clock, so callers can't lie about timestamps;
2. normalize `ws`/`prev`/`curr` for the window;
3. compute the estimate and decide allow/deny;
4. increment `curr` only if allowed (or `count_denied` is set);
5. `PEXPIRE` the key.

No other request can interleave between step 1 and step 5.

**Batch atomicity (multiple policies at once).** A request often needs to pass
several limits together, e.g. IP limit AND API-key limit AND route limit. The
batch script evaluates *all* checks first, and only if **all** pass does it
increment **all** counters; if any fails, it increments **none**. Like buying
three items with three coupons: either every coupon is valid and all are
stamped, or the sale is declined and no coupon is spent. This avoids burning
quota on a request that was going to be denied anyway, and it's one Redis
round trip instead of N.

Envoy's descriptor batch already carries the same semantics ("limit on ALL
descriptors; over limit if any is over"), so the same script serves both
front doors — see §5.

**What atomicity does *not* give us** (so we don't expect too much):

- **Not durability.** No AOF/RDB for counters; a Redis restart resets them.
- **Not idempotency.** If the script ran but the reply timed out, quota was
  consumed and the caller doesn't know. Retrying may consume again —
  conservative (under-admission), accepted for v1.
- **Not cross-key magic.** Atomic across all checks in one script call, not
  across separate `/v1/check` calls. Each request should send all its checks
  in one call.
- **No rollback of a script that already returned.** Once the script returns
  "allowed", the increment is permanent for that window.

**Script rules we follow** to keep the above true:

- No `EVAL` loops over unbounded input; per-check work is O(1); the batch is
  bounded (e.g. ≤ 16 checks).
- No `KEYS`/`SCAN`/`SORT`; deterministic (in Redis 5+ scripts are
  effects-replicated; deterministic-by-arguments is still good hygiene).
- All time comes from Redis `TIME`; callers never pass `now`.
- Validate arguments before the first write so a bad check can't half-apply;
  in the batch script, evaluation is pure and writes happen only at the end.

Client details:

- `SCRIPT LOAD` at startup or rely on `EVALSHA` with `NOSCRIPT` fallback to
  `EVAL`; cache the SHA in-process.
- Use `redis.asyncio` with a persistent connection pool (unix socket if
  colocated, otherwise loopback/private address).
- Denied responses include `retry_after_ms`: the time until `estimate + c <= L`
  assuming no other traffic (closed-form from the piecewise-linear decay of
  `estimate`), falling back to the window boundary as a simple upper bound.

### 3.4 Accuracy and known weaknesses

The estimate assumes requests in the previous window were spread uniformly.
That is exact for smooth traffic and approximate for bursts:

- **Over-rejection** is possible (estimate counts previous-window traffic more
  than actually overlaps).
- **Over-admission** is possible when previous-window traffic clustered near
  the window end: at the extreme, almost `L` requests late in the previous
  window plus almost `L` allowed again near the end of the current window ≈ a
  2× burst in a trailing `W` — same failure mode as a fixed window, though
  only under boundary-aligned traffic.

Mitigation options (design for, implement in v1 as configurable `subwindows`,
default `1`):

- **Sub-window ring** (`N` buckets of `W/N` in the same hash): trailing
  estimate = exact counts of fully covered sub-buckets + weighted fraction of
  the partially covered one. `N = 6..10` cuts the worst-case error
  dramatically for a few extra hash fields and loop iterations in Lua.
- If a specific limit must be exact, use a per-key sliding log or token
  bucket implementation for that policy later (keep the policy engine
  algorithm-agnostic — see §3.5).

Document the error bound in the public contract so callers know limits are
"approximate within one window; never exact at boundaries."

### 3.5 Why not the alternatives

| Algorithm | Why not as default |
|---|---|
| Fixed window | Simple, but allows a 2× burst at every boundary with smooth traffic too. |
| Sliding window log | Exact, but O(limit) memory per key and more work per request; reserve for strict policies. |
| Token bucket / GCRA | Excellent (compact, burst-aware), but the team chose sliding window counter; keep the interface open so a policy can name its algorithm later. |

The Lua implementation should sit behind a small `Algorithm` interface in the
service so token bucket/GCRA can be added without touching the API.

### 3.6 Counter-consumption semantics

- **Only allowed requests consume quota** by default. Denied requests are not
  recorded, so clients can retry once capacity frees.
- Policy flag `count_denied: true` records denied requests too (useful for
  aggressive abuse limits).
- `cost` lets expensive routes consume more than 1 token; `cost > L` is
  always denied (document as a validation error at policy-save time, not a
  runtime surprise).

---

## 4. API contract

### 4.1 `POST /v1/check`

The service evaluates one or more checks atomically and returns an allow
decision. It returns HTTP 200 when evaluation *succeeded*, regardless of
whether the checks allowed; calling middleware turns a denial into a 429 for
the end user.

Request:

```json
{
  "checks": [
    { "policy": "apikey.requests", "key": "sk_live_<raw-key>", "cost": 1 },
    { "policy": "ip.requests",     "key": "203.0.113.7" }
  ]
}
```

- `key` is the raw identity value, interpreted per the policy's `identity`
  (`api_key` → hashed by the core; `ip` → normalized/masked). Callers may omit
  `cost` (default from policy).
- Limits: cap checks per request (e.g. 16), key length (e.g. 256 bytes),
  key charset/namespace validation.

Response:

```json
{
  "allowed": true,
  "results": [
    {
      "policy": "apikey.requests",
      "allowed": true,
      "limit": 1000,
      "remaining": 999,
      "reset_ms": 60000,
      "retry_after_ms": 0
    },
    {
      "policy": "ip.requests",
      "allowed": true,
      "limit": 60,
      "remaining": 59,
      "reset_ms": 60000,
      "retry_after_ms": 0
    }
  ]
}
```

- The response does **not** echo the raw key (or IP by default); it is
  correlated by policy ID and request order. Callers already know what they
  sent, and logs/metrics never carry secrets.
- `allowed` is false if any check failed; in that case no counter was
  incremented (all-or-nothing, §3.3).

- `allowed` at top level = AND of all checks; increments happen only when it
  is `true` (per §3.3).
- `remaining = max(0, floor(L - (estimate + consumed)))`.
- `reset_ms`: ms until the current window rolls over.
- Deny response still returns 200 with `allowed: false` and per-check detail
  for the failing check(s), plus `retry_after_ms`.

### 4.2 Enforced HTTP responses (middleware)

On allow:

```
RateLimit-Limit: 100
RateLimit-Remaining: 99
RateLimit-Reset: 42          (seconds until reset, rounded up)
RateLimit-Policy: "api.requests";q=100;w=60
```

On deny: HTTP `429` with `Retry-After` (seconds, integer, ≥ 1) and the same
`RateLimit-*` headers. Use IETF draft header names; expose an option to also
emit legacy `X-RateLimit-*` for clients that expect them.

### 4.3 Errors

| Condition | Response | Client behavior |
|---|---|---|
| Malformed request / unknown policy | `400`/`404` JSON error | bug on caller side |
| Policy disabled | `200` allowed, no state change | — |
| Redis timeout/error | `503` (or policy `fail_mode`) | apply fail mode |
| Service unavailable | connect error/5xx | apply fail mode |

### 4.4 Identities: IP and API key

Every policy declares which identity it limits (`identity: "ip"` or
`"api_key"`; extensible later to `"jwt_sub"`, `"tenant"`, ...). The adapter
supplies the raw identity value; **the core normalizes/transforms it**
according to the policy before touching Redis or logs. Request and policy
therefore reference the same concept: `key` is the raw value (an IP string or
an API key), interpreted through the policy's `identity` type.

**API key**

- Raw key arrives only over the internal hop (mTLS / private network). Never
  written to Redis or logs as-is.
- Core hashes it: `identity = "apikey:" + base64url(sha256("rl:v1:" + raw))`
  (a domain prefix prevents cross-context correlation; a keyed hash is an
  option if offline enumeration matters).
- Redis key becomes `rl:<policy_id>:apikey:<hash>`.
- Hash input is the key as presented by the client (`x-api-key`,
  `Authorization` already stripped by the gateway, etc.). The limiter does not
  look up keys or parse tokens — authentication stays where it already is.
- Cardinality is bounded by issued keys; still bound key length (e.g. ≤ 256 B)
  and reject empty/oversized values before hashing.

**IP**

- Comes from the **trusted** connection metadata, never from a raw
  client-supplied header:
  - Envoy: `remote_address` / `masked_remote_address` actions — Envoy
    populates these from the trusted address derived from the connection /
    `x-forwarded-for` per its `use_remote_address` and trusted-hop settings.
    Get those settings right at the edge/sidecar (§5.4); with no trusted
    chain configured you may get an internal hop's IP or no descriptor.
  - HTTP adapter: the SDK passes the resolved client IP from its own trusted
    proxy handling; the limiter service must not trust arbitrary
    `X-Forwarded-For` on its own port.
- Normalize before use: canonical IPv6 form, strip port, reject malformed
  values (treat as missing identity → skip policy or use a configured
  fallback bucket).
- Optional masking for cardinality: IPv4 `/24`, IPv6 `/64` (Envoy
  `masked_remote_address`, or core-side masking when the SDK supplies a full
  IP). Exact IP remains available for tighter limits.
- Redis key: `rl:<policy_id>:ip:<normalized-or-masked-address>`.

**Both at once (typical public API)**

Policies are independent dimensions; all matched policies must pass:

| Policy | Identity | Limit | Protects against |
|---|---|---|---|
| `apikey.requests` | `api_key` | 1000/min | per-customer quota / abuse with a key |
| `ip.requests` | `ip` / `/24` | 60/min | key-less floods, key guessing, bots |

- Both checks go in the **same batch** and are atomic together (§3.3).
- Request **without** an API key: only the IP policy matches (no phantom API
  key bucket). "API key required" is an auth-layer decision, not a limiter
  decision; the gateway can still apply a stricter anonymous IP policy.
- Same API key seen from many IPs is caught by the API-key policy; many keys
  from one IP are caught by the IP policy.
- Per-route/tier overrides are just more policies matched by the same
  `match` criteria (route, domain, tier) — not a second mechanism.

**Cardinality and memory**

Per-IP limits are the unbounded dimension (botnets, IPv6). Mitigations:
TTL `2W` bounds each key's lifetime; policy `mask` option for `/24`//`64`
aggregation; alert on Redis memory and `DBSIZE`; `volatile-ttl` eviction is
the last resort (evicting a counter relaxes that key's limit). Rough budget:
on the order of 100–200 B per key including hash overhead, so ~1M active IP
keys ≈ low hundreds of MB — measure, don't trust the estimate. Per-API-key
keys are bounded by key issuance and don't need masking.

---

## 5. Envoy sidecar / gateway integration

### 5.1 Shape

Envoy's built-in `envoy.filters.http.ratelimit` filter can (a) be the
enforcement point (return 429, add headers, honour Retry-After) and (b) build
rate-limit descriptors from route config and send them to an **external rate
limit service** over gRPC: `envoy.service.ratelimit.v3.RateLimitService /
ShouldRateLimit`. We implement that gRPC service as a second adapter on the
same core:

- same compiled policy snapshot, same identity normalization, same Redis
  counters, same atomic batch script;
- enforced at the edge gateway or as a per-pod sidecar, with **no application
  changes**;
- requests reaching the service through Envoy and requests checked via the
  HTTP SDK/middleware share counters, so whichever path a request takes the
  limit holds.

Environment note: the limiter service needs mTLS/authorization for its gRPC
port (an unauthenticated RLS endpoint is a quota bypass), and the adapter
process must share the same core instance/Redis as the HTTP adapter.

### 5.2 Protocol mapping

| Envoy RLS field | Our model |
|---|---|
| `domain` | policy domain / calling-app namespace |
| `descriptors[]` | one check per descriptor, matched against policies |
| descriptor entry `generic_key` | policy selector (e.g. route/tier label, like `"api.read"`) |
| descriptor entry `x-api-key` (from `request_headers` action) | `api_key` identity value (raw → hashed in core) |
| descriptor entry `remote_address` / `masked_remote_address` | `ip` identity value (trusted address, optionally masked) |
| `hits_addend` | cost (default 1) |
| multiple descriptors | **all must pass** — matches our all-or-nothing batch; `OVER_LIMIT` if any fails |
| `quota_mode` | support `DEFAULT` / `CHECK_AND_CONSUME`; echo it in the response; reject other modes with a gRPC error (no two-step CHECK/CONSUME in v1) |

Descriptor → policy matching is configuration: a policy's `match` can require
`domain` and descriptor entries (e.g. `generic_key: "api.read"`), and its
`identity` selects which entry supplies the identity value. Unknown domains,
missing expected entries, or malformed values produce "no matching policy"
behavior (allow, logged) — never a crash or an implicit global limit.

### 5.3 Response mapping

- `overall_code`: `OK` or `OVER_LIMIT`. Envoy turns `OVER_LIMIT` into `429`
  (or `rate_limited_status`) and adds `x-envoy-ratelimited`.
- `statuses[i]` (one per request descriptor, same order): `code`,
  `current_limit` (`requests_per_unit` + `SECOND`/`MINUTE`/`HOUR`/`DAY`, with
  `unit_multiplier` for windows like 10 min — informational/debug),
  `limit_remaining`, `duration_until_reset` = our `retry_after_ms`.
- `enable_retry_after_header: true` is available only in newer Envoy
  releases. For compatibility (verified with Envoy v1.39) the adapter returns
  `Retry-After` through `response_headers_to_add` (seconds, ceil of the largest
  retry-after among failing checks, minimum 1). Don't set both on newer Envoy.
- `enable_x_ratelimit_headers: DRAFT_VERSION_03` makes Envoy emit
  `x-ratelimit-limit`, `x-ratelimit-remaining`, and `x-ratelimit-reset` from
  the descriptor statuses. The integration test pins these headers; only one
  source should emit them (Envoy here, not `response_headers_to_add`).
- `raw_body`: optional JSON body for the 429 response (currently empty).

### 5.4 Example Envoy configuration (sketch)

```yaml
# http_filters on the listener:
- name: envoy.filters.http.ratelimit
  typed_config:
    "@type": type.googleapis.com/envoy.extensions.filters.http.ratelimit.v3.RateLimit
    domain: api
    failure_mode_deny: false          # fail-open if the RLS is unreachable
    enable_x_ratelimit_headers: DRAFT_VERSION_03
    # Retry-After is returned by our RLS via response_headers_to_add,
    # which works on Envoy versions without enable_retry_after_header.
    rate_limit_service:
      transport_api_version: V3
      grpc_service:
        envoy_grpc:
          cluster_name: ratelimit      # our gRPC adapter, mTLS
        timeout: 0.1s
- name: envoy.filters.http.router
```

```yaml
# on the route, enforce both API-key and IP limits:
typed_per_filter_config:
  envoy.filters.http.ratelimit:
    "@type": type.googleapis.com/envoy.extensions.filters.http.ratelimit.v3.RateLimitPerRoute
    rate_limits:
    - actions:                        # descriptor 1: API key
      - generic_key: { descriptor_value: "api.read" }
      - request_headers:
          header_name: x-api-key
          descriptor_key: x-api-key
    - actions:                        # descriptor 2: IP (masked for cardinality)
      - generic_key: { descriptor_value: "api.read" }
      - masked_remote_address: { v4_prefix_mask_len: 24, v6_prefix_mask_len: 64 }
```

Notes:

- **Keep IP and API-key descriptors separate** (`rate_limits` entries). By
  default, if the `request_headers` action's header is absent, that descriptor
  isn't generated — which is what we want: a keyless request still sends the
  IP descriptor and gets IP-limited, with no phantom API-key bucket. (Newer
  Envoy has `skip_if_absent: true` if you'd rather always call RLS and omit
  the entry.)
- Use `remote_address` instead of `masked_remote_address` for exact-IP limits.
  Both derive the address from the trusted XFF/peer chain per Envoy's
  connection-manager settings: set `use_remote_address: true` on the edge
  listener and the correct `xff_num_trusted_hops` on a downstream sidecar, and
  verify the descriptor values in a test. Misconfiguration here means limits
  keyed on a proxy's IP — silently wrong.
- Routes that should be exempt (health checks, static assets): omit the
  `rate_limits` config or set `vh_rate_limits: IGNORE`.

### 5.5 Failure behavior under Envoy

Two failure knobs, at different layers:

- **Envoy → RLS unreachable/timeout:** Envoy's `failure_mode_deny` decides
  globally: `false` (default) allows the request, `true` returns `500`. This
  is the coarse "limiter service is down" switch and belongs to the Envoy
  deployment; keep it `false` for availability unless the route is
  security-critical.
- **Redis failure inside the RLS:** our service applies per-policy
  `fail_mode` by answering a decision rather than an error: `open` → `OK`
  (no increment), `closed` → `OVER_LIMIT` for that descriptor so Envoy emits
  a normal `429`. Only if the whole adapter is broken does Envoy's
  `failure_mode_deny` kick in.

**Per-endpoint open/closed:** Envoy has no per-route `failure_mode_deny`
(it is a filter/listener property). Two mechanisms give per-endpoint behavior
without exposing two ports:

1. Redis-down behavior is per policy: each endpoint's descriptor matches
   policies with its own `fail_mode` (e.g. `api.read` → open, `api.write` →
   closed).
2. RLS-unreachable behavior: each sidecar runs two internal listeners
   (`failure_mode_deny: false` and `true`). A single public edge listener
   routes endpoints by path to the matching sidecar pool
   (`/v1/payments` → closed pool on sidecar `:10001`, everything else → open
   pool on sidecar `:10000`). Clients only see the single edge port.

Latency: the Envoy path adds one gRPC hop (Envoy → RLS) before the Redis
call. Keep the adapter close to Redis, use a tight gRPC timeout
(50–100 ms), reuse the HTTP/2 connection (Envoy does), and keep the
per-request script work O(1). An Envoy `local_ratelimit` filter ahead of the
external one can shed extreme per-pod overload cheaply, but Redis stays the
authoritative shared state.

### 5.6 Python implementation notes

- `grpcio` + `grpcio-tools`. The repo vendors a **wire-compatible subset** of
  the Envoy RLS protocol (`app/adapters/proto/envoy_rls.proto`, same message
  and field numbers as `envoy/service/ratelimit/v3/rls.proto`,
  `RateLimitDescriptor`, and `HeaderValue`) instead of the full transitive
  proto closure. Generated stubs are committed; regenerate with
  `scripts/gen_protos.sh`. This was verified end-to-end against Envoy
  v1.39.
- Serve with `grpc.aio` in the same asyncio loop as FastAPI/uvicorn, sharing
  the Redis client, policy snapshot, and limiter core. Separate port; ideally
  separate deployment from the HTTP adapter if load differs.
- Standard gRPC health service; readiness should require a loaded policy
  snapshot, not Redis reachability (Redis-down still answers via
  `fail_mode`).
- Adapter code stays thin: translate proto → internal `Check` objects, call
  `core.evaluate_batch`, translate result → proto. All policy/identity/Redis
  logic stays in the shared core.

---

## 6. Redis failure modes and degradation

Single-node Redis is a single point of failure by construction; the design
must specify what happens when it is gone.

| Failure | Effect | Chosen behavior |
|---|---|---|
| Redis unreachable / timeout | checks cannot be evaluated | Per-policy `fail_mode`: `open` (allow) or `closed` (deny). **Default `open`** for availability, configurable per policy; security/abuse policies can be `closed`. |
| Timeout *after* the script ran | quota may be consumed without a returned decision | Client retries may double-consume; conservative (under-admission), accepted. |
| Redis restart / data loss | counters reset | Limits briefly relax, then recover after one window. Acceptable; no persistence (AOF/RDB off) needed for counters. |
| Eviction under memory pressure | counters lost, limits relax | Alert on memory and key count; `volatile-ttl` only; consider emergency fail-closed. |
| Slow Lua / big KEYS | all checks slow | Keep scripts O(1) per check, no `KEYS`/`SCAN` in scripts, monitor `SLOWLOG` and p99. |
| Hot key (e.g. global policy) | single Redis core saturates | Capacity ceiling of one Redis instance; avoid global policies on the hot path where possible; revisit sharding/approximation if needed. |
| Client-side call stuck | adds latency | Tight timeout (e.g. 50–100 ms budget for the check), then apply `fail_mode`. |

Optional stretch: an **emergency local limiter** in middleware (conservative
per-replica share of the limit) during fail-open windows, so an outage does
not remove all protection.

Thundering herd: `Retry-After` should be honored by clients with jitter;
the API doesn't need to schedule retries itself.

---

## 7. Policy configuration

### 7.1 Policy model

```json
{
  "id": "apikey.requests",
  "enabled": true,
  "identity": "api_key",
  "match": {
    "domain": "api",
    "route": "POST /v1/*",
    "tier": ["free", "pro"],
    "descriptor": { "generic_key": "api.read" }
  },
  "limit": 1000,
  "window_seconds": 60,
  "cost_default": 1,
  "algorithm": "sliding_window_counter",
  "subwindows": 1,
  "count_denied": false,
  "fail_mode": "open"
}
```

```json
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
```

- One policy = one rate limit dimension: `identity` (`ip` or `api_key`) +
  matched scope + limit window.
- `match` fields are ANDed and **adapter-specific selectors are not
  interchangeable**: the HTTP adapter/SDK evaluates `route`/`tier` and ignores
  policies that only declare a `descriptor` selector; the Envoy adapter
  evaluates `domain` + descriptor entries (`generic_key`, etc.) and ignores
  policies that declare a `route` selector (so HTTP route policies are never
  double-applied on the Envoy path). An empty `match` applies to both adapters.
  Identity values for Envoy come from descriptor entries (`x-api-key`,
  `remote_address`/`masked_remote_address`).
- A request can match several policies (e.g. API-key + IP); **all must
  allow** (AND), evaluated atomically in one script call (§3.3). Precedence
  lives in *which policies match* — not in check order. Per-endpoint algorithm
  overrides (most-specific-match-wins) are not implemented yet.
- `mask` (optional, IP policies): `{"v4": 24, "v6": 64}` — prefix length to
  apply per address family; absent = exact IP (a `/32`//`128` input is treated
  as an exact address). Envoy can mask before sending
  (`masked_remote_address`); the core applies the same
  normalization/masking if the adapter sends a full address or a different
  prefix.
- Matching is compiled into in-memory routing tables at load time (per
  adapter: HTTP route/tier table; Envoy domain + descriptor-entry table) so
  the hot path does lookups, not pattern scans.
- Validation at save time: `limit >= 1`, `1 <= cost_default <= limit`,
  `window_seconds` bounded (e.g. 1 s – 24 h; sub-minute windows need ms
  precision in the hash), IDs unique, known `identity`, `mask` in range,
  `match.descriptor` keys/values sane.

### 7.2 Storage and distribution

- **PostgreSQL is the system of record.** Tables: `rate_limit_policies`
  (id, revision, spec jsonb, enabled, updated_at) plus a `policy_audit`
  history of revisions.
- The limiter service holds a **compiled snapshot** with a revision number.
  Refresh paths:
  1. `LISTEN policies_changed` + `NOTIFY` on write (fast, sub-second).
  2. Periodic poll fallback (e.g. every 10 s) and on reconnect.
- Snapshot is immutable and swapped atomically; in-flight checks use the
  snapshot they started with. Each check's response/log carries the policy
  revision.
- **If Postgres is down:** keep serving the last known good snapshot
  indefinitely (log/alert); at cold start with no snapshot use a built-in
  `.default` config (fail-open) and alert loudly.
- Config changes are additive/smooth: changing a limit resets neither the
  counters nor keys (counters are per policy id + identity, TTL-bounded).

---

## 8. Performance targets and budgets

Targets are to be validated by benchmark, not assumed (see §11):

- Decision latency (service call, local network, Redis loopback):
  **p50 < 1 ms, p99 < 3 ms**; timeout at **50–100 ms**.
- Throughput ceiling is one Redis instance and its single command thread;
  each check is one `EVALSHA`. Batching multi-policy checks into one call is
  the primary lever. Keep scripts short and allocation-free.
- Calling-side middleware overhead should stay well under a millisecond
  excluding the check.
- Redis: unix socket if colocated; otherwise loopback. No TLS on the loopback
  hop (host-level trust); TLS if crossing hosts.
- Connection pool: size to service concurrency; never connect per request.
- Load test the limiter itself before putting it in a request path; record
  numbers like the other experiments in this repo.

---

## 9. Observability

Metrics (Prometheus-style):

- `ratelimit_decisions_total{policy, decision}` — never label by key/identity
  (unbounded cardinality).
- `ratelimit_check_duration_seconds{stage}` (service total, redis).
- `ratelimit_redis_errors_total{type}` and timeout count.
- `ratelimit_policy_reloads_total{result}`, `ratelimit_policy_snapshot_age_seconds`.
- Redis `used_memory`, `DBSIZE`, key-cardinality sampling (from info, never
  `KEYS`).

Logs and traces:

- Structured logs for denies, sampled, with `policy`, `revision`, and a key
  hash (never raw PII or full API keys).
- Audit log for policy writes (who/when/revision).
- Trace span around `/v1/check` with policy IDs and Redis time.
- Alerting: Redis down, policy snapshot stale, Redis memory high, deny ratio
  spikes, check latency SLO burn.

---

## 10. Security

- Internal-only service: mTLS or network policy; an unauthenticated limiter
  is a bypass and a quota-drain vector.
- Validate identity keys (length/charset/max count per request) to prevent
  key-space abuse; namespace keys per calling service.
- Admin/policy-write API separated from `/v1/check` and separately
  authorized.
- Trusted proxy configuration for client IPs; no client-supplied forwarded
  headers trusted directly.
- Don't leak policy internals in 429 bodies (headers are enough).

---

## 11. Testing plan

- **Unit, deterministic clock:** window math at exact boundaries
  (`elapsed = 0`, `elapsed = W`, rollover, multi-window gap), cost > 1,
  `cost > limit`, `count_denied`, subwindows = 1 and > 1.
- **Identity transforms:** API keys hashed (never appear in Redis keys/logs,
  hashing deterministic per domain, length/charset bounds), IP normalization
  (IPv4/IPv6 canonical, port stripping, malformed → skip/fallback), IP masking
  `/24` and `/64`, same key from different domains doesn't collide.
- **Reference comparison (property-based):** random request sequences against
  an exact sliding-log oracle; assert allow/deny never exceeds the documented
  worst-case error bound, and is exact for smooth traffic.
- **Redis integration (real Redis):** concurrent bursts from many clients —
  atomic Lua means a burst from empty state allows at most `L` in the first
  window; batch all-or-nothing semantics (IP fails → API-key counter
  unchanged, and vice versa); TTL expiry; `NOSCRIPT` fallback; counter reset
  on key eviction/restart behaves as documented.
- **Envoy adapter tests:** proto-level unit tests for `ShouldRateLimit`
  mapping (domain, descriptors, `hits_addend`, missing header, `quota_mode`
  echo/error, `duration_until_reset`, `overall_code`); an end-to-end test with
  a real Envoy binary + route config: request under/over limit → `200`/`429`,
  `Retry-After` and `X-RateLimit-*` headers present, keyless request still
  IP-limited, `failure_mode_deny` behavior when RLS is stopped, and shared
  counters between Envoy and HTTP `/v1/check` against the same Redis.
- **Failure injection:** Redis down, timeout, slow Redis, Postgres down at
  runtime and at cold start, `fail_mode` open vs closed.
- **Contract tests:** `/v1/check` request/response schema, `429` +
  `Retry-After` and `RateLimit-*` headers, 400s on invalid input.
- **Load tests:** measure overhead of middleware + service call + Redis;
  verify p50/p99 targets and the throughput ceiling; hot-key experiment;
  optional Envoy-path latency comparison.

---

## 12. Open questions / to revisit before implementation

**Status after initial implementation (see `README.md` / `RESULTS.md`):**
per-policy `fail_mode` (`open` default, `closed` supported) and Envoy's
`failure_mode_deny` are both implemented; `subwindows > 1` is rejected by
validation until implemented; both HTTP and Envoy adapters exist; policies can
come from a JSON file or PostgreSQL (migration + NOTIFY/poll reload + audit);
`retry_after_ms` uses the closed-form decay; Envoy trust is configured with
`use_remote_address: true` in the sample config; IP masking supports both
exact IP and `{"v4": ..., "v6": ...}` prefixes; fail-open/closed is selected
per endpoint (policy `fail_mode` for Redis failures, edge path routing to
sidecar open/closed listeners for RLS outages). Remaining items below are
still open for future work:

1. **Fail mode default:** proposed `open`, but security-sensitive policies
   should set `closed`; confirm per-environment default. Note this split:
   per-policy `fail_mode` covers Redis failures inside the service; Envoy's
   `failure_mode_deny` covers the RLS being unreachable. Decide defaults for
   both and document them together.
2. **Sub-window accuracy:** start at 1 sub-window (pure two-bucket) or build
   the ring from day one? Proposed: implement ring-capable script, default 1.
3. **Which callers first:** Envoy sidecar/gateway, the Rinha FastAPI apps
   (HTTP middleware), or both? The core is the same; this decides which
   adapter and integration test comes first.
4. **Policy source:** is Postgres required for v1, or should policies start
   as a YAML/JSON file with a DB-backed control plane later? The policy
   schema does not depend on the answer.
5. **`retry_after_ms` precision:** closed-form decay time vs simple
   "next window" upper bound for v1.
6. **Redis deployment:** standalone process, sidecar, or one per host? Who
   operates it and what is the restart/monitoring story?
7. **IP trust topology:** where is Envoy deployed (edge gateway, per-pod
   sidecar, both) and how does the real client IP reach it — `use_remote_address`
   at the edge, `xff_num_trusted_hops` in sidecars, or PROXY protocol from an
   L4 LB? This must match the Envoy descriptor config (§5.4) and be tested;
   wrong settings silently limit the wrong IP (a proxy's).
8. **IP masking default:** exact IP for logged-in/API-key traffic and `/24`//
   `/64` for anonymous IP limits, or masked everywhere for memory safety?
   Affects Redis memory and fairness for shared NAT egress. Default proposed:
   exact IP allowed; use masking where cardinality matters.
