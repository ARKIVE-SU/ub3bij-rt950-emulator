#!/bin/sh
# SPDX-License-Identifier: 0BSD
# POSIX launcher for the RT-950 Pro pre-flight firmware safety checker (Linux / macOS).
# Usage: ./start-preflight.sh [firmware.btf|firmware.ffw|mcu.bin]
set -eu

cd "$(dirname "$0")"
PY="${PYTHON:-python3}"

if [ "$#" -gt 0 ]; then
    FW="$1"
    shift
    OUT="${FW}.preflight.html"
    exec "$PY" tools/preflight.py "$FW" --ptt --html "$OUT" "$@"
fi

echo "Starting RT-950 Pro Pre-Flight Checker on http://127.0.0.1:8951"
exec "$PY" tools/preflight.py --serve --port 8951
