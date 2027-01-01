# Rinha 2023 · FastAPI + PostgreSQL

A local implementation of the 2023 Q3 people API. Two independent FastAPI
processes share PostgreSQL. Nginx distributes requests on port 9999.

## Start

From this directory, run

```sh
docker compose up --build -d
docker compose logs -f
```

Open http://localhost:9999/docs for FastAPI's route explorer. The request
body is validated manually to distinguish malformed input (400) from
invalid field values (422), so the interactive schema does not describe
the POST body. Example

```sh
curl -i http://localhost:9999/pessoas -H 'Content-Type: application/json' \
  -d '{"apelido":"ana","nome":"Ana Barbosa","nascimento":"1995-04-12","stack":["Python"]}'
curl 'http://localhost:9999/pessoas?t=python'
curl http://localhost:9999/contagem-pessoas
```

Use the `Location` response header from the POST for `GET /pessoas/{id}`.
The unique constraint on `apelido` handles simultaneous inserts across
instances. Each process runs Uvicorn on `uvloop` by default (set
`UVICORN_LOOP=asyncio` to compare) and has its own asyncpg connection pool
(8 connections maximum by default). Search uses a trigram index over case-folded fields and verifies matches
within individual fields, limited to 50 rows. Terms shorter than three
characters use a scan. See [RESULTS.md](RESULTS.md) for benchmarks and
index migration instructions.

## Evaluate

For the original load simulation, install Gatling 3.9.5 and run

```sh
GATLING_HOME=/path/to/gatling ./evaluation/run-gatling.sh
```

The original instructions, simulation, payloads, search terms and scripts
are preserved under `evaluation/`. The wrapper resolves local paths;
the upstream scripts retain their original machine-specific paths.
Gatling writes reports to `evaluation/stress-test/user-files/results/`.
The load test adds records to the database. Compare runs against a fresh
database for consistent measurements.

```sh
docker compose down       # keep data
docker compose down -v    # delete the database volume and all its data
```

## Resource allocation

The Compose limits total 1.5 CPUs and 3 GiB, following the competition budget.
PostgreSQL runs the SQL files in `migrations/` in filename order when its
data volume is empty. Existing volumes require applying new migrations manually.
The API uses parameterized SQL and reads directly from the shared database
for the count and lookups.

## Benchmark results

See [RESULTS.md](RESULTS.md) for the full Gatling comparison and pool experiments.

## Smoke test

With the stack running, run from this edition’s directory

```sh
python3 tests/test_smoke.py
```

Set `BASE_URL` to test another local port. Smoke tests may modify data.
