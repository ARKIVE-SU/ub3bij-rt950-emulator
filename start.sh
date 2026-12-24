#!/bin/sh
# SPDX-License-Identifier: 0BSD
# RT-950 Pro emulator on Linux: ./start.sh [firmware.btf|firmware.ffw|mcu.bin], then use the page that opens.
set -eu

FW=""
if [ "$#" -gt 0 ] && [ -f "$1" ]; then
    FW="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"
    shift
fi
cd "$(dirname "$0")"
PY="${PYTHON:-python3}"

if ! "$PY" -c "import PIL" 2>/dev/null; then
    echo "Pillow is missing: stock firmware's stand-in fonts need it (Debian, Ubuntu: sudo apt install python3-pil)."
fi
if [ -z "${RENODE:-}" ] && ! command -v renode >/dev/null && [ ! -x tools-bin/renode_1.17.1-portable/renode ]; then
    echo "First start: getting Renode, about 70 MB..."
    "$PY" tools/setup_renode.py --install
fi
if [ -n "$FW" ]; then
    exec "$PY" emu/start.py "$FW" "$@"
fi
exec "$PY" emu/start.py "$@"
