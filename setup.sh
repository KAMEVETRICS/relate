#!/usr/bin/env bash
# Create the virtual environment on first run, then start Supply Manager.
# Usage: ./setup.sh [app.py options, e.g. --port 8766 --reset]
set -euo pipefail
cd "$(dirname "$0")"

case "$(uname -s 2>/dev/null || true)" in
  MINGW*|MSYS*|CYGWIN*)
    echo "setup.sh: detected a Windows shell ($(uname -s))." >&2
    echo "Run Supply Manager inside WSL instead:  wsl ./setup.sh" >&2
    exit 1
    ;;
esac

PYTHON="${PYTHON:-python3}"
if ! command -v "$PYTHON" >/dev/null 2>&1; then
  echo "setup.sh: $PYTHON was not found. Install Python 3.10 or later." >&2
  exit 1
fi
if ! "$PYTHON" -c 'import sys; sys.exit(sys.version_info < (3, 10))'; then
  echo "setup.sh: Python 3.10 or later is required; found $("$PYTHON" --version 2>&1)." >&2
  exit 1
fi

REQ_HASH="$("$PYTHON" -c 'import hashlib, pathlib; print(hashlib.sha256(pathlib.Path("requirements.txt").read_bytes()).hexdigest())')"

if [ ! -x .venv/bin/python ]; then
  echo "Creating .venv and installing requirements…"
  if ! "$PYTHON" -m venv .venv; then
    rm -rf .venv
    echo "setup.sh: could not create a virtual environment." >&2
    echo "On Debian or Ubuntu, install the venv package (for example: sudo apt install python3-venv) and rerun." >&2
    exit 1
  fi
  if ! .venv/bin/python -m pip install --quiet -r requirements.txt; then
    rm -rf .venv
    echo "setup.sh: installing requirements failed; .venv was removed so the next run starts clean." >&2
    exit 1
  fi
  printf '%s\n' "$REQ_HASH" > .venv/.requirements.sha
elif [ "$(cat .venv/.requirements.sha 2>/dev/null || true)" != "$REQ_HASH" ]; then
  echo "Updating .venv packages to match requirements.txt…"
  .venv/bin/python -m pip install --quiet -r requirements.txt
  printf '%s\n' "$REQ_HASH" > .venv/.requirements.sha
fi

exec .venv/bin/python app.py "$@"
