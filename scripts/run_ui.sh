#!/usr/bin/env bash
# Start the Streamlit analyst UI on localhost only (ARCHITECTURE.md §9).
# The UI talks to the API server-side (FRAUDINTEL_API_BASE_URL, default http://127.0.0.1:8000/api/v1)
# using FRAUDINTEL_API_KEY from the environment / .env; start the API first (scripts/run_api.sh).
# Port: FRAUDINTEL_UI_PORT (default 8501). Usage stats are disabled (no outbound telemetry). Stop with Ctrl-C.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"

if [[ ! -x "$ROOT/.venv/bin/streamlit" ]]; then
  echo "[run_ui] ERROR: .venv/bin/streamlit missing - run 'make setup' first." >&2
  exit 1
fi
if [[ ! -f "$ROOT/ui/app.py" ]]; then
  echo "[run_ui] ERROR: ui/app.py not found." >&2
  exit 1
fi

export PYTHONPATH="$ROOT/src:$ROOT${PYTHONPATH:+:$PYTHONPATH}"
exec "$ROOT/.venv/bin/streamlit" run "$ROOT/ui/app.py" \
  --server.address 127.0.0.1 \
  --server.port "${FRAUDINTEL_UI_PORT:-8501}" \
  --server.headless true \
  --browser.gatherUsageStats false
