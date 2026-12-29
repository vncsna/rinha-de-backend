# 2024 · Local evaluation

## Environment

Measurements use local Docker Compose stacks. Service limits and image
versions are recorded in `docker-compose.yml` and `Dockerfile`. The load
generator shares host resources with the stack.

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

## Reproduce

Start a fresh stack, then run from the repository root

```sh
python3 2024/evaluation/benchmark.py --port 9999 --workers 8 --seconds 15 \
  --output 2024/evaluation/measurements/local.json
```

The benchmark modifies account 1. The recorded run used an isolated
Compose project mapped to port 19999.
