#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")/.."
ROOT=$(pwd)
RUN_ID=$(date +%Y%m%d%H%M%S)-$$
OUT="$ROOT/evaluation/reports/gin-$RUN_ID"
PROJECT="rinha2023-gin-$RUN_ID"
mkdir -p "$OUT"
cleanup() { docker compose -p "$PROJECT" down -v > "$OUT/down.log" 2>&1 || true; }
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
export API_CPU_LIMIT=0.30 DB_CPU_LIMIT=0.75 DB_POOL_SIZE=8

db_sql() {
  docker compose -p "$PROJECT" exec -T db psql -v ON_ERROR_STOP=1 -U rinha -d rinha "$@"
}
snapshot() {
  db_sql -Atc "SELECT json_build_object(
    'index_options', c.reloptions,
    'index_bytes', pg_relation_size(c.oid),
    'pending_pages', g.pending_pages,
    'pending_tuples', g.pending_tuples,
    'index_scans', i.idx_scan
  ) FROM pg_class c
  JOIN pg_stat_user_indexes i ON i.indexrelid = c.oid
  CROSS JOIN pgstatginindex('pessoas_busca_trgm') g
  WHERE c.oid = 'pessoas_busca_trgm'::regclass;"
}
for variant in ${GIN_VARIANTS:-default fastupdate-off pending-16mb}; do
  DIR="$OUT/$variant"
  mkdir -p "$DIR/report"
  echo "Running original simulation with GIN $variant"
  docker compose -p "$PROJECT" up --build -d > "$DIR/compose.log" 2>&1
  i=0
  until curl -fsS http://localhost:9999/contagem-pessoas >/dev/null 2>&1; do
    i=$((i + 1))
    [ "$i" -lt 60 ] || exit 1
    sleep 1
  done
  db_sql -c 'CREATE EXTENSION IF NOT EXISTS pgstattuple;' > "$DIR/setup.log" 2>&1
  case "$variant" in
    default) ;;
    fastupdate-off) db_sql -c 'ALTER INDEX pessoas_busca_trgm SET (fastupdate = off);' >> "$DIR/setup.log" ;;
    pending-16mb) db_sql -c 'ALTER INDEX pessoas_busca_trgm SET (fastupdate = on, gin_pending_list_limit = 16384);' >> "$DIR/setup.log" ;;
  esac
  snapshot > "$DIR/index-before.json"
  docker run --rm --network host --ulimit nofile=16384:16384 \
    -v "$ROOT/evaluation/stress-test/user-files:/work:ro" \
    -v "$DIR/report:/results" gerritforge/gatling:3.9.5 \
    -rm local -s RinhaBackendSimulation -rd "GIN $variant" \
    -rf /results -sf /work/simulations -rsf /work/resources > "$DIR/gatling.log" 2>&1
  db_sql -Atc 'SELECT count(*) FROM pessoas' > "$DIR/persisted.txt"
  snapshot > "$DIR/index-after.json"
  docker compose -p "$PROJECT" logs nginx api1 api2 db > "$DIR/services.log" 2>&1
  docker compose -p "$PROJECT" down -v > "$DIR/down.log" 2>&1
done
echo "Reports: $OUT"
