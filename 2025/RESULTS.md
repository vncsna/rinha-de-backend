# 2025 · Local evaluation

## Environment

Measurements use local Docker Compose stacks. Service limits and image
versions are recorded in `docker-compose.yml` and `Dockerfile`. The load
generator shares host resources with the stack.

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

## Reproduce

Start both processors and the backend as described in [README](README.md).
From the repository root

```sh
python3 2025/evaluation/benchmark.py --port 9999 --workers 8 --rate 10 --seconds 15 \
  --output 2025/evaluation/measurements/local.json
```

The recorded run used an isolated Compose project mapped to port 19999.
The official scenario can also be run as described in the README.
