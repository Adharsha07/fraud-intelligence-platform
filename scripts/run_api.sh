#!/usr/bin/env bash
# Start the FastAPI backend on localhost only (ARCHITECTURE.md §9, ADR-010).
# Requires FRAUDINTEL_API_KEY (in .env via scripts/setup.sh); the API refuses to start without a real key.
# Port: FRAUDINTEL_API_PORT (default 8000). Stop with Ctrl-C.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [[ ! -x "$ROOT/.venv/bin/uvicorn" ]]; then
  echo "[run_api] ERROR: .venv/bin/uvicorn missing - run 'make setup' first." >&2
  exit 1
fi

exec "$ROOT/.venv/bin/uvicorn" fraudintel.api.main:app --host 127.0.0.1 --port "${FRAUDINTEL_API_PORT:-8000}"
