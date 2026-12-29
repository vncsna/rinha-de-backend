#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")/.."
ROOT=$(pwd)
RUN_ID=$(date +%Y%m%d%H%M%S)-$$
OUT="$ROOT/evaluation/reports/close-diagnostic-$RUN_ID"
PROJECT="rinha2023-diagnostic-$RUN_ID"
mkdir -p "$OUT/simulations/rinhabackend" "$OUT/report"
SAMPLER=
cleanup() {
  if [ -n "$SAMPLER" ]; then kill "$SAMPLER" 2>/dev/null || true; wait "$SAMPLER" 2>/dev/null || true; fi
  docker compose -p "$PROJECT" down -v > "$OUT/down.log" 2>&1 || true
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

python3 - "$OUT" "${NGINX_BACKLOG:-}" "${GATLING_SHARE_CONNECTIONS:-0}" <<'PY'
from pathlib import Path
import sys
out = Path(sys.argv[1])
source = Path("evaluation/stress-test/user-files/simulations/rinhabackend/RinhaBackendSimulation.scala").read_text()
source = source.replace('.baseUrl("http://localhost:9999")',
    '.baseUrl("http://localhost:9999")\n    .header("X-Benchmark-User", '
    '(session: io.gatling.core.session.Session) => session.userId.toString)')
if sys.argv[3] == "1":
    source = source.replace('.header("X-Benchmark-User", ',
                            '.shareConnections\n    .header("X-Benchmark-User", ')
(out / "simulations/rinhabackend/RinhaBackendSimulation.scala").write_text(source)
nginx = Path("nginx.conf").read_text().replace("    access_log off;", """    log_format diagnostic '$msec|$http_x_benchmark_user|$request_method|$uri|$status|$request_completion|$connection_requests|$request_time|$upstream_status|$upstream_response_time';
    access_log /dev/stdout diagnostic;""")
if sys.argv[2]:
    backlog = int(sys.argv[2])
    nginx = nginx.replace("listen 9999;", f"listen 9999 backlog={backlog};")
(out / "nginx.conf").write_text(nginx)
(out / "override.yml").write_text(
    'services:\n  nginx:\n    volumes:\n      - "' + str(out / "nginx.conf") + ':/etc/nginx/nginx.conf:ro"\n')
PY
cat > "$OUT/logback.xml" <<'XML'
<configuration>
  <appender name="CONSOLE" class="ch.qos.logback.core.ConsoleAppender">
    <encoder><pattern>%d{HH:mm:ss.SSS} [%-5level] %logger{30} - %msg%n%rEx</pattern></encoder>
  </appender>
  <logger name="io.gatling.http.engine.response" level="DEBUG"/>
  <root level="WARN"><appender-ref ref="CONSOLE"/></root>
</configuration>
XML
docker compose -p "$PROJECT" -f docker-compose.yml -f "$OUT/override.yml" up --build -d > "$OUT/compose.log" 2>&1
i=0
until curl -fsS http://localhost:9999/contagem-pessoas >/dev/null 2>&1; do
  i=$((i + 1))
  [ "$i" -lt 60 ] || exit 1
  sleep 1
done
docker compose -p "$PROJECT" exec -T nginx cat /proc/net/netstat > "$OUT/nginx-netstat-before.txt"
docker compose -p "$PROJECT" exec -T nginx cat /proc/sys/net/core/somaxconn > "$OUT/somaxconn.txt"
cat /proc/net/netstat > "$OUT/host-netstat-before.txt"
python3 evaluation/sample-local-sockets.py > "$OUT/local-sockets.jsonl" &
SAMPLER=$!
docker run --rm --network host --ulimit nofile=16384:16384 \
  -v "$OUT/simulations:/simulations:ro" \
  -v "$ROOT/evaluation/stress-test/user-files/resources:/resources:ro" \
  -v "$OUT/logback.xml:/opt/gatling/conf/logback.xml:ro" \
  -v "$OUT/report:/results" gerritforge/gatling:3.9.5 \
  -rm local -s RinhaBackendSimulation -rd "Connection diagnostic" \
  -rf /results -sf /simulations -rsf /resources > "$OUT/gatling.log" 2>&1
kill "$SAMPLER" 2>/dev/null || true
wait "$SAMPLER" 2>/dev/null || true
SAMPLER=
docker compose -p "$PROJECT" exec -T nginx cat /proc/net/netstat > "$OUT/nginx-netstat-after.txt"
cat /proc/net/netstat > "$OUT/host-netstat-after.txt"
docker compose -p "$PROJECT" logs --no-color nginx > "$OUT/nginx.log" 2>&1
docker compose -p "$PROJECT" logs --no-color api1 api2 > "$OUT/api.log" 2>&1
docker compose -p "$PROJECT" exec -T db psql -U rinha -d rinha -Atc \
  'SELECT count(*) FROM pessoas' > "$OUT/persisted.txt"
echo "Diagnostic logs: $OUT"
