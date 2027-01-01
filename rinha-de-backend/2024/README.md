# Rinha 2024 · Banking

FastAPI and PostgreSQL implement credits, debits and account statements.
Nginx distributes requests across two API instances on port 9999.
Uvicorn uses uvloop and h11 by default. Set `UVICORN_LOOP=asyncio` when
starting Compose to compare the standard event loop.

## Run

```sh
cd 2024
docker compose up --build -d
curl -X POST http://localhost:9999/clientes/1/transacoes \
  -H 'Content-Type: application/json' \
  -d '{"valor":1000,"tipo":"c","descricao":"salario"}'
curl http://localhost:9999/clientes/1/extrato
```

The conditional UPDATE locks the account row and checks the overdraft limit.
The ledger insert commits in the same transaction. Statements use a
repeatable-read snapshot and return the latest ten entries. Five accounts
are initialized by `migrations/` on a fresh volume.

## Evaluation

The official specification and Gatling simulation are in `evaluation/`.
Install Gatling 3.9.5 and a supported JDK, then run from this directory

```sh
mkdir -p evaluation/results
"$GATLING_HOME/bin/gatling.sh" -rm local -s RinhaBackendCrebitosSimulation \
  -sf "$PWD/evaluation/load-test/user-files/simulations" -rf "$PWD/evaluation/results"
```

Use `docker compose down` to stop the stack. Add `-v` to remove its data.
Only one edition can bind port 9999 at a time.

Official challenge source: https://github.com/zanfranceschi/rinha-de-backend-2024-q1

Measured local results are in [RESULTS.md](RESULTS.md).

## Smoke test

With the stack running, run from this edition’s directory

```sh
python3 tests/test_smoke.py
```

Set `BASE_URL` to test another local port. Smoke tests may modify data.
