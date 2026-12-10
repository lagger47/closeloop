#!/usr/bin/env bash
# CloseLoop one-click start (macOS / Linux). Needs Python 3.10+.
set -e
cd "$(dirname "$0")"
PY=$(command -v python3 || command -v python)
if [ -z "$PY" ]; then echo "Python 3.10+ is required: https://www.python.org/downloads/"; exit 1; fi
if [ ! -d .venv ]; then
  echo "First run: setting up (about a minute)..."
  "$PY" -m venv .venv
  .venv/bin/python -m pip install --quiet --upgrade pip
  .venv/bin/python -m pip install --quiet -e .
fi
PORT=${PORT:-8000}
echo "CloseLoop is starting at http://127.0.0.1:$PORT  (press Ctrl+C to stop)"
( sleep 2; (command -v open >/dev/null && open "http://127.0.0.1:$PORT") || (command -v xdg-open >/dev/null && xdg-open "http://127.0.0.1:$PORT") || true ) &
exec .venv/bin/closeloop serve --port "$PORT"
