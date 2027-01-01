#!/usr/bin/env bash
# Agent/CI verification harness for the rate limiter service.
#
# Usage:
#   scripts/verify.sh static       compile check + test collection
#   scripts/verify.sh unit         fast tests, no external services
#   scripts/verify.sh lua          Lua mock-redis harness for check_batch.lua
#   scripts/verify.sh integration  real Redis + Postgres via Docker Compose
#   scripts/verify.sh envoy        real Envoy + service + echo via Compose
#   scripts/verify.sh load         measurement only (never a pass/fail gate)
#   scripts/verify.sh all          static + unit + lua + integration + envoy + load
#
# Artifacts (JUnit XML, load results) go to /tmp/opencode/verify/rate-limiter
# by default (override with VERIFY_ARTIFACTS_DIR).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PY="${PYTHON:-$ROOT/.venv/bin/python}"
if [ ! -x "$PY" ]; then
  PY="${PYTHON:-python3}"
fi

ART="${VERIFY_ARTIFACTS_DIR:-/tmp/opencode/verify/rate-limiter}"
mkdir -p "$ART"

INTEGRATION_PROJECT="${INTEGRATION_PROJECT:-ratelimiter-test}"
ENVOY_PROJECT="${ENVOY_PROJECT:-ratelimiter-envoy}"
LOAD_PROJECT="${LOAD_PROJECT:-ratelimiter-load}"

export REDIS_URL="${REDIS_URL:-redis://127.0.0.1:6390/0}"
export DATABASE_URL="${DATABASE_URL:-postgresql://ratelimiter:ratelimiter@127.0.0.1:5433/ratelimiter}"
export ENVOY_URL="${ENVOY_URL:-http://127.0.0.1:10000}"
export ENVOY_FAIL_CLOSED_URL="${ENVOY_FAIL_CLOSED_URL:-http://127.0.0.1:10001}"
export LIMITER_URL="${LIMITER_URL:-http://127.0.0.1:8000}"
export COMPOSE_PROJECT="$ENVOY_PROJECT"

MODE="${1:-all}"
LUA_BIN="$(command -v lua5.1 || command -v luajit || command -v lua || true)"

log() { printf '\n== %s ==\n' "$*"; }

require_docker() {
  if ! docker info >/dev/null 2>&1; then
    echo "Docker is required for this mode but the daemon is not reachable." >&2
    exit 1
  fi
}

cleanup_stack() {
  local project="$1"
  docker compose -p "$project" down -v >/dev/null 2>&1 || true
}

run_pytest() {
  local label="$1"
  shift
  "$PY" -m pytest "$@" --junitxml="$ART/junit-${label}.xml"
}

wait_http() {
  local url="$1" timeout="${2:-30}" code
  local deadline=$((SECONDS + timeout))
  while [ "$SECONDS" -lt "$deadline" ]; do
    code="$(curl -s -o /dev/null -w '%{http_code}' "$url" || true)"
    if [ -n "$code" ] && [ "$code" != "000" ]; then
      return 0
    fi
    sleep 0.2
  done
  echo "timed out waiting for $url" >&2
  return 1
}

cmd_static() {
  log "static checks"
  "$PY" -m compileall -q app sdk tests scripts
  "$PY" -m pytest --collect-only -q >/dev/null
  echo "static checks passed"
}

cmd_unit() {
  log "unit tests"
  run_pytest unit -m unit -q
}

cmd_lua() {
  log "lua mock harness"
  if [ -z "$LUA_BIN" ]; then
    echo "No Lua interpreter found (need lua5.1/luajit/lua)." >&2
    exit 1
  fi
  "$LUA_BIN" tests/lua/run.lua app/core/store/scripts/check_batch.lua
}

cmd_integration() {
  (
    trap 'cleanup_stack "$INTEGRATION_PROJECT"' EXIT
    log "integration tests (Redis + Postgres)"
    require_docker
    cleanup_stack "$INTEGRATION_PROJECT"
    docker compose -p "$INTEGRATION_PROJECT" up -d --wait redis postgres >/dev/null
    REQUIRE_SERVICES=1 run_pytest integration -m integration -q
  )
}

cmd_envoy() {
  (
    trap 'cleanup_stack "$ENVOY_PROJECT"' EXIT
    log "envoy end-to-end tests (real Envoy + service + Redis)"
    require_docker
    cleanup_stack "$INTEGRATION_PROJECT"
    cleanup_stack "$ENVOY_PROJECT"
    docker compose -p "$ENVOY_PROJECT" up -d --build --wait redis service api1 api2 >/dev/null
    docker compose -p "$ENVOY_PROJECT" up -d sidecar1 sidecar2 edge >/dev/null
    wait_http "http://127.0.0.1:8000/healthz" 30
    wait_http "http://127.0.0.1:10000/hello" 30
    REQUIRE_SERVICES=1 run_pytest envoy -m envoy -q
  )
}

cmd_load() {
  (
    trap 'cleanup_stack "$LOAD_PROJECT"' EXIT
    log "load test (measurement only)"
    require_docker
    cleanup_stack "$LOAD_PROJECT"
    docker compose -p "$LOAD_PROJECT" up -d --build --wait redis service >/dev/null
    wait_http "http://127.0.0.1:8000/healthz" 30
    "$PY" evaluation/load/loadgen.py \
      --url http://127.0.0.1:8000 \
      --policy apikey.requests \
      --requests "${LOAD_REQUESTS:-2000}" \
      --concurrency "${LOAD_CONCURRENCY:-50}" \
      --json-out "$ART/load.json"
    cat "$ART/load.json"
  )
}

case "$MODE" in
  static) cmd_static ;;
  unit) cmd_unit ;;
  lua) cmd_lua ;;
  integration) cmd_integration ;;
  envoy) cmd_envoy ;;
  load) cmd_load ;;
  all)
    cmd_static
    cmd_unit
    cmd_lua
    cmd_integration
    cmd_envoy
    cmd_load
    ;;
  *)
    echo "usage: $0 {static|unit|lua|integration|envoy|load|all}" >&2
    exit 2
    ;;
esac
