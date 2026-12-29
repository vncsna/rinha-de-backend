# FastAPI + PostgreSQL performance changelog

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

**Reproduce** From `2023/` with port 9999 free and Docker available

```sh
./evaluation/run-full-comparison.sh
ALLOCATIONS=90 GATLING_SHARE_CONNECTIONS=1 ./evaluation/run-full-comparison.sh
```

The runner creates and removes its own disposable Compose project and
database volume. Reports and service logs are written under
`evaluation/reports/full-comparison-*/` and ignored by Git.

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

**Reproduce** From `2023/` on Linux with Docker and port 9999 free

```sh
./evaluation/run-close-diagnostic.sh
GATLING_SHARE_CONNECTIONS=1 ./evaluation/run-close-diagnostic.sh
NGINX_BACKLOG=4096 ./evaluation/run-close-diagnostic.sh
python3 evaluation/analyze-close-diagnostic.py evaluation/reports/close-diagnostic-<run-id>
```

Each run uses and removes a disposable Compose project. Logs and socket
samples remain under the ignored `evaluation/reports/close-diagnostic-*/`
directories. Repeat trials before treating the measurements as a stable
capacity estimate.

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

**Reproduce** From `2023/` with Docker and port 9999 free

```sh
./evaluation/run-keepalive-experiment.sh
```

Set `KEEPALIVE_VALUES="0"` to run only the current setting. The runner
uses a disposable Compose project and records reports under
`evaluation/reports/server-keepalive-*/`.

## Reproducing the experiments

Existing databases need the index migration before starting the updated
API. From `2023/`, using the database's Compose project

```sh
docker compose exec -T db psql -v ON_ERROR_STOP=1 -U rinha -d rinha < migrations/002-search-index.sql
```

New volumes initialize the index automatically. To run the controlled
experiments on an isolated stack, use a free port 9999

```sh
docker compose -p rinha2023-experiments up --build -d
docker compose -p rinha2023-experiments exec -T db \
  psql -v ON_ERROR_STOP=1 -U rinha -d rinha < evaluation/seed.sql
docker compose -p rinha2023-experiments exec -T db \
  psql -U rinha -d rinha -c 'ANALYZE pessoas'
./evaluation/run-experiments.sh
docker compose -p rinha2023-experiments stop
```

The script runs indexed search and pool-size tests. The historical scan
measurement remains in the changelog. The script recreates API and Nginx
containers between phases and writes
JSON summaries to `evaluation/reports/`. Stopping preserves the database
volume. These local measurements share host resources with the load
generator and are not directly comparable to the competition's EC2 results.
