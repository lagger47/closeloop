#!/usr/bin/env bash
# Build the CloseLoop desktop app (macOS / Linux). Needs Python 3.10+ and internet access.
set -e
cd "$(dirname "$0")"
PY=$(command -v python3 || command -v python)
[ -z "$PY" ] && { echo "Python 3.10+ is required."; exit 1; }
[ -d .buildenv ] || "$PY" -m venv .buildenv
.buildenv/bin/python -m pip install --quiet --upgrade pip
echo "Installing build tools (first time takes a few minutes)..."
.buildenv/bin/python -m pip install --quiet -e . pyinstaller pywebview
echo "Building CloseLoop ..."
.buildenv/bin/pyinstaller --noconfirm packaging/closeloop.spec
echo
if [ -x dist/CloseLoop ]; then
  echo "Done. Your app is: dist/CloseLoop"
else
  echo "Build did not produce dist/CloseLoop - scroll up for the error."
fi
