#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")/.."
ROOT=$(pwd)
RUN_ID=$(date +%Y%m%d%H%M%S)-$$
OUT="$ROOT/evaluation/reports/loop-gatling-$RUN_ID"
PROJECT="rinha2023-loop-gatling-$RUN_ID"
mkdir -p "$OUT"
cleanup() { docker compose -p "$PROJECT" down -v > "$OUT/down.log" 2>&1 || true; }
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
export API_CPU_LIMIT=0.30 DB_CPU_LIMIT=0.75 DB_POOL_SIZE=8
order=0
for loop in ${LOOP_VARIANTS:-asyncio uvloop uvloop asyncio}; do
  order=$((order + 1))
  DIR="$OUT/run-$order-$loop"
  mkdir -p "$DIR/report"
  echo "Running original simulation with Uvicorn $loop (run $order)"
  UVICORN_LOOP="$loop" docker compose -p "$PROJECT" up --build -d > "$DIR/compose.log" 2>&1
  i=0
  until curl -fsS http://localhost:9999/contagem-pessoas >/dev/null 2>&1; do
    i=$((i + 1))
    [ "$i" -lt 60 ] || exit 1
    sleep 1
  done
  python3 tests/test_smoke.py > "$DIR/smoke.log" 2>&1
  docker run --rm --network host --ulimit nofile=16384:16384 \
    -v "$ROOT/evaluation/stress-test/user-files:/work:ro" \
    -v "$DIR/report:/results" gerritforge/gatling:3.9.5 \
    -rm local -s RinhaBackendSimulation -rd "Uvicorn $loop run $order" \
    -rf /results -sf /work/simulations -rsf /work/resources > "$DIR/gatling.log" 2>&1
  docker compose -p "$PROJECT" exec -T db psql -U rinha -d rinha -Atc \
    'SELECT count(*) FROM pessoas' > "$DIR/persisted.txt"
  docker compose -p "$PROJECT" logs nginx api1 api2 db > "$DIR/services.log" 2>&1
  python3 - "$DIR" "$loop" "$order" <<'PY'
import json
from pathlib import Path
import sys

directory, loop, order = Path(sys.argv[1]), sys.argv[2], int(sys.argv[3])
stats_path = next((directory / "report").glob("*/js/global_stats.json"))
stats = json.loads(stats_path.read_text())
requests = stats["numberOfRequests"]
total = requests["total"]
summary = {
    "run": order,
    "loop": loop,
    "persisted": int((directory / "persisted.txt").read_text().strip()),
    "requests": {"total": total, "ok": requests["ok"], "ko": requests["ko"]},
    "failed_pct": round(100 * requests["ko"] / total, 2) if total else 0,
    "mean_ms": round(stats["meanResponseTime"]["total"], 1),
    "p50_ms": round(stats["percentiles1"]["total"], 1),
    "p95_ms": round(stats["percentiles3"]["total"], 1),
    "p99_ms": round(stats["percentiles4"]["total"], 1),
}
(directory / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")
print(json.dumps(summary))
PY
  docker compose -p "$PROJECT" down -v > "$DIR/down.log" 2>&1
done
python3 - "$OUT" <<'PY'
import json
from pathlib import Path
import sys

out = Path(sys.argv[1])
runs = [json.loads(path.read_text()) for path in sorted(out.glob("run-*/summary.json"))]
(out / "summary.json").write_text(json.dumps(runs, indent=2) + "\n")
PY
echo "Reports: $OUT"
