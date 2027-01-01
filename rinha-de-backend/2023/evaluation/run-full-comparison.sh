#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")/.."
ROOT=$(pwd)
RUN_ID=$(date +%Y%m%d%H%M%S)-$$
OUT="$ROOT/evaluation/reports/full-comparison-$RUN_ID"
PROJECT="rinha2023-comparison-$RUN_ID"
mkdir -p "$OUT"
cleanup() { docker compose -p "$PROJECT" down -v > "$OUT/down.log" 2>&1 || true; }
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
for allocation in ${ALLOCATIONS:-75 90}; do
  if [ "$allocation" = 75 ]; then
    export API_CPU_LIMIT=0.30 DB_CPU_LIMIT=0.75
  else
    export API_CPU_LIMIT=0.225 DB_CPU_LIMIT=0.90
  fi
  DIR="$OUT/db-$allocation"
  mkdir -p "$DIR/report"
  echo "Running full simulation with PostgreSQL CPU $DB_CPU_LIMIT"
  docker compose -p "$PROJECT" up --build -d > "$DIR/compose.log" 2>&1
  i=0
  until curl -fsS http://localhost:9999/contagem-pessoas >/dev/null 2>&1; do
    i=$((i + 1))
    [ "$i" -lt 60 ] || exit 1
    sleep 1
  done
  SIMULATIONS="$ROOT/evaluation/stress-test/user-files/simulations"
  if [ "${GATLING_SHARE_CONNECTIONS:-0}" = 1 ]; then
    SIMULATIONS="$DIR/simulations"
    mkdir -p "$SIMULATIONS/rinhabackend"
    python3 - "$ROOT/evaluation/stress-test/user-files/simulations/rinhabackend/RinhaBackendSimulation.scala" "$SIMULATIONS/rinhabackend/RinhaBackendSimulation.scala" <<'PYSHARE'
from pathlib import Path
import sys
source = Path(sys.argv[1]).read_text()
source = source.replace('.baseUrl("http://localhost:9999")',
                        '.baseUrl("http://localhost:9999")\n    .shareConnections')
Path(sys.argv[2]).write_text(source)
PYSHARE
  fi
  docker run --rm --network host --ulimit nofile=16384:16384 \
    -v "$SIMULATIONS:/simulations:ro" \
    -v "$ROOT/evaluation/stress-test/user-files/resources:/resources:ro" \
    -v "$DIR/report:/results" gerritforge/gatling:3.9.5 \
    -rm local -s RinhaBackendSimulation -rd "DB CPU $DB_CPU_LIMIT" \
    -rf /results -sf /simulations -rsf /resources > "$DIR/gatling.log" 2>&1
  docker compose -p "$PROJECT" exec -T db psql -U rinha -d rinha -Atc \
    'SELECT count(*) FROM pessoas' > "$DIR/persisted.txt"
  docker compose -p "$PROJECT" logs nginx api1 api2 > "$DIR/services.log" 2>&1
  docker compose -p "$PROJECT" down -v > "$DIR/down.log" 2>&1
done
echo "Reports: $OUT"
