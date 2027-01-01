#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PY="${PYTHON:-$ROOT/.venv/bin/python}"
if [ ! -x "$PY" ]; then
  PY=python3
fi
"$PY" -m grpc_tools.protoc \
  -I . \
  --python_out=. \
  --grpc_python_out=. \
  app/adapters/proto/envoy_rls.proto
echo "generated app/adapters/proto/envoy_rls_pb2.py and envoy_rls_pb2_grpc.py"
