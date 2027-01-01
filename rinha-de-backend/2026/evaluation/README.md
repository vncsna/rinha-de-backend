# 2026 evaluation

With the stack running, run `./evaluation/run-load-test.sh` from the
edition directory to execute the official k6 scenario.

For a bounded run, use `python3 evaluation/benchmark.py --help`.
The official scripts and labeled evaluation payloads are in `test/`.
Keep these payloads separate from the reference vectors in `../data/`.
The challenge documentation is in `docs/en/`.

See [results](../RESULTS.md) for measurements and reproduction details.
