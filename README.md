# Rinha de Backend

This repository explores how **FastAPI, PostgreSQL and Redis** handle the
problems from the Rinha de Backend challenges. The goal is to learn how
different workloads affect correctness, throughput, latency and resource use.

The current implementations use FastAPI and PostgreSQL for the database
workloads, and NumPy for the 2026 vector-search baseline. Redis is a planned
comparison for caching and coordination experiments; it is not currently
required by the Compose stacks.

## Editions

| Challenge | Solution | Focus |
| --- | --- | --- |
| [2023](https://github.com/zanfranceschi/rinha-de-backend-2023-q3) | [People API](2023/README.md) | Inserts, lookups and substring search |
| [2024](https://github.com/zanfranceschi/rinha-de-backend-2024-q1) | [Banking transactions](2024/README.md) | Concurrent balance updates and consistency |
| [2025](https://github.com/zanfranceschi/rinha-de-backend-2025) | [Payment processing](2025/README.md) | Asynchronous workers, fallback and reconciliation |
| [2026](https://github.com/zanfranceschi/rinha-de-backend-2026) | [Fraud scoring](2026/README.md) | Vector search and prediction latency |

Each edition includes setup instructions and evaluation resources.
