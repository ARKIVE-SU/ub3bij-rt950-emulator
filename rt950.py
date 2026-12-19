#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Unified CLI entry point for the UB3BIJ Radtel RT-950 Pro Emulator.

    python rt950.py <command> [args...]
    python rt950.py --help
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))

COMMANDS = [
    ("Interactive & running", [
        ("webui",    "emu/webui.py",            [],            "Interactive browser UI (supports --fast)"),
        ("run",      "emu/run.py",              [],            "Headless Renode runner (--fast, --boot, --profile)"),
        ("link",     "emu/link_radios.py",      [],            "Link two emulated radios in one virtual ether"),
        ("scenario", "emu/scenario.py",         [],            "Run declarative JSON firmware test scenarios"),
    ]),
    ("Safety & firmware files", [
        ("check",    "tools/preflight.py",      [],            "Pre-flight firmware safety checker (CLI or --serve)"),
        ("lint",     "tools/hw_lint.py",        [],            "Hardware safety linter (--ptt, --boot, --screenshot)"),
        ("inspect",  "tools/fwunpack.py",       ["--inspect"], "Inspect .ffw/.btf/.bin headers without unpacking"),
        ("unpack",   "tools/fwunpack.py",       [],            "Unpack .ffw/.btf into work/<name>/"),
        ("pack",     "tools/fwpack.py",         [],            "Pack raw mcu.bin into .btf"),
    ]),
    ("Reverse engineering & diffs", [
        ("spi",      "tools/spi_inspect.py",    [],            "Map, hexdump, or diff SPI flash images"),
        ("crash",    "tools/crash_report.py",   [],            "Diagnose Cortex-M4 HardFault/BusFault/UsageFault (+ --elf)"),
        ("diff",     "tools/screen_diff.py",    [],            "Visual LCD PNG screenshot diff"),
        ("who-drew", "tools/who_drew.py",       [],            "Trace which firmware PC/LR (or C function with --elf) drew a pixel/rect"),
        ("trace",    "tools/trace_diff.py",     [],            "Export or compare BK4829 traces"),
        ("caltrace", "tools/caltrace.py",       [],            "Differential SPI calibration -> BK4829 tracer"),
    ]),
    ("Setup, tests & release", [
        ("setup",    "tools/setup_renode.py",   [],            "Check or install portable Renode 1.17.1"),
        ("smoke",    "tools/check_smoke.py",    [],            "Run clean-room smoke test suite"),
        ("regress",  "emu/regress.py",          [],            "Run pixel-identical regression suite"),
        ("bundle",   "tools/make_bundle.py",    [],            "Build audited clean-room portable ZIP (--sha256)"),
        ("audit",    "tools/audit_clean.py",    [],            "Audit SPDX headers and clean-room hygiene"),
    ]),
]

CMD_MAP = {name: (rel, prefix) for _, items in COMMANDS for name, rel, prefix, _ in items}


def print_help() -> None:
    print("UB3BIJ Radtel RT-950 Pro Emulator — unified CLI")
    print("Usage: python rt950.py <command> [args...]\n")
    for group, items in COMMANDS:
        print(group + ":")
        for name, _, _, desc in items:
            print("  %-10s %s" % (name, desc))
        print()
    print("Examples:")
    print("  python rt950.py setup --install")
    print("  python rt950.py check firmware.btf --ptt --html report.html")
    print("  python rt950.py webui work/hiram-tx/mcu.bin --fast")
    print("  python rt950.py inspect firmware.btf")
    print("  python rt950.py spi work/fw/spi.img")
    print("  python rt950.py smoke")


def main() -> int:
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help", "help"):
        print_help()
        return 0
    cmd = args[0]
    if cmd not in CMD_MAP:
        print("Unknown command: %s (run 'python rt950.py --help' for the list)" % cmd, file=sys.stderr)
        return 2
    rel, prefix = CMD_MAP[cmd]
    target = os.path.join(HERE, *rel.split("/"))
    res = subprocess.run([sys.executable, target] + prefix + args[1:])
    return res.returncode


if __name__ == "__main__":
    sys.exit(main())
