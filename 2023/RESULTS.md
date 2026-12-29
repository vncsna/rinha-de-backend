# FastAPI + PostgreSQL results

## Local baseline

The original Gatling run used the unmodified application and Compose limits.
See [baseline details](evaluation/BASELINE.md).

| Metric | Original Gatling |
| --- | ---: |
| Requests | 82,375 |
| Failed checks | 47,578 (57.8%) |
| Persisted people | 14,692 |
| Mean latency | 18,676 ms |
| p99 latency | 60,001 ms |

Nginx reported file descriptor exhaustion. Expected 400 and 422 responses
count as passed Gatling checks, so passed checks do not equal successful
inserts.

## Changes

- Raised the Nginx worker and container open-file limits to 16,384 and
  increased worker connections to 8,192.
- Added a PostgreSQL `pg_trgm` GIN index over the case-folded search fields.
  The query verifies each field separately to preserve substring semantics.
  Terms shorter than three characters use the original scan.
- Used `ON CONFLICT DO NOTHING` for duplicate nicknames, avoiding duplicate
  constraint errors in PostgreSQL logs.
- Made pool size and indexed search configurable via `DB_POOL_SIZE` and
  `SEARCH_INDEX_ENABLED`.

Existing databases need `search-index.sql` applied once before starting the
updated API. From `2023/`, using the same Compose project as the database

```sh
docker compose exec -T db psql -v ON_ERROR_STOP=1 -U rinha -d rinha < search-index.sql
```

New volumes initialize the index automatically.

## Full Gatling rerun

The original simulation ran against a fresh database with the changes above.
The smoke test inserted one record before each full run.

| Metric | Original | Updated |
| --- | ---: | ---: |
| Requests | 82,375 | 107,491 |
| Failed checks | 47,578 (57.8%) | 10,888 (10.1%) |
| Persisted people | 14,692 | 39,086 |
| Mean latency | 18,676 ms | 148 ms |
| p50 latency | 2,565 ms | 17 ms |
| p95 latency | 60,000 ms | 891 ms |
| p99 latency | 60,001 ms | 1,489 ms |
| Run duration including drain | 251 s | 205 s |

All 10,888 remaining failures were reported as premature closes by Gatling.
The updated Nginx logs showed no file-descriptor exhaustion. The cause of
these remaining closes is unconfirmed. Investigate client connection reuse,
Nginx keepalive behavior and host limits in a separate run. The initial
Nginx connection-refused messages came from startup before the APIs were ready.

The full updated HTML report is in
`evaluation/reports/rinhabackendsimulation-20261229175605620/index.html`.
Both HTML reports are generated artifacts ignored by Git. This comparison
combines several changes, so it does not isolate their individual effects.

## Controlled local experiments

The Python driver used 24 concurrent HTTP connections for approximately
12 seconds per phase, starting with 20,000 synthetic people. Search-only
traffic used 80% missing terms and 20% `python`. Mixed traffic used roughly
50% search, 25% creates and 25% ID lookups. All responses in these runs
had the expected status. These are closed-loop measurements on the local
host, with the driver sharing its resources.

| Search mode | Requests/s | Mean ms | p95 ms | p99 ms |
| --- | ---: | ---: | ---: | ---: |
| Scan | 11.77 | 1,982.45 | 3,801.66 | 4,294.50 |
| Trigram index | 799.99 | 29.97 | 89.01 | 146.37 |

The no-match query used a bitmap index scan and took 1.70 ms in a separate
`EXPLAIN ANALYZE` sample. Short terms and common matches can behave differently.

| Pool size per API | Requests/s | Search p95 ms | Search p99 ms |
| --- | ---: | ---: | ---: |
| 2 | 302.98 | 175.94 | 203.73 |
| 4 | 318.25 | 189.15 | 203.60 |
| 8 | 351.61 | 189.17 | 374.14 |

Eight connections had the highest throughput in this single trial. Four
had lower search tail latency. We retained the default of eight for the
competition's throughput goal. Sequential runs added records, and single
trials are noisy. Repeat in alternating order before choosing a production
setting. Raw summaries are in [measurements](evaluation/measurements/).

## Reproduce

From `2023/`, start an isolated stack and seed it

```sh
docker compose -p rinha2023-experiments up --build -d
docker compose -p rinha2023-experiments exec -T db \
  psql -v ON_ERROR_STOP=1 -U rinha -d rinha < evaluation/seed.sql
docker compose -p rinha2023-experiments exec -T db \
  psql -U rinha -d rinha -c 'ANALYZE pessoas'
./evaluation/run-experiments.sh
docker compose -p rinha2023-experiments stop
```

The script recreates API and Nginx containers between phases and writes JSON
summaries to the ignored `evaluation/reports/` directory. Use a free port
9999. The database volume persists after stopping.
