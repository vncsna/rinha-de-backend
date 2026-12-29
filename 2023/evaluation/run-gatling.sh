#!/usr/bin/env sh
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
: "${GATLING_HOME:?Set GATLING_HOME to the Gatling installation directory}"
TEST="$ROOT/stress-test"
"$GATLING_HOME/bin/gatling.sh" -rm local -s RinhaBackendSimulation \
  -rd "FastAPI PostgreSQL" -rf "$TEST/user-files/results" \
  -sf "$TEST/user-files/simulations" -rsf "$TEST/user-files/resources"
curl -fsS http://localhost:9999/contagem-pessoas
printf '\n'
