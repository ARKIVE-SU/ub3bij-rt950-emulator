#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Checks that the processor's clock enables, block resets, timer outputs, ADC sequences and ADC triggers act.

python tools/check_mcu_blocks.py [work/hello-rt950/mcu.bin]
"""
import contextlib
import io
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "emu"))
import run  # noqa: E402
from webui import Monitor  # noqa: E402

TMR1, TMR2, TMR3, TMR4, TMR5, TMR8 = 0x40012C00, 0x40000000, 0x40000400, 0x40000800, 0x40000C00, 0x40013400
ADC1, ADC2, CRM = 0x40012400, 0x40012800, 0x40021000


def main():
    image = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "work", "hello-rt950", "mcu.bin")
    port = run.own_port()
    with contextlib.redirect_stdout(io.StringIO()):
        proc = run.main([image, "--name", "mcublocks", "--serve", str(port)])
    mon, bad = Monitor(port), 0

    def rd(a):
        return int(mon.do("sysbus ReadDoubleWord 0x%X" % a).strip().split()[-1], 16)

    def wr(a, v):
        mon.do("sysbus WriteDoubleWord 0x%X 0x%X" % (a, v))

    def check(what, got, want):
        nonlocal bad
        bad += got != want
        print("%-5s %s: %s%s" % ("OK" if got == want else "FAIL", what, got, "" if got == want else ", expected %s" % (want,)))

    def light():
        return int(mon.do("board Indicators").split("BL=")[1].split()[0])

    try:
        mon.do('emulation RunFor "0.5"')
        en1, en2 = rd(CRM + 0x1C), rd(CRM + 0x18)
        wr(CRM + 0x1C, en1 | 1)
        wr(TMR2 + 0x2C, 999)
        check("a timer with its clock keeps its period", rd(TMR2 + 0x2C), 999)
        wr(CRM + 0x1C, en1 & ~1)
        wr(TMR2 + 0x2C, 500)
        check("without the clock it reads 0", rd(TMR2 + 0x2C), 0)
        wr(CRM + 0x1C, en1 | 1)
        check("the write made without the clock is lost", rd(TMR2 + 0x2C), 999)
        check("and counted", "timer2:1" in mon.do("crm Gated"), True)
        wr(CRM + 0x10, 1)
        wr(CRM + 0x10, 0)
        check("a block reset (APB1RST) restores the timer", rd(TMR2 + 0x2C), 0xFFFF)

        wr(CRM + 0x1C, en1 | 3 | 1 << 3)
        wr(TMR5 + 0x00, 1 << 10)
        wr(TMR5 + 0x2C, 0xFFFFFFFF)
        wr(TMR5 + 0x24, 0x12345678)
        check("TMR5 counts in 32 bits (plus mode)", (rd(TMR5 + 0x2C), rd(TMR5 + 0x24)), (0xFFFFFFFF, 0x12345678))
        wr(TMR5 + 0x24, 0xFFFF)
        wr(TMR5 + 0x00, 1 << 10 | 1)
        mon.do('emulation RunFor "0.001"')
        check("and goes on past 0xFFFF", 0xFFFF < rd(TMR5 + 0x24) < 0x100000, True)
        wr(TMR3 + 0x00, 1 << 10)
        wr(TMR3 + 0x2C, 0xFFFFFFFF)
        check("TMR3 has no such mode", rd(TMR3 + 0x2C), 0xFFFF)

        wr(CRM + 0x18, en2 | 1 << 13 | 1 << 10)
        for reg, val in ((0x2C, 99), (0x34, 30), (0x18, 6 << 4), (0x20, 1), (0x44, 0x8000), (0x00, 1)):
            wr(TMR8 + reg, val)
        check("screen light, PWM A", light(), 30)
        wr(TMR8 + 0x18, 7 << 4)
        check("PWM B", light(), 70)
        wr(TMR8 + 0x18, 5 << 4)
        check("forced high", light(), 100)
        wr(TMR8 + 0x18, 6 << 4)
        wr(TMR8 + 0x20, 3)
        check("active low", light(), 70)
        wr(TMR8 + 0x44, 0)
        check("main output off", light(), 0)

        for ch, val in ((1, 0x100), (8, 0x200), (9, 0x300)):
            mon.do("adc2 Channel %d %d" % (ch, val))
        wr(ADC2 + 0x34, 1 | 8 << 5 | 9 << 10)
        wr(ADC2 + 0x2C, 2 << 20)
        wr(ADC2 + 0x04, 0)
        check("ADC without a sequence reads the first channel", [rd(ADC2 + 0x4C) for _ in range(3)], [0x100] * 3)
        wr(ADC2 + 0x04, 1 << 8)
        check("with it, each channel in turn", [rd(ADC2 + 0x4C) for _ in range(4)], [0x100, 0x200, 0x300, 0x100])

        def conversions(source, timer, setup):
            """ADC1's conversions in 0.1 s when OCTESEL = source"""
            wr(ADC1 + 0x08, 0)
            for reg, val in [(0x00, 0), (0x28, 0), (0x2C, 11999), (0x04, 0), (0x18, 0), (0x1C, 0), (0x20, 0)] + setup + [(0x00, 1)]:
                wr(timer + reg, val)
            wr(ADC1 + 0x08, 1 | 1 << 8 | source << 17 | 1 << 20)
            before = int(mon.do("adc1 Conversions").strip(), 16)
            mon.do('emulation RunFor "0.1"')
            n = int(mon.do("adc1 Conversions").strip(), 16) - before
            wr(timer, 0)
            return n

        wr(CRM + 0x18, en2 | 1 << 9 | 1 << 11)
        wr(CRM + 0x1C, en1 | 7)
        full = conversions(5, TMR4, [(0x1C, 6 << 12), (0x20, 1 << 12)])
        check("ADC1 paced by TMR4 channel 4", full > 200, True)
        check("by TMR2 channel 2, the same rate", abs(conversions(3, TMR2, [(0x18, 6 << 12), (0x20, 1 << 4)]) - full) <= 1, True)
        check("by TMR3's overflow (TRGOUT)", abs(conversions(4, TMR3, [(0x04, 2 << 4)]) - full) <= 1, True)
        check("by TMR1 channel 1", conversions(0, TMR1, [(0x18, 6 << 4), (0x20, 1)]) > 200, True)
        check("not with the channel off", conversions(3, TMR2, [(0x18, 6 << 12)]), 0)
        check("not with another timer running", conversions(5, TMR2, [(0x18, 6 << 12), (0x20, 1 << 4)]), 0)
    finally:
        try:
            mon.do("quit")
        except (Exception, SystemExit):
            pass
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
    print("MCU BLOCKS: %s" % ("ALL PASSED" if not bad else "%d FAILED" % bad))
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
