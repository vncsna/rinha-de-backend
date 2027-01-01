#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")/.."
ROOT=$(pwd)
RUN_ID=$(date +%Y%m%d%H%M%S)-$$
OUT="$ROOT/evaluation/reports/server-keepalive-$RUN_ID"
PROJECT="rinha2023-keepalive-$RUN_ID"
mkdir -p "$OUT"
SAMPLER=
cleanup() {
  if [ -n "$SAMPLER" ]; then
    kill "$SAMPLER" 2>/dev/null || true
    wait "$SAMPLER" 2>/dev/null || true
  fi
  docker compose -p "$PROJECT" down -v > "$OUT/down.log" 2>&1 || true
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
for timeout in ${KEEPALIVE_VALUES:-5 1 0}; do
  DIR="$OUT/timeout-$timeout"
  mkdir -p "$DIR/report"
  python3 - "$timeout" "$DIR/nginx.conf" <<'PY'
from pathlib import Path
import re
import sys
timeout = int(sys.argv[1])
if timeout < 0:
    raise ValueError("Timeout must be nonnegative")
source = Path("nginx.conf").read_text()
source, count = re.subn(r"keepalive_timeout \d+s;", f"keepalive_timeout {timeout}s;", source)
if count != 1:
    raise ValueError("Expected one keepalive_timeout directive")
Path(sys.argv[2]).write_text(source)
PY
  printf 'services:\n  nginx:\n    volumes:\n      - "%s:/etc/nginx/nginx.conf:ro"\n' \
    "$DIR/nginx.conf" > "$DIR/override.yml"
  echo "Running original simulation with Nginx keepalive ${timeout}s"
  export API_CPU_LIMIT=0.30 DB_CPU_LIMIT=0.75
  docker compose -p "$PROJECT" -f docker-compose.yml -f "$DIR/override.yml" \
    up --build -d > "$DIR/compose.log" 2>&1
  i=0
  until curl -fsS http://localhost:9999/contagem-pessoas >/dev/null 2>&1; do
    i=$((i + 1))
    [ "$i" -lt 60 ] || exit 1
    sleep 1
  done
  python3 evaluation/sample-local-sockets.py > "$DIR/local-sockets.jsonl" &
  SAMPLER=$!
  docker run --rm --network host --ulimit nofile=16384:16384 \
    -v "$ROOT/evaluation/stress-test/user-files:/work:ro" \
    -v "$DIR/report:/results" gerritforge/gatling:3.9.5 \
    -rm local -s RinhaBackendSimulation -rd "Nginx keepalive ${timeout}s" \
    -rf /results -sf /work/simulations -rsf /work/resources > "$DIR/gatling.log" 2>&1
  kill "$SAMPLER" 2>/dev/null || true
  wait "$SAMPLER" 2>/dev/null || true
  SAMPLER=
  docker compose -p "$PROJECT" exec -T db psql -U rinha -d rinha -Atc \
    'SELECT count(*) FROM pessoas' > "$DIR/persisted.txt"
  docker compose -p "$PROJECT" logs nginx api1 api2 > "$DIR/services.log" 2>&1
  docker compose -p "$PROJECT" down -v > "$DIR/down.log" 2>&1
done
echo "Reports: $OUT"
