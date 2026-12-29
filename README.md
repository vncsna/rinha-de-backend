# Rinha de Backend

This repository explores how **FastAPI, PostgreSQL and Redis** handle the
problems from the Rinha de Backend challenges. The goal is to learn how
different workloads affect correctness, throughput, latency and resource use.

The current implementations use FastAPI and PostgreSQL for the database
workloads, and NumPy for the 2026 vector-search baseline. Redis is a planned
comparison for caching and coordination experiments; it is not currently
required by the Compose stacks.

## Editions

| Edition | Challenge | Focus |
| --- | --- | --- |
| [2023](2023/README.md) | People API | Inserts, lookups and substring search |
| [2024](2024/README.md) | Banking transactions | Concurrent balance updates and consistency |
| [2025](2025/README.md) | Payment processing | Asynchronous workers, fallback and reconciliation |
| [2026](2026/README.md) | Fraud scoring | Vector search and prediction latency |

Each edition includes setup instructions and evaluation resources.
