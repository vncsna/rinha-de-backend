# Optimization insights: FastAPI and PostgreSQL

Lessons from the reproducible Rinha de Backend experiments in this repository.
The goal is to test FastAPI with PostgreSQL (and Redis where an edition calls
for measured caching or coordination), not to replace them or weaken their
guarantees.

## Constraints shape the optimization space

- **Keep FastAPI as the HTTP framework.** Swapping to another framework or a
  hand-written ASGI app measures a different stack, not this experiment.
- **Preserve PostgreSQL durability and integrity.** `synchronous_commit=off`,
  `fsync=off`, `UNLOGGED` tables, and dropped foreign keys or constraints are
  outside the experiment boundary.
- **Most remaining gains are workload-specific.** Reducing work per request,
  matching indexes to queries, and fixing connection/proxy limits matter more
  than generic server tuning copied from a checklist.
- **Measure the bottleneck, not the knob.** A bottleneck can be Python CPU,
  PostgreSQL locks or WAL, Nginx file descriptors, ephemeral ports, or the
  benchmark generator itself.

## What moved the needle

### Consolidating SQL round trips

In 2024, combining the balance update and ledger insert into one data-modifying
CTE, and reading the statement in one query, produced the clearest local gain:

| Metric | Change |
| --- | ---: |
| Throughput | +11.7% |
| Mean latency | −10.5% |
| p50 / p95 / p99 | −18.0% / −10.6% / −10.2% |

The transaction and statement endpoints changed together, so this experiment
did not isolate each query. The takeaway is still useful: fewer round trips and
a single PostgreSQL snapshot per request reduced both latency and Python-side
coordination overhead. See [2024/RESULTS.md](2024/RESULTS.md).

### Indexes matched to the query

In 2023, adding a `pg_trgm` GIN index over normalized search fields changed
search throughput from 11.77 to 799.99 req/s and p99 from 4.29s to 146ms in a
missing-term-heavy workload. Short terms below three characters still needed a
scan. A search index is not free on writes, so it should be justified by the
actual read/write mix. See [2023/RESULTS.md](2023/RESULTS.md).

### Removing avoidable error and connection work

- Replacing duplicate-key exceptions with `ON CONFLICT DO NOTHING` removed a
  PostgreSQL error path. The performance effect was not measured separately,
  but avoiding exceptions in the normal control flow is generally cheaper and
  quieter.
- Raising Nginx and API `nofile` limits, increasing `worker_connections`, and
  eliminating file-descriptor exhaustion turned the 2023 baseline from 57.8%
  failed checks to 10.1% failed checks across the combined changes. Connection
  resource limits can look like application latency until logs are inspected.

### Event loop and proxy tuning help when the request path is CPU-bound

- uvloop results were **mixed** in both 2023 and 2024: it improved some
  lower-concurrency or five-account cases, but was slower or had worse tail
  latency in others. Both editions keep uvloop as the default after testing it.
- Porting uvloop and Nginx connection settings to 2025 improved uncapped local
  medians from 386.86 to 429.35 req/s at 8 workers (+11.0%) and from 520.37 to
  537.81 req/s at 16 workers (+3.3%). Within that stack, uvloop versus asyncio
  was +5.5% at 8 workers and −5.4% at 16 workers, again showing load-sensitive
  results. See [2025/RESULTS.md](2025/RESULTS.md).
- In 2026, exhaustive NumPy vector search dominated request cost. uvloop showed
  a higher local median at 2 workers (23.41 to 25.48 req/s), but this is
  secondary to algorithmic cost and noisy on a shared host. See
  [2026/RESULTS.md](2026/RESULTS.md).

### Connection pools are queues, not free throughput

The 2024 pool experiment tested 2, 4, 6, 10 and 12 connections per API instance.
There was no consistent winner: small pools degraded at 32 workers, pool 6 was
strong on a single hot account, and pool 12 led one 32-worker, five-account
case. The default remains 6. Pool size also interacts with long-lived workers:
in 2025, four background tasks per API can hold pooled connections while waiting
on external payment processors, leaving fewer connections for request handlers.
Expose pool size for benchmarking rather than assuming bigger is better.

