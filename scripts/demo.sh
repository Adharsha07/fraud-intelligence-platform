#!/usr/bin/env bash
# End-to-end offline pipeline (ARCHITECTURE.md §9):
#   generate -> ingest -> train -> score-all -> index-policies
# Works without Ollama (index falls back to the hashing embedder, with a warning).
# Override defaults with env vars: N, FRAUD_RATE, SEED, CSV.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
PY="$ROOT/.venv/bin/python"

N="${N:-20000}"
FRAUD_RATE="${FRAUD_RATE:-0.03}"
SEED="${SEED:-42}"
CSV="${CSV:-data/raw/transactions.csv}"

if [[ ! -x "$PY" ]]; then
  echo "[demo] ERROR: .venv missing - run 'make setup' first." >&2
  exit 1
fi
if ! "$PY" -c 'import fraudintel.cli' 2>/dev/null; then
  echo "[demo] ERROR: fraudintel package not importable - run 'make setup' after src/fraudintel exists." >&2
  exit 1
fi

step() { printf '\n[demo] === %s ===\n' "$*"; }

step "1/5 generate ($N txns, fraud rate $FRAUD_RATE, seed $SEED)"
"$PY" -m fraudintel.cli generate --n "$N" --fraud-rate "$FRAUD_RATE" --seed "$SEED" --out "$CSV"

step "2/5 ingest $CSV"
"$PY" -m fraudintel.cli ingest "$CSV"

step "3/5 train"
"$PY" -m fraudintel.cli train

step "4/5 score-all"
"$PY" -m fraudintel.cli score-all

step "5/5 index-policies"
"$PY" -m fraudintel.cli index-policies

printf '\n[demo] done. Start the API (make api) and the UI (make ui) in two terminals.\n'
