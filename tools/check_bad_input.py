#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""A wrong name, code or path typed into the monitor must give a message; it must not end the emulator.

    python tools/check_bad_input.py [work/hello-rt950/mcu.bin]
"""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "emu"))
import run  # noqa: E402
from webui import Monitor  # noqa: E402

BAD = [('adc1 Stream "%s/none.wav"', "can't open"), ('adc1 Stream "%s/README.md"', "no data chunk"),
       ('lcd Screenshot "%s/no folder/x.ppm"', "can't open"), ('dac Capture "%s/no folder/x.wav"', "can't open"),
       ('keypad Press "NOKEY" 5', "unknown key"), ('board Press "Z9" 5', "pin like"),
       ('bk0 SignalDcs 146520000 -70 "zz"', "bad DCS"), ('bk0 SendFsk "11223344"', "not heard"), ('bt InjectHex "0q"', "not hex")]


def main():
    image = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "work", "hello-rt950", "mcu.bin")
    port = run.own_port()
    proc = run.main([image, "--name", "bad-input", "--serve", str(port)])
    bad = 0
    try:
        mon = Monitor(port)
        mon.do('emulation RunFor "1"')
        for line, want in BAD:
            line = line.replace("%s", ROOT.replace("\\", "/"))
            said = mon.do(line)
            ok = want in said
            bad += not ok
            print("%s  %s" % ("OK  " if ok else "FAIL", line if ok else line + " -> " + said.strip()[-200:]))
        mon.do('emulation RunFor "0.5"')                 # still alive
        try:
            mon.do("quit")
        except (Exception, SystemExit):
            pass
    finally:
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
    print("BAD INPUT: %s" % ("%d FAILED" % bad if bad else "all answered, the emulator kept running"))
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
