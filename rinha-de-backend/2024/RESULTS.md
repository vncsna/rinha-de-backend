# 2024 · Local evaluation

## Insights

uvloop improved throughput at 8 workers in both workloads, with mixed results
at higher concurrency. All 36 runs passed balance checks. The image defaults
to uvloop and can be switched to asyncio for comparison.

Consolidating SQL reduced median run-level mean latency by about 10% and increased
throughput by 11.7% in the three-run local comparison. All six runs kept
balances consistent. The official Gatling scenario passed its checks, but
was not rerun for the consolidation experiment.

## Environment

Measurements use local Docker Compose stacks. Service limits and image
versions are recorded in `docker-compose.yml` and `Dockerfile`. The load
generator shares host resources with the stack.

## 2026-12-29 · Event loop experiment

Compared Uvicorn with asyncio and uvloop 0.21.0. Both used h11, a pool limit
of 6 per API instance, and the standard Compose resource limits. Each mode
ran three repetitions at 8, 16 and 32 workers against one or five accounts.
Each run lasted 15 seconds. Each mode and repetition started with a fresh
database and passed the smoke test. Mode order alternated between repetitions.

Values are median throughput / mean latency / p95 / p99 across three runs.
Throughput is in requests per second and latency is in milliseconds.

| Workers | Accounts | asyncio | uvloop |
| ---: | ---: | ---: | ---: |
| 8 | 1 | 430.8 / 18.6 / 72.1 / 80.9 | 494.5 / 16.2 / 61.7 / 72.7 |
| 8 | 5 | 444.4 / 18.0 / 75.7 / 79.6 | 484.3 / 16.5 / 71.8 / 78.0 |
| 16 | 1 | 502.0 / 31.8 / 88.2 / 97.6 | 451.1 / 35.3 / 88.5 / 108.5 |
| 16 | 5 | 586.5 / 27.3 / 85.6 / 93.0 | 592.6 / 27.0 / 85.6 / 93.3 |
| 32 | 1 | 541.6 / 59.0 / 170.5 / 197.5 | 550.6 / 58.0 / 177.0 / 229.1 |
| 32 | 5 | 546.3 / 58.5 / 178.5 / 203.1 | 620.0 / 51.3 / 175.2 / 209.0 |

All 36 runs had zero unexpected responses and consistent balances. uvloop
improved throughput by about 15% and 9% at 8 workers for one and five
accounts respectively. At 16 workers on one account it was slower, and at
32 workers its p99 was higher in both workloads. Results vary with load.
The closed-loop workload favors debits and includes overdraft rejections.
The generator shares host resources with the services, and the official
Gatling simulation was not rerun.

Raw data is in [uvloop.json](evaluation/measurements/uvloop.json). Reproduce
from the repository root with

```sh
python3 2024/evaluation/benchmark-loops.py --seconds 15 --repeats 3 \
  --output 2024/evaluation/measurements/uvloop.json
```

## 2026-12-29 · Connection pool experiment

Compared pool limits of 2, 4, 6, 10 and 12 connections per API instance.
Each configuration used two API instances and the standard Compose limits.
Each ran three repetitions of 15 seconds at 8, 16 and 32 workers, against
either one account or all five. The workload mixes statements, credits and
debits. Each pool size started with a fresh database and ran the smoke test
first. Scenario order was shuffled with a fixed seed within each pool size.

The table shows median throughput / p95 / p99 across three runs. Throughput
is in requests per second and latencies are in milliseconds.

| Workers | Accounts | Pool 2 | Pool 4 | Pool 6 | Pool 10 | Pool 12 |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 8 | 1 | 423.4 / 71.0 / 78.8 | 472.7 / 64.4 / 77.9 | 423.9 / 75.6 / 82.3 | 344.2 / 80.2 / 87.0 | 543.5 / 60.7 / 74.6 |
| 8 | 5 | 660.4 / 53.1 / 64.4 | 480.9 / 67.7 / 78.5 | 561.7 / 70.7 / 78.6 | 498.9 / 68.2 / 76.5 | 462.6 / 75.0 / 79.2 |
| 16 | 1 | 426.4 / 92.0 / 114.8 | 556.6 / 81.2 / 95.2 | 630.3 / 82.0 / 95.9 | 553.6 / 83.1 / 97.3 | 525.5 / 90.6 / 100.1 |
| 16 | 5 | 652.5 / 77.3 / 86.1 | 514.0 / 87.2 / 97.2 | 627.5 / 84.1 / 92.5 | 618.9 / 84.9 / 91.3 | 497.5 / 86.3 / 92.5 |
| 32 | 1 | 390.4 / 194.3 / 238.3 | 622.6 / 149.5 / 190.8 | 702.5 / 125.2 / 185.9 | 593.0 / 161.2 / 276.4 | 546.9 / 135.9 / 185.7 |
| 32 | 5 | 400.9 / 194.7 / 262.1 | 552.9 / 178.1 / 203.8 | 608.8 / 179.2 / 207.5 | 628.1 / 174.5 / 195.8 | 786.8 / 96.6 / 158.6 |

