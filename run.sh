#!/usr/bin/env bash
# CloseLoop one-click start (macOS / Linux). Needs Python 3.10 or newer.
set -e
cd "$(dirname "$0")"

ok() { "$@" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' >/dev/null 2>&1; }

# A setup folder from an earlier failed run, or one built with an old Python, is rebuilt.
if [ -d .venv ] && { [ ! -x .venv/bin/closeloop ] || ! ok .venv/bin/python; }; then
  echo "Removing an incomplete setup from an earlier run..."
  rm -rf .venv
fi

if [ ! -x .venv/bin/closeloop ]; then
  PY=""
  for c in python3.13 python3.12 python3.11 python3.10 python3 python \
           /Library/Frameworks/Python.framework/Versions/3.1[0-9]/bin/python3 \
           /opt/homebrew/bin/python3 /usr/local/bin/python3; do
    if command -v "$c" >/dev/null 2>&1 && ok "$c"; then PY="$c"; break; fi
  done
  if [ -z "$PY" ]; then
    echo "Could not find Python 3.10 or newer. Versions found:"
    for c in python3 python; do command -v "$c" >/dev/null 2>&1 && echo "  $(command -v "$c"): $("$c" --version 2>&1)"; done
    echo "Install Python from https://www.python.org/downloads/ and run this again."
    exit 1
  fi
  echo "Using $("$PY" --version 2>&1) ($(command -v "$PY"))"
  echo "First run: setting up (about a minute)..."
  "$PY" -m venv .venv
  .venv/bin/python -m pip install --quiet --upgrade pip
  .venv/bin/python -m pip install --quiet -e .
fi

PORT=${PORT:-8000}
echo "CloseLoop is starting at http://127.0.0.1:$PORT  (press Ctrl+C to stop)"
( sleep 2; (command -v open >/dev/null && open "http://127.0.0.1:$PORT") || (command -v xdg-open >/dev/null && xdg-open "http://127.0.0.1:$PORT") || true ) &
exec .venv/bin/closeloop serve --port "$PORT"
