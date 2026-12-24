#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Ferrite 0.9.18, issue 757: in HF mode above 18 MHz, SIDE2 changes AM/FM on the screen but not in the BK4829.

    python tools/fwunpack.py ferrite-0.9.18.ffw
    python tools/make_calibration.py work/ferrite-0.9.18/spi.img work/ferrite-0.9.18/spi-cal.img
    python tests/repro/ferrite_757_hf_mode.py [work/<another build>]

Prints the AM demodulator bit (REG_31 bit 0) after each step; screenshots are in emu/out/hf757-<build>/.
"""
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FW = (sys.argv[1] if len(sys.argv) > 1 else "work/ferrite-0.9.18").rstrip("/") + "/"
NAME = "hf757-" + os.path.basename(FW.rstrip("/"))


def key(name, wait=0.5):
    return ["--then", '%s|keypad Press "%s" 120' % (wait, name)]


args = [sys.executable, "emu/run.py", FW + "mcu.bin", "--spi", FW + "spi-cal.img", "--seconds", "6", "--name", NAME]
args += key("HASH", 1) + key("HASH", 1) + key("MENU", 1.2)      # skip the set-up wizard, open the menu
args += key("0", 1) + key("3") + key("3")                       # MENU 0 3 3: HF mode
for name in ("5", "0", "STAR", "4", "1", "MENU"):
    args += key(name, 1.5 if name == "5" else 0.5)
steps = ["50.41 MHz, AM"]
look = ["--then", "1.5|bk1 Peek 0x31", "--then", "0.05|shot"]
args += look
side2 = ["--then", '0.5|board Press "A12" 150']
for label, press in (("SIDE2: FM", side2), ("one step up", key("UP")), ("SIDE2: AM", side2), ("one step up", key("UP"))):
    args += press + look
    steps.append(label)
subprocess.run(args, cwd=ROOT, capture_output=True, check=True)
with open(os.path.join(ROOT, "emu/out", NAME, "state.txt"), encoding="utf-8", errors="replace") as f:
    regs = [int(x, 16) for x in re.findall(r"^\s*(0x[0-9A-Fa-f]{4})\s*$", f.read(), re.M)]
for label, r in zip(steps, regs):
    print("%-16s AM demodulator %s" % (label, "on" if r & 1 else "off"))
