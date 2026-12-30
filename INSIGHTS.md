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

### Cross-edition baseline

1. Establish the bottleneck with per-service CPU/memory, queue depth/age,
   PostgreSQL statistics, and logs before changing knobs.
2. Fix proxy/OS connection limits and connection-pool starvation, then benchmark
   event loop and Uvicorn settings with repeated fresh-volume runs.
3. Reduce work per request, add indexes only for measured query patterns, and
   rerun the official workload where possible.
4. Keep FastAPI, PostgreSQL ACID guarantees, durability, and schema integrity
   intact; do not trade away integrity or replace the framework under test.

### 2025 · Payment processing experiments

The 2025 local benchmark was rate-capped and did not establish maximum
capacity. The queue worker architecture also has more headroom than the current
single-row loop exploits. Candidate experiments, in order:

1. **Measure queue versus HTTP capacity.** Run the local benchmark without the
   10 req/s per-worker cap, then measure HTTP enqueue latency, summary latency,
   queue depth, rows waiting, drain time, and end-to-end payment age. Compare
   with the official k6 run when k6 is available.
2. **Fix worker pool starvation.** Each API currently runs four worker tasks
   that acquire a pooled connection, open a transaction, run
   `SELECT ... FOR UPDATE SKIP LOCKED`, and hold that connection and row lock
   while awaiting external processor HTTP calls. With a pool of six, workers
   can leave only two connections for request handlers and summary queries.
   Test separate pools for workers and HTTP requests, or reduce worker count,
   before changing CPU limits.
3. **Claim, commit, then call the processor.** Instead of holding a PostgreSQL
   transaction across external HTTP calls, add a durable claim/lease state
   (for example `claimed_at` plus `pending_processor`), commit the claim, make
   the HTTP call, then update the result in a short transaction. Include stale
   claim recovery and retry deadlines; preserve PostgreSQL durability and do
   not lose the existing processor-status check. This should reduce lock and
   connection time while keeping external latency out of database transactions.
4. **Batch claims and outcomes.** Claim multiple eligible rows with
   `LIMIT N FOR UPDATE SKIP LOCKED`, send to the processor with bounded
   concurrency using the existing `httpx` client limits, and write outcomes
   with one batched `UPDATE ... FROM (VALUES ...)`. Handle partial failures,
   fallback, and ambiguous network failures per row; test idempotency before
   increasing batch size.
5. **Tune the queue and summary indexes from query plans.** The current partial
   indexes on `(next_attempt) WHERE processor IS NULL` and
   `(requested_at) WHERE processor IS NOT NULL` match the main predicates.
   Test covering variants (`INCLUDE` columns) only if `EXPLAIN (ANALYZE,
   BUFFERS)` shows index-only scans are not already used; weigh write cost on
   processor completion. Tune `DB_POOL_SIZE`, worker count, and processor
   client limits together to avoid oversubscribing the processor or database.
6. **Stress failure and recovery paths.** Exercise processor timeout, default
   failure and fallback, duplicate submissions, retry backoff, stale claims,
   and a worker crash between processor success and database update. The
   README already notes crash recovery and processor idempotency need testing;
   throughput wins are not meaningful if the queue can double-process or lose
   payments under the same load.
7. **Only then tune FastAPI/Pydantic and Nginx.** If profiling shows the
   enqueue or summary endpoint CPU-bound, test response serialization and
   request validation costs while preserving the exact API and validation
   semantics. For high-connection official runs, verify Nginx nofile/keepalive
   behavior and whether client keepalive is causing premature closes.

### 2026 · Vector search experiments

The current implementation is an exact exhaustive NumPy scan and is far below
the official ramp. Preprocessing and index construction should happen during
the Docker build or fresh-volume initialization; the reference files never
change at runtime. Candidate experiments, in order:

1. **Optimize the exact NumPy kernel first.** Keep references as a contiguous
   `float32` or `int16` array, precompute squared norms, and use
   `‖a−b‖² = ‖a‖² + ‖b‖² − 2a·b` with BLAS-backed matrix-vector or batched
   matrix-matrix products. Remove the per-request `int16 → float64` chunk
   casts and temporary delta allocations, reuse buffers, and set
   `OPENBLAS_NUM_THREADS=1` (or match the container CPU quota) to avoid
   oversubscription inside `0.43 CPU` containers. Benchmark batching concurrent
   requests against p99 latency cost. This preserves exact k=5 results.
2. **Try an exact spatial index.** Build a VP-tree, ball tree, or k-d tree
   offline and verify it returns the same five labels as brute force. Test its
   worst-case p99 and memory use on the local labeled payload sample; exact
   pruning can help, but 14 dimensions may limit its speedup.
3. **Use ANN with exact or high-precision reranking for peak load.** Build an
   IVF (k-means) or HNSW index offline, optionally with scalar/int8 quantization
   for the coarse pass, then rerank a small candidate set with exact distances.
   Measure recall@5, FP/FN/HTTP error counts, the official scoring formula, and
   p99 latency together; the expected labels use exact k=5 Euclidean search.
   Tune `probes`/`ef_search` so detection loss stays acceptable instead of
   maximizing raw requests/s.
4. **Exploit the 14-dimensional structure.** Several dimensions are discrete or
   bounded (hour, weekday, binary flags, MCC risk, clamped values, and `-1`
   sentinels for missing history). Test dimension-aware bucketing or
   branch-and-bound pruning while verifying exactness; also test vectorized
   C/C++/Rust or Numba kernels and SIMD-friendly integer distance kernels if
   Python/NumPy overhead remains.
5. **Control index memory and sharing.** Two API processes currently each load
   and scan the arrays. With 1 CPU and 350MB total, compare compact
   quantized/memory-mapped indexes against duplicating an HNSW graph in both
   containers. If duplicated indexes exceed the memory budget, test a shared
   read-only index/service, keeping the load balancer free of business logic.
6. **Prototype pgvector as a controlled PostgreSQL experiment.** Use a public
   `pgvector/pgvector` image, `vector(14)` or `halfvec(14)`, a
   `references` table with labels, and an offline-built HNSW or IVFFlat index.
   Query with `ORDER BY embedding <-> $1::vector LIMIT 5`, tune
   `hnsw.ef_search`/`ivfflat.probes`, and pool asyncpg connections from
   FastAPI. Measure memory/CPU under the total 350MB/1 CPU budget, recall
   against exact brute force, and p99 including the API-to-PostgreSQL round
   trip. This is a valid shared-index PostgreSQL design, but 1M–3M vectors plus
   index and database memory may be tight; treat it as a measured tradeoff,
   not an assumed win. Keep PostgreSQL ACID/durability guarantees intact.
7. **Measure more than throughput.** Record index build time, index size,
   resident memory, per-service CPU, recall@5, exact score/approval agreement,
   FP/FN/error breakdown, and p99. Note the supplied archive contains
   1,000,000 vectors while the specification mentions 3,000,000, so verify
   scaling behavior and do not use evaluation payloads as reference data. Rerun
   the official k6 ramp when k6 is available; local bounded runs cannot predict
   the arrival-rate and failure behavior at 1,200 iterations/s.
