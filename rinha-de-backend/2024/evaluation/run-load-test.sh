#!/usr/bin/env sh
set -eu
ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
: "${GATLING_HOME:?Set GATLING_HOME to the Gatling installation directory}"
mkdir -p "$ROOT/results"
exec "$GATLING_HOME/bin/gatling.sh" -rm local -s RinhaBackendCrebitosSimulation \
  -sf "$ROOT/load-test/user-files/simulations" -rf "$ROOT/results"
