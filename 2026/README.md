# Rinha 2026 · Vector search

Two FastAPI instances behind Nginx expose `GET /ready` and
`POST /fraud-score`. The image build converts the official reference
archive into compact memory-mapped arrays. Each request is normalized
into 14 dimensions and compared with the reference vectors using a
chunked exhaustive Euclidean search. The five nearest labels determine
the score. Uvicorn uses uvloop and h11 by default; set `UVICORN_LOOP=asyncio`
to compare the standard event loop. `API_CPU_LIMIT` and `NGINX_CPU_LIMIT`
can override the Compose defaults for experiments.

## Run

```sh
cd 2026
docker compose up --build -d
curl http://localhost:9999/ready
```

The first build preprocesses the reference vectors and can take several
minutes. This is a simple exact-search baseline and is likely too slow
for the official peak load. The reference archive is in `data/`.
Evaluation payloads are kept separately under `evaluation/` and must
never be used as reference vectors.

## Evaluate

Install k6, then run `k6 run evaluation/test/smoke.js` or
`k6 run evaluation/test/test.js` from this directory. The full test
uses substantial load. See `evaluation/docs/en/` for the contract,
scoring and resource constraints.

Use `docker compose down` to stop the stack. Only one edition can bind
port 9999 at a time.

Official challenge source: https://github.com/zanfranceschi/rinha-de-backend-2026

Measured local results are in [RESULTS.md](RESULTS.md).

## Smoke test

With the stack running, run from this edition’s directory

```sh
python3 tests/test_smoke.py
```

Set `BASE_URL` to test another local port. Smoke tests may modify data.
