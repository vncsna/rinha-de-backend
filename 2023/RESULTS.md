# FastAPI + PostgreSQL performance changelog

## Insights

The strongest observed gain in persisted people came from disabling Nginx
client keepalive. Two full runs reached 46,041–46,593 records, with higher
tail latency. Indexed search greatly improved the missing-term workload.
CPU allocation and connection diagnostics showed substantial run-to-run
variation, so the local results do not establish a universal optimum.

## Environment

Measurements use local Docker Compose stacks. Service limits and image
versions are recorded in `docker-compose.yml` and `Dockerfile`. The load
generator shares host resources with the stack.

## 2026-12-29 · Baseline

Ran the original Gatling simulation against the initial Compose stack.
The smoke test inserted one record before the run.

| Metric | Baseline |
| --- | ---: |
| Persisted people | 14,692 |
| Requests | 82,375 |
| Failed checks | 47,578 (57.8%) |
| Mean latency | 18,676 ms |
| p95 latency | 60,000 ms |
| p99 latency | 60,001 ms |
| Duration including drain | 251 s |

Nginx logged file-descriptor exhaustion. PostgreSQL was near its CPU limit
in a mid-run sample. A no-match search scanned all 14,692 rows in 24.5 ms
in a single warm-cache query. See [baseline notes](evaluation/BASELINE.md).

## 2026-12-29 · Nginx connection limits

**Change** Raised the container and worker open-file limits to 16,384
and increased `worker_connections` to 8,192.

**Observed effect** The full rerun logged no file-descriptor exhaustion.
Failed checks fell from 57.8% to 10.1% across the combined changes below.
The Nginx change was not benchmarked in isolation.

## 2026-12-29 · Indexed substring search

**Change** Added a `pg_trgm` GIN index over case-folded search fields.
Queries verify matches within individual fields. Terms shorter than three
characters still use a scan. The scan comparison below used a temporary
benchmark switch, which has since been removed.

**Observed effect** In the controlled search experiment, throughput rose
from 11.77 to 799.99 requests/s.

| Search mode | Mean latency | p95 | p99 |
| --- | ---: | ---: | ---: |
| Scan | 1,982.45 ms | 3,801.66 ms | 4,294.50 ms |
| Trigram index | 29.97 ms | 89.01 ms | 146.37 ms |

A separate no-match query used a bitmap index scan and took 1.70 ms.
The experiment used 24 concurrent connections, about 12 seconds per mode,
20,000 seeded people, and a mix of 80% missing terms and 20% `python`.
Common and short terms may behave differently.

## 2026-12-29 · Duplicate inserts

**Change** Replaced the duplicate-key exception path with
`ON CONFLICT DO NOTHING`, returning 422 when no row was inserted.

**Observed effect** PostgreSQL no longer logs a duplicate constraint error
for this path. The smoke tests passed. The performance impact was not
measured separately.

## 2026-12-29 · Connection pools

**Change** Exposed `DB_POOL_SIZE` and tested 2, 4 and 8 connections per
API instance under mixed traffic.

**Observed effect** Eight connections had the highest throughput in this
single trial. Four had lower search p99 latency. The default remains eight.

| Pool size | Requests/s | Search p95 | Search p99 |
| --- | ---: | ---: | ---: |
| 2 | 302.98 | 175.94 ms | 203.73 ms |
| 4 | 318.25 | 189.15 ms | 203.60 ms |
| 8 | 351.61 | 189.17 ms | 374.14 ms |

Mixed traffic was roughly 50% search, 25% creates and 25% ID lookups.
All responses had expected statuses. Sequential runs added records and
each phase lasted about 12 seconds, so repeat in alternating order before
making a production choice. Raw summaries are in
[measurements](evaluation/measurements/).

## 2026-12-29 · Full Gatling rerun

The fresh-database rerun included all changes above. Each full run began
with one smoke-test record. Expected 400 and 422 responses count as passed
Gatling checks.

