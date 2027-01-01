# Repository guidelines

## Purpose

Explore FastAPI, PostgreSQL and Redis through reproducible Rinha de Backend
experiments. Redis is appropriate for measured caching or coordination variants.

## Experiment constraints

- Keep the core stack under test: use FastAPI for HTTP services and PostgreSQL
  for the database (with Redis only for measured caching or coordination
  variants, not as a replacement system of record). Do not replace FastAPI
  with another framework or a raw ASGI/WSGI app, and do not move persistence
  out of PostgreSQL to work around benchmark bottlenecks.
- Do not weaken PostgreSQL guarantees for performance. Preserve ACID
  transactions and durability: avoid settings such as `synchronous_commit=off`
  or `fsync=off`, and avoid `UNLOGGED` tables. Preserve schema integrity:
  do not drop foreign keys, constraints, or validation checks to save work.
- Optimize within those technologies: query and schema design, indexes,
  PostgreSQL settings that keep guarantees intact, FastAPI request/response
  handling, connection pooling, proxy tuning, and resource allocation.

## Project structure

- Each year is an independently runnable Compose project.
- Put HTTP application code in `app/`, SQL initialization in `migrations/`,
  and smoke tests in `tests/`.
- Keep benchmark runners and evaluation assets in `evaluation/`.
- Preserve upstream evaluation files and relative paths where their runners
  depend on them. Keep evaluation payloads separate from reference data.
- Maintain a README and RESULTS changelog for each edition.

## Development and evaluation

- Preserve the official API contract and resource limits for each edition.
- Run the local smoke test before load testing when practical.
- Record workload settings, limits, correctness checks, latency and throughput.
- Compare against a fresh baseline. Store concise measurements in
  `evaluation/measurements/` and document limitations in RESULTS.md.
- Validate Python compilation, Compose configuration and relevant tests.
  Report checks that could not be run.

## Git

Use Conventional Commits, scoped by edition when useful. Keep unrelated changes
separate. Avoid committing credentials or generated temporary reports.
