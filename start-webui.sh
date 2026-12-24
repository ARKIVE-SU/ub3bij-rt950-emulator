#!/bin/sh
# SPDX-License-Identifier: 0BSD
# POSIX launcher for the UB3BIJ RT-950 Pro Emulator Web UI (Linux / macOS).
# Usage: ./start-webui.sh [path/to/firmware.btf | firmware.ffw | mcu.bin] [extra webui.py flags...]
set -eu

cd "$(dirname "$0")"

PY="${PYTHON:-python3}"
MCU=""

if [ "$#" -gt 0 ]; then
    INPUT="$1"
    shift
    case "$INPUT" in
        *.btf|*.BTF|*.ffw|*.FFW)
            echo "Unpacking firmware: $INPUT"
            "$PY" tools/fwunpack.py "$INPUT"
            MCU="$(find work -name mcu.bin -type f -printf '%T@ %p\n' 2>/dev/null | sort -rn | head -n 1 | cut -d' ' -f2- || true)"
            if [ -z "$MCU" ]; then
                MCU="$(find work -name mcu.bin -type f | head -n 1 || true)"
            fi
            ;;
        *)
            MCU="$INPUT"
            ;;
    esac
else
    MCU="$(find work -name mcu.bin -type f 2>/dev/null | head -n 1 || true)"
fi

if [ -z "$MCU" ]; then
    echo "Usage: ./start-webui.sh path/to/firmware.btf | firmware.ffw | mcu.bin [extra flags]"
    exit 1
fi

echo "Starting RT-950 Pro Emulator Web UI with: $MCU"
echo "Open http://127.0.0.1:8950 in your browser (Ctrl+C to stop)."
exec "$PY" emu/webui.py "$MCU" "$@"
