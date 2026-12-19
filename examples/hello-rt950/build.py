#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Build the 0BSD Hello RT-950 Pro starter firmware into work/hello-rt950/.

    python examples/hello-rt950/build.py

Produces:
  work/hello-rt950/hello.elf
  work/hello-rt950/mcu.bin
  work/hello-rt950/hello.btf
"""
import glob
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
OUT = os.path.join(ROOT, "work", "hello-rt950")


def find_tool(name: str) -> str:
    found = shutil.which(name)
    if found:
        return found
    for env in ("ProgramFiles(x86)", "ProgramFiles"):
        base = os.environ.get(env, "")
        if not base:
            continue
        matches = sorted(glob.glob(os.path.join(base, "Arm GNU Toolchain*", "*", "bin", name + ".exe")), reverse=True)
        if matches:
            return matches[0]
    raise SystemExit("%s not found; install arm-none-eabi-gcc and add it to PATH" % name)


def main() -> None:
    gcc = find_tool("arm-none-eabi-gcc")
    objcopy = find_tool("arm-none-eabi-objcopy")
    os.makedirs(OUT, exist_ok=True)

    elf = os.path.join(OUT, "hello.elf")
    raw = os.path.join(OUT, "mcu.bin")
    btf = os.path.join(OUT, "hello.btf")

    cmd = [
        gcc,
        "-mcpu=cortex-m4", "-mthumb", "-Os", "-g",
        "-Wall", "-Wextra", "-Werror",
        "-ffreestanding", "-fno-builtin", "-nostdlib",
        "-T", os.path.join(HERE, "rt950.ld"),
        "-o", elf,
        os.path.join(HERE, "main.c"),
    ]
    subprocess.run(cmd, check=True)
    subprocess.run([objcopy, "-O", "binary", elf, raw], check=True)
    subprocess.run([sys.executable, os.path.join(ROOT, "tools", "fwpack.py"), raw, btf], check=True)

    print("Built %s (%d bytes)" % (raw, os.path.getsize(raw)))
    print("Next:")
    print("  python tools/hw_lint.py work/hello-rt950/mcu.bin --seconds 0.5")
    print("  python emu/scenario.py tests/scenarios/hello_starter.json --image work/hello-rt950/mcu.bin")
    print("  python emu/webui.py work/hello-rt950/mcu.bin")


if __name__ == "__main__":
    main()
