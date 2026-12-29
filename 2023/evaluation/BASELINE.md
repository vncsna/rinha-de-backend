# Local baseline · 2026-12-29

Ran the original RinhaBackendSimulation with Gatling 3.9.5 against
Compose project `rinha2023-local` using the existing resource limits.
The smoke test passed before the run and inserted one record.

| Metric | Result |
| --- | --- |
| Simulation duration including drain | 251 s |
| Requests | 82,375 |
| Gatling checks passed | 34,797 |
| Gatling checks failed | 47,578 (57.8%) |
| Mean response time | 18,676 ms |
| p50 / p95 / p99 | 2,565 / 60,000 / 60,001 ms |
| Persisted people after run | 14,692 |

Gatling treats expected 400 and 422 responses as successful checks.
The persisted count includes the smoke-test record. The simulation also
includes GET requests following successful creates.

## Observations

- 27,046 premature closes and 20,190 60-second timeouts dominated failures.
- Nginx logged `accept4() failed (24: No file descriptors available)`
  and socket failures. Its container's open-file limit was 1,024, while
  `worker_connections` was set to 2,048. This is a confirmed bottleneck.
- A mid-run sample showed PostgreSQL at about 75% CPU, near its 0.75 CPU
  limit. API samples were around 10–19% each against 0.30 CPU limits.
- A no-match search after the run scanned all 14,692 rows and took
  24.5 ms in a single warm-cache EXPLAIN ANALYZE. Concurrent latency may differ.
- The run was local, and its load generator shared host resources.
  These numbers are not directly comparable to the competition's EC2 results.

## Next experiment

Raise the Nginx worker open-file limit and matching container nofile
limit, then repeat from a fresh database. Compare errors, persisted count,
latency and CPU usage. Evaluate indexed search separately after resolving
file descriptor exhaustion.

The full HTML report is in `reports/rinhabackendsimulation-20261229174534405/`
on this machine. Generated reports are ignored by Git.
