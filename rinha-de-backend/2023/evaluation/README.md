# 2023 evaluation

Run from the edition directory with the stack up.

- `./evaluation/run-load-test.sh` runs the official Gatling simulation.
- `python3 evaluation/benchmark.py --help` lists the bounded benchmark options.
- `benchmark-loops.py` compares the Uvicorn `asyncio` and `uvloop` modes on
  disposable Compose stacks via `UVICORN_LOOP`.
- `run-loop-experiment.sh` runs the original Gatling simulation for the same
  loop comparison; set `LOOP_VARIANTS` to choose loop order.
- `run-experiments.sh`, `run-cpu-experiments.sh` and
  `run-full-comparison.sh` run controlled comparisons.
- The upstream specification, scripts and fixtures remain under
  `INSTRUCOES.md`, `stress-test/` and `teste/`.

The load tests modify the database. See [results](../RESULTS.md) for
measurements and reproduction details.
