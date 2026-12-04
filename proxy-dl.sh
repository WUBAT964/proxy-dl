#!/usr/bin/env sh
# Unix launcher (Linux / macOS) for the proxy-dl GUI.
cd "$(dirname "$0")" || exit 1
if command -v python3 >/dev/null 2>&1; then
    exec python3 proxydl_gui.py "$@"
elif command -v python >/dev/null 2>&1; then
    exec python proxydl_gui.py "$@"
else
    echo "Python 3 not found. Install Python 3.8+ first." >&2
    exit 1
fi
