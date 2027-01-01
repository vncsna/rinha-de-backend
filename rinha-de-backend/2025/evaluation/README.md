# 2025 evaluation

Start the official payment processors and backend as described in the
[edition README](../README.md). From the edition directory,
`./evaluation/run-load-test.sh` runs the official k6 scenario.

For a bounded run, use `python3 evaluation/benchmark.py --help`.
The official test resets processor data. Upstream instructions and scripts
are preserved in `INSTRUCOES.md`, `payment-processor/` and `rinha-test/`.

See [results](../RESULTS.md) for measurements and reproduction details.
