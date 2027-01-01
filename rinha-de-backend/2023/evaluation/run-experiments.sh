#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")/.."
PROJECT=${COMPOSE_PROJECT_NAME:-rinha2023-experiments}
OUT=evaluation/reports
mkdir -p "$OUT"

configure() {
  DB_POOL_SIZE=$1 docker compose -p "$PROJECT" up -d --no-deps --force-recreate api1 api2 nginx >/dev/null
  i=0
  until curl -fsS http://localhost:9999/contagem-pessoas >/dev/null; do
    i=$((i + 1))
    [ "$i" -lt 60 ] || exit 1
    sleep 1
  done
}
configure 8
python3 evaluation/benchmark.py --mode search > "$OUT/search-indexed.json"
for pool in 2 4 8; do
  configure "$pool"
  python3 evaluation/benchmark.py --mode mixed > "$OUT/mixed-pool-$pool.json"
done
