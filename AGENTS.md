# Repository guidelines

## Purpose

Explore FastAPI, PostgreSQL and Redis through reproducible Rinha de Backend
experiments. Redis is appropriate for measured caching or coordination variants.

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
