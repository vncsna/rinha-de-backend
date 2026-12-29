# Rinha de Backend experiments

This repository explores how **FastAPI, PostgreSQL and Redis** handle the
problems from the Rinha de Backend challenges. The goal is to learn how
different workloads affect correctness, throughput, latency and resource use.

The current implementations use FastAPI and PostgreSQL for the database
workloads, and NumPy for the 2026 vector-search baseline. Redis is a planned
comparison for caching and coordination experiments; it is not currently
required by the Compose stacks.

## Editions

| Directory | Challenge | Focus |
| --- | --- | --- |
| [2023](2023/README.md) | People API | Inserts, lookups and substring search |
| [2024](2024/README.md) | Banking transactions | Concurrent balance updates and consistency |
| [2025](2025/README.md) | Payment processing | Asynchronous workers, fallback and reconciliation |
| [2026](2026/README.md) | Fraud scoring | Vector search and prediction latency |

Each directory includes setup instructions, the original evaluation resources
and a results changelog. See the reports for measured outcomes and limitations.

[2023 results](2023/RESULTS.md) · [2024 results](2024/RESULTS.md) ·
[2025 results](2025/RESULTS.md) · [2026 results](2026/RESULTS.md)

## Run locally

Install Docker with Compose, then choose an edition. For example

```sh
cd 2024
docker compose up --build -d
curl http://localhost:9999/clientes/1/extrato
docker compose down
```

The editions share port 9999, so run one at a time. The 2025 edition also
requires the supplied payment processors. Follow its README for startup order.
The 2026 build preprocesses the reference dataset.

## Evaluate

The official Gatling or k6 scenarios live in each edition's `evaluation/`
directory. The edition READMEs explain how to run them.

For a shorter local comparison, start the chosen stack and run the bounded
benchmark from the repository root, for example

```sh
python3 2024/evaluation/benchmark.py --port 9999 --workers 8 --seconds 15 \
  --output 2024/evaluation/measurements/local.json
```

Each edition keeps its own benchmark runner in `evaluation/`. Benchmarks can change local data.
Use fresh volumes for comparable runs and consult each results report for
workload settings and caveats.
