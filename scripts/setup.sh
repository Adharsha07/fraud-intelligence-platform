#!/usr/bin/env bash
# One-time, idempotent local setup:
#   1. create .venv with Python 3.11 (or 3.12)
#   2. install pinned dev + runtime deps (constrained by requirements.lock)
#   3. pip install -e . (skipped if src/fraudintel does not exist yet)
#   4. create .env from .env.example with a random API key if .env is absent (key is never printed)
# Costs nothing: PyPI downloads only. Installs no system packages (no brew, no libomp).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$ROOT"
VENV="$ROOT/.venv"

log() { printf '[setup] %s\n' "$*"; }

# ---- 1. Python interpreter ---------------------------------------------------
pick_python() {
  for c in python3.11 python3.12 python3; do
    if command -v "$c" >/dev/null 2>&1; then
      if "$c" -c 'import sys; sys.exit(0 if (3, 11) <= sys.version_info[:2] < (3, 13) else 1)'; then
        echo "$c"; return 0
      fi
    fi
  done
  return 1
}

if [[ -x "$VENV/bin/python" ]] && "$VENV/bin/python" -c 'import sys; sys.exit(0 if (3, 11) <= sys.version_info[:2] < (3, 13) else 1)'; then
  log "reusing existing .venv ($("$VENV/bin/python" --version))"
else
  PY="$(pick_python)" || { echo "[setup] ERROR: Python 3.11 or 3.12 is required." >&2; exit 1; }
  log "creating .venv with $PY ($("$PY" --version))"
  rm -rf "$VENV"
  "$PY" -m venv "$VENV"
fi

# ---- 2. Dependencies -----------------------------------------------------------
log "installing pinned requirements (requirements-dev.txt, constrained by requirements.lock)"
"$VENV/bin/python" -m pip install --quiet --disable-pip-version-check --upgrade pip
CONSTRAINTS=()
[[ -f requirements.lock ]] && CONSTRAINTS=(-c requirements.lock)
"$VENV/bin/python" -m pip install --quiet --disable-pip-version-check -r requirements-dev.txt ${CONSTRAINTS[@]+"${CONSTRAINTS[@]}"}

# ---- 3. Editable install of the package -------------------------------------------
if [[ -f src/fraudintel/__init__.py ]]; then
  log "installing fraudintel in editable mode"
  "$VENV/bin/python" -m pip install --quiet --disable-pip-version-check --no-deps -e .
else
  log "src/fraudintel/ not present yet - skipping 'pip install -e .' (re-run make setup later)"
fi

# ---- 4. .env with a random API key ------------------------------------------------
if [[ -f .env ]]; then
  log ".env already exists - left unchanged"
else
  # The key is generated and written inside Python so it never appears in argv, stdout or logs.
  "$VENV/bin/python" - <<'PY'
import os
import re
import secrets
from pathlib import Path

src = Path(".env.example").read_text(encoding="utf-8")
key = secrets.token_urlsafe(32)
out, n = re.subn(r"(?m)^FRAUDINTEL_API_KEY=.*$", f"FRAUDINTEL_API_KEY={key}", src)
if n != 1:
    raise SystemExit("[setup] ERROR: FRAUDINTEL_API_KEY line not found in .env.example")
fd = os.open(".env", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
with os.fdopen(fd, "w", encoding="utf-8") as fh:
    fh.write(out)
PY
  log "created .env (mode 600) with a random FRAUDINTEL_API_KEY (not shown)"
fi

mkdir -p data/raw artifacts/models reports/generated

log "done. Next: make demo, then 'make api' and 'make ui' in two terminals."
log "optional local LLM: ollama pull llama3.2:3b && ollama pull nomic-embed-text"
