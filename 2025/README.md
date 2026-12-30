# Rinha 2025 · Payment processing

Two FastAPI instances accept payments into a PostgreSQL queue. Workers
claim rows using SKIP LOCKED and send them to the official default or
fallback processor. The summary counts completed payments using the
timestamp sent to the processor. Uvicorn uses uvloop and h11 by default; set
`UVICORN_LOOP=asyncio` to compare the standard event loop. `DB_POOL_SIZE`,
`API_CPU_LIMIT`, `NGINX_CPU_LIMIT` and `DB_CPU_LIMIT` can override the Compose
defaults for experiments.

## Run

From the repository root, start the official processors first

```sh
docker compose -f 2025/evaluation/payment-processor/docker-compose.yml up -d
cd 2025
docker compose up --build -d
curl -X POST http://localhost:9999/payments -H 'Content-Type: application/json' \
  -d '{"correlationId":"4a7901b8-7d26-4d9d-aa19-4dc1c7cf60b3","amount":19.90}'
curl http://localhost:9999/payments-summary
```

A 202 indicates the payment was stored for processing. It appears in the
summary after processing. The default processor is tried first, followed
by fallback on a server error. An ambiguous network failure pins the
payment to that processor while the worker checks its status. This is a
learning implementation and crash recovery and processor idempotency need
further testing.

## Evaluation

Install k6 and run `k6 run evaluation/rinha-test/rinha.js` from this
directory with both stacks running. The test resets processor data. Start
with a fresh backend volume for comparable results. The official spec and
processor Compose file are under `evaluation/`.

Stop the backend with `docker compose down`. To stop processors, run
`docker compose -f evaluation/payment-processor/docker-compose.yml down`
from this directory. Add `-v` to either command only to delete its data.
Only one edition can bind port 9999 at a time.

Official challenge source: https://github.com/zanfranceschi/rinha-de-backend-2025

Measured local results are in [RESULTS.md](RESULTS.md).

## Smoke test

With the stack running, run from this edition’s directory

```sh
python3 tests/test_smoke.py
```

Set `BASE_URL` to test another local port. Smoke tests may modify data.
