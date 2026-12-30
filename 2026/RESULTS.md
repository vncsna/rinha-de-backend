# 2026 · Local evaluation

## Insights

Exhaustive vector search could not sustain the official k6 ramp.
The bounded local run achieved 25.98 requests/s and 85.53% correct approval
decisions. The supplied reference checksum mismatch remains unexplained.

Ported uvloop and Nginx connection settings from earlier editions. A local
two-worker comparison favored uvloop, though exhaustive search still dominates
request cost and the official k6 scenario was not rerun.

## Environment

Measurements use local Docker Compose stacks. Service limits and image
versions are recorded in `docker-compose.yml` and `Dockerfile`. The load
generator shares host resources with the stack.

## 2026-12-29 · Ported runtime and Nginx settings

Ported the applicable 2023/2024 settings: installed `uvloop 0.21.0` with
`UVICORN_LOOP=uvloop` by default, made API/Nginx CPU limits configurable with
`API_CPU_LIMIT`/`NGINX_CPU_LIMIT`, and raised Nginx connection capacity with
`worker_rlimit_nofile 32768`, nofile limits of 16384/32768,
`worker_connections 16384` and upstream `keepalive 32`. Database and SQL
settings from those editions do not apply to this edition.

Three repetitions per event loop used fresh stacks and the smoke test. The
bounded local benchmark used 2 workers for 10 seconds. Medians are throughput /
mean / p95 / p99.

| Event loop | Throughput | Mean | p95 | p99 |
| --- | ---: | ---: | ---: | ---: |
| asyncio | 23.41 req/s | 85.28 ms | 175.38 ms | 193.17 ms |
| uvloop | 25.48 req/s | 78.23 ms | 160.98 ms | 166.58 ms |

All six runs reported zero unexpected responses and passed the smoke test. One
asyncio repetition fell to 14.96 req/s under shared-host load, so the difference
is noisy. Local throughput is similar to the 25.98 req/s exhaustive-search
baseline sample and remains scoring-bound. The official k6 scenario was not
rerun because k6 is unavailable in this environment.

Raw data: [uvloop.json](evaluation/measurements/uvloop.json). Reproduce from the
edition directory with a fresh stack and the smoke test before each run:

```sh
UVICORN_LOOP=uvloop python3 evaluation/benchmark.py --workers 2 --seconds 10 \
  --output /tmp/run.json
```

## 2026-12-29 · Exhaustive search baseline

The image build initially failed because the specification describes
three million references while the supplied archive contains one million.
Preprocessing now counts the archive and builds arrays of the actual size.

The API scans the reference vectors in chunks using NumPy. A bounded
2-worker run sampled the labeled evaluation set in a reproducible
shuffled order for 30 seconds.

| Metric | Result |
| --- | ---: |
| Requests | 781 |
| Throughput | 25.98 req/s |
| Unexpected HTTP responses | 0 |
| Mean latency | 76.94 ms |
| p50 / p95 / p99 | 64.35 / 159.35 / 167.04 ms |
| Correct approval decisions | 668 / 781 (85.53%) |
| False positives / false negatives | 54 / 59 |
| Exact score matches | 588 / 781 |

The evaluation dataset's recorded reference checksum does not match the
SHA-256 of either the supplied compressed archive or its decompressed
contents. The reason for the mismatch is unconfirmed.

## 2026-12-29 · Official k6 scenario

The official ramp reached a target of 1,200 iterations/s over 120 seconds.
The exhaustive implementation could not sustain that load.

| Metric | Result |
| --- | ---: |
| Completed HTTP requests | 14,094 |
| HTTP errors | 13,823 |
| Dropped iterations | 57,964 |
| p99 | 2,002.05 ms |
| Scoring failure rate | 98.32% |
| Official script score | -6,000 |

Only 271 requests returned a score. Of those, 20 were false positives
and 14 false negatives. The script applied both score cutoffs. This run
is a baseline for demonstrating the need for a faster search method.

Raw data: [local.json](evaluation/measurements/local.json),
[official scoring](evaluation/measurements/official-scoring.json) and
[k6 summary](evaluation/measurements/official-k6-summary.json).
