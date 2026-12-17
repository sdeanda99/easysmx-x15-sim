#!/usr/bin/env bash
# Run the X15 closed-loop verification harness.
# Exits non-zero when any oracle fails.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

PY="${PYTHON:-python3}"
XBOX_DJ_DIR="${XBOX_DJ_DIR:-/home/slientbob/Projects/xbox-dj-midi}"
SIM_BIN="${SIM_BIN:-$ROOT/build/x15-sim}"

exec "$PY" "$ROOT/loop/self_improve.py" \
  --xbox-dj-dir "$XBOX_DJ_DIR" \
  --sim-bin "$SIM_BIN" \
  "$@"
