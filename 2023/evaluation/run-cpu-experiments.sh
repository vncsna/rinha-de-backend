#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")/.."
ROOT=$(pwd)
RUN_ID=$(date +%Y%m%d%H%M%S)-$$
OUT="$ROOT/evaluation/reports/cpu-$RUN_ID"
mkdir -p "$OUT"
PROJECT="rinha2023-perf-$RUN_ID"
SAMPLER=

cleanup() {
  if [ -n "$SAMPLER" ]; then
    kill "$SAMPLER" 2>/dev/null || true
    wait "$SAMPLER" 2>/dev/null || true
  fi
  # This project and its disposable volume are created uniquely for this run.
  docker compose -p "$PROJECT" down -v >/dev/null 2>&1 || true
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

for variant in ${VARIANTS:-default shared shared-db90 shared-db90-keepalive5}; do
  mkdir -p "$OUT/$variant/simulations/rinhabackend" "$OUT/$variant/report"
  python3 - "$variant" "$OUT/$variant/simulations/rinhabackend/RinhaBackendSimulation.scala" <<'PY'
from pathlib import Path
import sys
variant, destination = sys.argv[1:]
source = Path("evaluation/stress-test/user-files/simulations/rinhabackend/RinhaBackendSimulation.scala").read_text()
source = source.replace("3.minutes", "45.seconds")
if variant != "default":
    source = source.replace('.baseUrl("http://localhost:9999")',
                            '.baseUrl("http://localhost:9999")\n    .shareConnections')
Path(destination).write_text(source)
PY
  if [ "$variant" = shared-db90 ] || [ "$variant" = shared-db90-keepalive5 ]; then
    export API_CPU_LIMIT=0.225 DB_CPU_LIMIT=0.90
  else
    export API_CPU_LIMIT=0.30 DB_CPU_LIMIT=0.75
  fi
  echo "Running $variant (API $API_CPU_LIMIT each, DB $DB_CPU_LIMIT)"
  timeout=75
  [ "$variant" != shared-db90-keepalive5 ] || timeout=5
  python3 - "$timeout" "$OUT/$variant/nginx.conf" <<'PYCONFIG'
from pathlib import Path
import re
import sys
source = Path("nginx.conf").read_text()
source = re.sub(r"^\s*keepalive_timeout .*?;\s*$", "", source, flags=re.MULTILINE)
source = source.replace("    access_log off;", f"    access_log off;\n    keepalive_timeout {sys.argv[1]}s;")
Path(sys.argv[2]).write_text(source)
PYCONFIG
  printf 'services:\n  nginx:\n    volumes:\n      - "%s:/etc/nginx/nginx.conf:ro"\n' \
    "$OUT/$variant/nginx.conf" > "$OUT/$variant/override.yml"
  docker compose -p "$PROJECT" -f docker-compose.yml -f "$OUT/$variant/override.yml" \
    up --build -d > "$OUT/$variant/compose.log" 2>&1
  i=0
  until curl -fsS http://localhost:9999/contagem-pessoas >/dev/null 2>&1; do
    i=$((i + 1))
    [ "$i" -lt 60 ] || exit 1
    sleep 1
  done
  (
    while :; do
      date -u +%FT%TZ
      docker stats --no-stream --format '{{.Name}} {{.CPUPerc}} {{.MemUsage}}' |
        grep "$PROJECT" || true
      sleep 10
    done
  ) > "$OUT/$variant/resources.log" &
  SAMPLER=$!
  docker run --rm --network host --ulimit nofile=16384:16384 \
    -v "$OUT/$variant/simulations:/simulations:ro" \
    -v "$ROOT/evaluation/stress-test/user-files/resources:/resources:ro" \
    -v "$OUT/$variant/report:/results" gerritforge/gatling:3.9.5 \
    -rm local -s RinhaBackendSimulation -rd "$variant" \
    -rf /results -sf /simulations -rsf /resources > "$OUT/$variant/gatling.log" 2>&1
  kill "$SAMPLER" 2>/dev/null || true
  wait "$SAMPLER" 2>/dev/null || true
  SAMPLER=
  docker compose -p "$PROJECT" exec -T db psql -U rinha -d rinha -Atc \
    'SELECT count(*) FROM pessoas' > "$OUT/$variant/persisted.txt"
  docker compose -p "$PROJECT" logs nginx > "$OUT/$variant/nginx.log" 2>&1
  docker compose -p "$PROJECT" down -v > "$OUT/$variant/down.log" 2>&1
done
echo "Reports: $OUT"