| Metric | Baseline | Updated |
| --- | ---: | ---: |
| Persisted people | 14,692 | 39,086 |
| Requests | 82,375 | 107,491 |
| Failed checks | 47,578 (57.8%) | 10,888 (10.1%) |
| Mean latency | 18,676 ms | 148 ms |
| p50 latency | 2,565 ms | 17 ms |
| p95 latency | 60,000 ms | 891 ms |
| p99 latency | 60,001 ms | 1,489 ms |
| Duration including drain | 251 s | 205 s |

All remaining failures were premature closes. Their cause is unconfirmed.
The combined run cannot attribute the improvement to any single change.
The full HTML report is in
`evaluation/reports/rinhabackendsimulation-20261229175605620/index.html`.
Generated reports are ignored by Git.

## 2026-12-29 · Connection limits and CPU allocation

**Change** Captured API logs during a full control run. Both API instances
reported `Too many open files`, and Nginx reported exhausted connection
slots. Raised the API nofile limits to 16,384, Nginx nofile to 32,768 and
worker connections to 16,384. Set Nginx's idle keepalive timeout to 5 seconds.

**Observed effect** The first full comparison after these changes logged
zero API open-file errors. Nginx still reported connection-slot exhaustion
in the 0.90 CPU run. Raising the Gatling container's nofile limit to 16,384
also left premature closes in the 0.75 run. The remaining closes have no
confirmed single cause.

## 2026-12-29 · PostgreSQL CPU comparison

**Change** Made API and database CPU limits configurable with
`API_CPU_LIMIT` and `DB_CPU_LIMIT`. Tested 0.75 CPU for PostgreSQL and
0.30 per API against 0.90 for PostgreSQL and 0.225 per API. Nginx retained
0.15 CPU in both cases.

**Observed effect** The full original simulation produced these results with
the increased connection limits and Gatling nofile set to 16,384.

| Metric | DB 0.75 | DB 0.90 |
| --- | ---: | ---: |
| Persisted people | 39,339 | 32,364 |
| Requests | 107,746 | 100,725 |
| Failed checks | 10,500 (9.7%) | 23,536 (23.4%) |
| Mean latency | 216 ms | 7,186 ms |
| p99 latency | 2,143 ms | 52,959 ms |

The 0.90 run logged 21,668 Nginx connection-slot warnings. The 0.75 run
logged none. We kept the 0.75 default. Each allocation ran once, so this
does not establish a stable CPU optimum.

A diagnostic 0.90 run with Gatling's shared connections persisted 38,225
people and failed 13.4% of checks. It still logged connection-slot warnings.
The original simulation remains unchanged. Shared connections change the
client workload, so that run is not an official-workload comparison.

## 2026-12-29 · Investigating premature closes

**Change** Added a local diagnostic runner that tags requests with the
Gatling user ID, logs Nginx access records, samples Linux TCP socket counts,
and captures TCP listen counters. The runner leaves the original simulation
unchanged. Diagnostic logging adds overhead.

**Observed effect** In the default diagnostic run, all 13,723 premature
closes lacked a matching Nginx access record. The host reached 28,230 distinct
source ports targeting port 9999, close to the 28,232 ports in its
`32768–60999` ephemeral range. Host and Nginx listen-drop and overflow
counters did not increase. This points to local connection pressure before
Nginx completed the requests. It does not prove the cause of every close.

| Diagnostic run | Default connections | Shared connections |
| --- | ---: | ---: |
| Persisted people | 37,127 | 41,003 |
| Premature closes | 13,723 | 7,995 |
| Peak distinct source ports | 28,230 | 11,672 |

Shared connections reduced port pressure and closes in this trial. The
shared run still logged Nginx connection-slot warnings. It changes the
client workload, so keep the original simulation for competition comparisons.

A separate trial raised the Nginx listen backlog to 4,096. It recorded zero
listen overflows or drops and 18,269 premature closes. The backlog increase
showed no benefit in this trial and was not adopted.

