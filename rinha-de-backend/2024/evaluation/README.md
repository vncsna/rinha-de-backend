# 2024 evaluation

With the stack running, install Gatling and set `GATLING_HOME`, then run
`./evaluation/run-load-test.sh` from the edition directory.

For a bounded run, use `python3 evaluation/benchmark.py --help`.
The benchmark changes account balances. Upstream instructions and the
simulation are preserved in `UPSTREAM-README.md` and `load-test/`.

See [results](../RESULTS.md) for measurements and reproduction details.
