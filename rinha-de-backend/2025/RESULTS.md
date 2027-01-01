# 2025 · Local evaluation

## Insights

The local payment workload reconciled successfully, including fallback
when the default processor failed. The official k6 scenario reported one
HTTP failure and no consistency errors. The local throughput figure was
rate-capped and does not establish maximum capacity.

Ported runtime and Nginx settings from earlier editions improved uncapped
local medians at 8 workers and slightly at 16 workers. Event-loop results
were mixed at higher concurrency. The official k6 scenario was not rerun.

## Environment

Measurements use local Docker Compose stacks. Service limits and image
versions are recorded in `docker-compose.yml` and `Dockerfile`. The load
generator shares host resources with the stack.

## 2026-12-29 · Ported runtime and Nginx settings

Ported applicable 2023/2024 settings while keeping FastAPI and PostgreSQL
guarantees intact. Installed `uvloop 0.21.0` with `UVICORN_LOOP=uvloop` by
default, exposed `DB_POOL_SIZE` (default 6), raised `max_connections` from 20
to 30, and made API, Nginx and database CPU limits configurable with
`API_CPU_LIMIT`, `NGINX_CPU_LIMIT` and `DB_CPU_LIMIT`. Nginx now has
`worker_rlimit_nofile 32768`, API/Nginx nofile limits of 16384/32768,
`worker_connections 16384` and upstream `keepalive 32`. The 2023 client
`keepalive_timeout 0s` setting was not copied because there was no
premature-close evidence for this workload and it raises latency.

Three repetitions per configuration used fresh volumes and the smoke test.
The uncapped local benchmark used 10-second runs at 8 and 16 workers against
the running payment processors. Values are median throughput / mean / p95 / p99.

| Workers | Baseline | Optimized (uvloop) | Throughput change |
| ---: | ---: | ---: | ---: |
| 8 | 386.86 / 20.65 / 73.63 / 78.81 ms | 429.35 / 18.56 / 72.01 / 76.21 ms | +11.0% |
| 16 | 520.37 / 30.64 / 75.70 / 85.89 ms | 537.81 / 29.71 / 78.47 / 87.05 ms | +3.3% |

All 18 runs reported zero unexpected responses and accepted and processed
counts matched; the smoke test passed for each stack before benchmarking.
Within the optimized stack,
uvloop versus asyncio over three fresh-volume runs gave 429.35 vs 407.04 req/s
at 8 workers (+5.5%) and 537.81 vs 568.69 req/s at 16 workers (−5.4%). Latency
and throughput varied with load and the generator shares host resources. The
official k6 scenario was not rerun because k6 is unavailable in this environment.

Raw data: [baseline-uncapped.json](evaluation/measurements/baseline-uncapped.json)
and [uvloop.json](evaluation/measurements/uvloop.json). Reproduce from the
edition directory with the official processors running and a fresh stack:

```sh
UVICORN_LOOP=uvloop DB_POOL_SIZE=6 python3 evaluation/benchmark.py \
  --workers 8 --seconds 10 --output /tmp/run.json
```

## 2026-12-29 · Payment queue baseline

Built the Compose stack and started both official payment processors.
The local workload used 8 workers, capped at 10 requests/s per worker
for 15 seconds. Four of every five requests submitted a payment.

| Metric | Result |
| --- | ---: |
| Requests | 1,172 |
| Throughput | 77.21 req/s |
| Unexpected responses | 0 |
| Mean latency | 11.79 ms |
| p50 / p95 / p99 | 7.19 / 14.75 / 24.19 ms |
| Accepted / processed | 932 / 932 |
| Drain time after requests ended | 0.508 s |

The rate cap limits this run to roughly 80 req/s. It does not establish
maximum throughput. HTTP latency measures enqueue or summary time, and
excludes background processing.

## 2026-12-29 · Fallback and reconciliation

Temporarily made the isolated default processor fail and submitted
20 payments. All 20 completed on fallback, with none added to default.
The backend and processor summaries matched in both count and amount
for both processors. The default processor was restored afterward.

Raw data: [local.json](evaluation/measurements/local.json) and
[fallback.json](evaluation/measurements/fallback.json).

## 2026-12-29 · Official k6 scenario

Ran the supplied 60-second k6 scenario against a fresh stack and both
official processors. Only the test's hostnames were adapted for the
isolated Docker network.

| Metric | Result |
| --- | ---: |
| HTTP requests | 15,028 |
| HTTP failures | 1 |
| HTTP p99 | 87.57 ms |
| Successful payment submissions | 14,978 |
| Failed payment submissions | 0 |
| Reported consistency errors | 0 |

After the queue drained, the backend and processors agreed on
14,292 default payments and 686 fallback payments, including amounts.
The final k6 summary sampled processor totals before all payments had
drained, so the settled snapshot is the reconciliation result.

Raw data: [k6 summary](evaluation/measurements/official-k6-summary.json)
and [settled totals](evaluation/measurements/official-settled.json).