Gatling describes a premature close as a socket closing before the response
finishes. Its [maintainer discussion](https://community.gatling.io/t/why-j-i-ioexception-premature-close-error/8599)
explains the error, and the [HTTP protocol reference](https://docs.gatling.io/reference/script/protocols/http/protocol/)
describes shared connection pools.

## 2026-12-29 · Server-side keepalive

**Change** Set Nginx's downstream `keepalive_timeout` to `0s`, which closes
the client connection after each response. The Nginx-to-API upstream
keepalive pool remains enabled. The original Gatling simulation and its
connection settings stayed unchanged.

**Observed effect** Two full runs with the new setting had substantially
fewer premature closes and more persisted people. Response latency rose
considerably.

| Nginx client keepalive | Persisted people | Premature closes | p99 latency |
| --- | ---: | ---: | ---: |
| 5 s | 39,339 | 10,500 | 2,143 ms |
| 1 s | 39,154 | 10,838 | 3,163 ms |
| 0 s, first run | 46,593 | 11 | 19,126 ms |
| 0 s, repeat | 46,041 | 958 | 21,917 ms |

The 0 s runs failed 0.01% and 0.84% of checks respectively. Both had zero
logged API open-file errors and Nginx connection-slot warnings. These local
runs support the server-side change for this competition workload. They
also show substantial latency and run-to-run variation. Disabling
keepalive increases connection churn, so evaluate the tradeoff for other
traffic patterns.

## 2026-12-29 · GIN index tuning

**Change tested** Compared the default GIN settings with
`fastupdate=off` and `fastupdate=on, gin_pending_list_limit=16384`
(16 MB). Each run used a fresh database, the original Gatling simulation,
0.75 PostgreSQL CPU and the current server settings. Repeated default and
off in reverse order.

**Observed effect** The first off run had much lower p99 latency, with
essentially the same persisted count. The repeat favored the default.
We kept the default index settings.

| Run | GIN setting | Persisted people | Failed checks | p99 |
| --- | --- | ---: | ---: | ---: |
| 1 | Default | 46,576 | 0 / 114,991 | 14,561 ms |
| 1 | Fast update off | 46,581 | 0 / 115,002 | 1,571 ms |
| 1 | Pending list 16 MB | 22,150 | 40,944 / 89,919 | 60,000 ms |
| 2 | Fast update off | 38,912 | 14,473 / 107,108 | 46,775 ms |
| 2 | Default | 44,577 | 3,547 / 112,991 | 29,879 ms |

The 16 MB run also logged Nginx connection-slot exhaustion. It ran once,
so the results cannot attribute its slowdown solely to the index setting.
With fast update off, the final pending list was empty in both runs.
The default runs ended with 107 and 228 pending pages. These are snapshots
at the end of the run, and cleanup can change them over time.

The [raw summaries](evaluation/measurements/gin-tuning.json) include index
sizes and pending-list counts. The [PostgreSQL GIN guide](https://www.postgresql.org/docs/16/gin-tips.html)
describes the pending-list tradeoff.

**Reproduce** From `2023/` with Docker and port 9999 free

```sh
./evaluation/run-gin-experiment.sh
GIN_VARIANTS="fastupdate-off default" ./evaluation/run-gin-experiment.sh
```

The runner changes index settings only in disposable benchmark databases.
Full reports are ignored under `evaluation/reports/gin-*/`.

## 2026-12-29 · Event loop experiment

**Change tested** Installed uvloop 0.21.0 and made Uvicorn's loop
configurable with `UVICORN_LOOP`. Compared `asyncio` and `uvloop` using an
isolated Compose project, fresh database, 0.75 PostgreSQL CPU, 0.30 API CPU
and pool size 8. Each mode ran three repetitions alternating order, with
three shuffled 12-second mixed scenarios at 8, 16 and 32 workers. The smoke
test passed against every stack.

The bounded benchmark targets `api1` directly. Nginx's client
`keepalive_timeout 0s` closes persistent client connections, so including it
would confound the event-loop comparison. A separate full Gatling comparison
follows below.

**Observed effect** `uvloop` had lower median throughput at 8 and 16 workers
and higher throughput at 32 workers. Latency followed the same pattern. Both
modes returned expected statuses with no unexpected responses. Results vary
with load and the load generator shares host resources, so this does not
establish a universal optimum.

| Workers | Loop | Requests/s | Mean | Search p95 | Search p99 | Create p95 | Create p99 |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 8 | asyncio | 405.7 | 19.7 ms | 87.2 ms | 91.7 ms | 79.2 ms | 86.3 ms |
| 8 | uvloop | 368.0 | 21.7 ms | 88.5 ms | 93.5 ms | 81.8 ms | 88.4 ms |
| 16 | asyncio | 399.1 | 40.1 ms | 97.4 ms | 104.7 ms | 92.5 ms | 101.9 ms |
| 16 | uvloop | 375.7 | 42.5 ms | 97.8 ms | 105.4 ms | 94.3 ms | 100.0 ms |
| 32 | asyncio | 545.7 | 58.6 ms | 109.8 ms | 198.1 ms | 113.0 ms | 212.9 ms |
| 32 | uvloop | 591.9 | 53.9 ms | 111.1 ms | 197.0 ms | 110.3 ms | 201.0 ms |

Values are medians across three repetitions. Mean latency is weighted across
request kinds; p95 and p99 are shown for search and create separately. Raw
runs are in [uvloop.json](evaluation/measurements/uvloop.json).

**Reproduce** From `2023/` with Docker and port 9999 free

```sh
python3 evaluation/benchmark-loops.py --seconds 12 --repeats 3 \
  --output evaluation/measurements/uvloop.json
```

The runner creates and removes disposable Compose projects and databases per
mode. Set `UVICORN_LOOP=asyncio` to run the main stack with the standard loop.

### Full Gatling comparison

**Change tested** Ran the unchanged original Gatling simulation with
`UVICORN_LOOP` alternating as `asyncio, uvloop, uvloop, asyncio` and then
`uvloop, asyncio`. Each run used a fresh database, 0.75 PostgreSQL CPU,
0.30 API CPU, pool size 8, current Nginx settings, and a smoke-test record
before load. No other change differed between runs.

**Observed effect** One uvloop run logged 1,932 Nginx connection-slot
warnings and failed 3,698 checks. The other five runs logged zero Nginx
connection-slot warnings and zero API open-file errors. Among the clean
runs, persisted people (46,569–46,581) and request counts
(114,973–114,999) were effectively identical. Latency varied widely for both
loops, overlapping across runs. The official simulation showed no clear
throughput or tail-latency advantage for uvloop.

| Run | Loop | Persisted | Requests | Failed | Mean | p50 | p95 | p99 | Nginx warnings |
| ---: | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 1 | asyncio | 46,569 | 114,973 | 0 | 88 ms | 22 ms | 445 ms | 744 ms | 0 |
| 2 | uvloop | 44,730 | 113,109 | 3,698 | 2,975 ms | 65 ms | 19,168 ms | 39,061 ms | 1,932 |
| 3 | uvloop | 46,575 | 114,986 | 0 | 176 ms | 16 ms | 912 ms | 1,789 ms | 0 |
| 4 | asyncio | 46,577 | 114,991 | 0 | 1,619 ms | 24 ms | 13,148 ms | 14,329 ms | 0 |
| 5 | uvloop | 46,577 | 114,991 | 0 | 358 ms | 4 ms | 2,229 ms | 5,192 ms | 0 |
| 6 | asyncio | 46,581 | 114,999 | 0 | 554 ms | 7 ms | 4,633 ms | 5,343 ms | 0 |

**Decision** We kept `uvloop` as the default and left `asyncio` selectable
with `UVICORN_LOOP=asyncio`. The full simulation showed near-equivalent
results, while the bounded benchmark favored uvloop at higher concurrency.
Raw summaries are in
[loop-gatling.json](evaluation/measurements/loop-gatling.json).

**Reproduce** From `2023/` with Docker and port 9999 free

```sh
./evaluation/run-loop-experiment.sh
LOOP_VARIANTS="uvloop asyncio" ./evaluation/run-loop-experiment.sh
```

The runner uses disposable Compose projects and databases for each run.