All 90 runs reported zero unexpected responses and consistent balances.
Pool 6 performed well with a single hot account at higher concurrency, while
pool 12 led the 32-worker, five-account scenario. Pool 2 performed well in
some lower-concurrency scenarios and degraded at 32 workers. There is no
consistent winner, so the default remains 6.

These are closed-loop measurements with shared host resources. Pool sizes
ran in fixed order, and data accumulated across scenarios within each pool
size. The workload favors debits, so overdraft rejections contribute to the
request mix. Repeat with balanced transactions and the official simulation
before choosing a production setting.

Raw data is in [pool-sizes.json](evaluation/measurements/pool-sizes.json).
Reproduce the matrix from the repository root with

```sh
python3 2024/evaluation/benchmark-pools.py --seconds 15 --repeats 3 \
  --output 2024/evaluation/measurements/pool-sizes.json
```

The script creates and removes its own Compose project and database volume.
Set `DB_POOL_SIZE` to override the default for a regular Compose run.

## 2026-12-29 · SQL consolidation experiment

The transaction endpoint now updates the balance and inserts the ledger entry
in one PostgreSQL statement. A rejected update produces no ledger entry. The
statement endpoint reads the balance and latest ten entries in one query,
using a single PostgreSQL snapshot.

Three runs per version used 8 workers for 15 seconds each, with no rate cap.
One quarter of requests read statements and the remainder submitted one-cent
credits and debits against account 1. Each version started with a fresh volume.
The isolated Compose project used port 24999 and the standard service limits.
The table reports the median of the three run-level metrics.

| Metric | Baseline | Consolidated | Change |
| --- | ---: | ---: | ---: |
| Throughput | 343.46 req/s | 383.53 req/s | +11.7% |
| Mean latency | 23.28 ms | 20.84 ms | −10.5% |
| p50 | 11.71 ms | 9.60 ms | −18.0% |
| p95 | 77.29 ms | 69.07 ms | −10.6% |
| p99 | 90.37 ms | 81.11 ms | −10.2% |

Both versions passed the concurrent smoke test. All six runs reported zero
unexpected responses and consistent final balances. Debit rejections at the
overdraft boundary were expected. Throughput varied across runs, and the
closed-loop generator shares host resources with the services. Both endpoints
changed together, so the results do not isolate their individual contributions.
The official Gatling simulation was not rerun for this experiment.

Raw measurements are in [evaluation/measurements](evaluation/measurements/)
as `sql-baseline-{1,2,3}.json` and `sql-consolidated-{1,2,3}.json`.

## 2026-12-29 · Concurrent banking baseline

Built the Compose stack with two FastAPI instances, Nginx and PostgreSQL.
The bounded workload used 8 concurrent workers for 15 seconds. One quarter
of requests read the statement and the rest submitted one-cent credits
and debits against account 1.

| Metric | Result |
| --- | ---: |
| Requests | 8,191 |
| Throughput | 544.97 req/s |
| Unexpected responses | 0 |
| Mean latency | 14.66 ms |
| p50 / p95 / p99 | 9.79 / 41.23 / 71.68 ms |
| Final balance consistent | Yes |

All 6,141 transaction requests succeeded. The final balance matched the
sum of successful credits and debits. This run did not reach the overdraft
boundary. It is a closed-loop local benchmark and does not replace the
official Gatling simulation.

Raw data: [local.json](evaluation/measurements/local.json).

## 2026-12-29 · Official Gatling run

Ran the supplied simulation against a fresh Compose stack with Gatling
3.9.5. The simulation included concurrent balance checks, validation,
credits, debits and statements.

| Metric | Result |
| --- | ---: |
| Requests | 61,503 |
| Failed checks | 0 |
| Throughput | 251.03 req/s |
| Mean latency | 29 ms |
| p50 / p95 / p99 | 7 / 140 / 301 ms |
| Duration | 245 s |

The concurrent balance and validation checks passed. The official
scenario controls the arrival rate, so its throughput is not directly
comparable with the closed-loop run above.

Raw data: [global stats](evaluation/measurements/official-global.json)
and [per-operation stats](evaluation/measurements/official-stats.json).