### Blocking work and worker design outweigh micro-tuning

- A single hot account serializes PostgreSQL row updates and durable commits;
  HTTP or runtime tuning cannot remove that serialization.
- In 2025, separating payment acceptance (HTTP enqueue) from processor delivery
  (background workers with `SKIP LOCKED`) keeps HTTP latency low, but the local
  benchmark measures enqueue/summary latency only. Queue drain and reconciliation
  are separate correctness and capacity checks.
- In 2026, replacing exhaustive scoring with a better search algorithm or data
  layout is the only realistic path toward the official 1,200 iterations/s
  ramp; uvloop and Nginx connection tuning cannot compensate for per-request
  vector search cost.

## What was less effective or needs care

### Generic PostgreSQL knobs on tiny, short runs

For the 2024 local benchmarks, the database was small and runs lasted seconds.
Raising `shared_buffers` beyond 24MB, changing checkpoint limits, tuning
autovacuum, or disabling JIT would barely affect a fresh 15-second run: the
working set fit in memory, checkpoints did not trigger, and JIT was not used.
The settings that would change single-account commit latency (`fsync=off`,
`synchronous_commit=off`, `UNLOGGED`) are excluded. Tune maintenance and
memory settings for sustained runs, larger data, or measured pressure, not by
default.

### Disabling Nginx client keepalive is a workload-specific tradeoff

The 2023 `keepalive_timeout 0s` setting greatly reduced premature closes in the
Gatling workload and persisted more people, but p99 latency rose from roughly
2.1s to 19–22s and connection churn increased. It was not copied blindly to
2025/2026 because those workloads lack the same premature-close evidence.
Use it only when host ephemeral-port or connection exhaustion is demonstrated.

### Bigger database CPU slices are not always better

In the 2023 0.75 vs 0.90 PostgreSQL CPU comparison, the 0.90 allocation
performed worse in that run and produced Nginx connection-slot warnings.
Resource rebalancing only helps when the target is the actual saturated service
and the proxy/client limits are not the next bottleneck.

### Framework overhead is real but often secondary

FastAPI and Pydantic add CPU overhead, but swapping frameworks is out of scope.
Within FastAPI, changes such as response encoding, Uvicorn HTTP implementation,
and unnecessary middleware are legitimate only when the API CPU share is the
measured limiter. Exhaustive search or database serialization can easily be
the larger constraint.

## Measurement lessons

- **Use fresh databases and alternating order.** Runs that accumulate data or
  execute variants sequentially confound results; the 2024 pool experiment
  accumulated data within each pool-size phase.
- **Treat small differences as noise.** Repeated runs varied by roughly 10% or
  more because the generator shares host resources. Reproduce promising changes
  across multiple runs and median values.
- **Closed-loop benchmarks are not the official workload.** Local workers with
  no rate cap differ from Gatling/k6 arrival-rate and connection behavior, so
  rerun the official simulation when possible.
- **Record what was not tested.** Several experiments changed multiple settings
  together or skipped the official load test; RESULTS.md documents those limits,
  and raw JSON measurements keep follow-up comparisons honest.
- **Watch file descriptors and ephemeral ports.** Nginx worker connection
  limits, container `nofile` ulimits, and host source-port exhaustion can
  dominate failure rates before application code is the bottleneck.
- **Report both throughput and tail latency.** A change that raises throughput
  can still worsen p95/p99, as uvloop and client-keepalive experiments showed.

## Suggested order for future experiments

1. Establish the bottleneck with per-service CPU/memory and logs.
2. Reduce database work per request and match indexes to query patterns.
3. Fix proxy/OS connection limits, then benchmark event loop and Uvicorn
   settings with repeated fresh-volume runs.
4. Tune connection pools against the real concurrency and long-lived worker
   behavior.
5. Only then try maintenance/memory settings on sustained workloads, keeping
   FastAPI, PostgreSQL ACID guarantees, and schema integrity intact.
