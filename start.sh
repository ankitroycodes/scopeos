#!/usr/bin/env sh
# ScopeOS launcher for macOS and Linux. Run from any terminal: ./start.sh
cd "$(dirname "$0")" || exit 1

if command -v python3 >/dev/null 2>&1; then
  exec python3 run.py "$@"
elif command -v python >/dev/null 2>&1; then
  exec python run.py "$@"
fi

echo "[scopeos] ERROR: Python was not found. Install Python 3.12 or newer and run this again."
exit 1
