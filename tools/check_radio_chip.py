#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""The BK4829's settings must change what the chip does: sound filters and gains, crystal, AGC, CTCSS window, DTMF, packets.

    python tools/check_radio_chip.py [work/hello-rt950/mcu.bin]
"""
import math
import os
import re
import struct
import sys
import tempfile
import wave

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "emu"))
import run  # noqa: E402
from webui import Monitor  # noqa: E402

HZ = 146520000


def tone(path, hz, amp, seconds=1, rate=48000):
    with wave.open(path, "wb") as w:
        w.setparams((1, 2, rate, 0, "NONE", ""))
        w.writeframes(b"".join(struct.pack("<h", int(32767 * amp * math.sin(2 * math.pi * hz * i / rate))) for i in range(seconds * rate)))


def main():
    image = sys.argv[1] if len(sys.argv) > 1 else os.path.join(ROOT, "work", "hello-rt950", "mcu.bin")
    port = run.own_port()
    proc = run.main([image, "--name", "radio-chip", "--serve", str(port)])
    failed = []

    def check(name, ok, said):
        print("%s  %s: %s" % ("OK  " if ok else "FAIL", name, said))
        if not ok:
            failed.append(name)

    try:
        mon = Monitor(port)
        do = lambda c: mon.do(c).strip().strip('"')  # noqa: E731
        poke = lambda r, v: do("bk0 Poke 0x%02X 0x%04X" % (r, v))  # noqa: E731
        do('emulation RunFor "0.5"')
        for r, v in ((0x37, 0x9F1F), (0x38, HZ // 10 & 0xFFFF), (0x39, HZ // 10 >> 16), (0x30, 0xBFF1), (0x47, 0x6142), (0x48, 0xB2BF),
                     (0x78, 0x5848), (0x54, 0x9009), (0x55, 0x31A9), (0x75, 0xF50B), (0x2B, 0)):
            poke(r, v)

        def sound(**regs):
            old = {r: do("bk0 Peek 0x" + r[1:]) for r in regs}
            for r, v in regs.items():
                poke(int(r[1:], 16), v)
            said = do("bk0 RxAudio")
            for r, v in old.items():
                poke(int(r[1:], 16), int(v, 16))
            return [float(x) for x in re.findall(r"Hz ([-+0-9.]+) dB", said)] or said

        flat = sound()
        check("1 kHz passes unchanged with the stock gain", abs(flat[1]) < 0.2, flat)
        check("high-pass off lifts 300 Hz (REG_2B bit 10)", 2.5 < sound(r2B=0x400)[0] - flat[0] < 3.5, sound(r2B=0x400))
        check("no de-emphasis lifts 3 kHz (REG_2B bit 8)", 6 < sound(r2B=0x100)[2] - flat[2] < 10, sound(r2B=0x100))
        check("gain 10 steps of 0.5 dB down (REG_48)", abs(sound(r48=0xB21F)[1] - flat[1] + 5) < 0.2, sound(r48=0xB21F))
        check("+4 dB at 3 kHz (REG_75)", abs(sound(r75=0xCC35)[2] - flat[2] - 4) < 0.3, sound(r75=0xCC35))
        check("muted output (REG_47)", sound(r47=0x6042) == "silent", sound(r47=0x6042))

        level = lambda: int(do("bk0 Peek 0x67"), 16) / 2 - 160  # noqa: E731
        do("bk0 Signal %d -80" % HZ)
        check("RSSI", level() == -80, level())
        poke(0x7E, 0x9000 | 0x3E)                              # fixed, index 1
        poke(0x13, 0x03FF)                                      # the most gain
        poke(0x11, 0x023F)                                      # LNA short -11 dB, LNA -19 dB
        check("fixed gain moves the reading (REG_7E, REG_11)", level() == -110, "%s dBm, %s" % (level(), do("bk0 RxGain")))
        poke(0x7E, 0x303E)
        poke(0x3B, 0x5880 + 100)                                # told: 500 Hz more than the real crystal
        check("crystal setting moves the frequency (REG_3B)", int(do("bk0 OnAirHz"), 16) == round(HZ * 26e6 / 26000500), int(do("bk0 OnAirHz"), 16))
        poke(0x3B, 0x5880)

        poke(0x51, 0x9000)
        poke(0x07, round(100.0 * 20.64888))
        for r52, hz, want in ((0x028F, 100.9, True), (0x028F, 101.4, False), (0x050F, 101.4, True)):
            poke(0x52, r52)
            do("bk0 SignalTone %d -80 0" % HZ)
            do("bk0 Peek 0x0C")
            do("bk0 SignalTone %d -80 %s" % (HZ, hz))
            got = bool(int(do("bk0 Peek 0x0C"), 16) & 0x400)
            check("CTCSS 100.0 set, %s sent, REG_52=0x%04X" % (hz, r52), got == want, "found" if got else "not found")

        poke(0x24, 0x8C5E)
        check("DTMF decoder off (REG_24)", "not heard" in do('bk0 SendDtmf "5"'), "not heard")
        poke(0x24, 0x87FF)
        check("DTMF decoder on", do('bk0 SendDtmf "5"') == "sent", "sent")

        poke(0x58, 1)
        poke(0x59, 0x1008)
        poke(0x5D, 0x0300)
        for frame, want in (("FSK 85CFAB45 crc", "received 4 bytes"), ("FSK 12345678 crc", "sync bytes"), ("FFSK 85CFAB45 crc", "waits for FSK"),
                            ("FSK 85CFAB45 nocrc", "CRC wrong")):
            said = do('bk0 SendFsk "CAFEBABE" "%s"' % frame)
            check("packet " + frame, want in said, said)

        poke(0x30, 0xC1FE)
        poke(0x40, 0x34D0)
        with tempfile.TemporaryDirectory() as d:
            d = d.replace("\\", "/")
            peaks = []
            for amp in (0.05, 0.1, 0.95):
                tone(d + "/mic.wav", 1000, amp)
                said = do('bk0 TxAudio "%s/mic.wav" "%s/air.wav"' % (d, d))
                peaks.append(int(re.search(r"deviation (\d+) %", said).group(1)) if "deviation" in said else said)
            check("voice twice as loud, deviation twice as wide", abs(peaks[1] - 2 * peaks[0]) <= 1, peaks)
            check("the limiter holds a loud voice", peaks[2] < 9.5 * peaks[1], peaks)
            poke(0x30, 0xC3FA)
            check("microphone off (REG_30 bit 2)", "silent" in do('bk0 TxAudio "%s/mic.wav" "%s/air.wav"' % (d, d)), "silent")
        try:
            mon.do("quit")
        except (Exception, SystemExit):
            pass
    finally:
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
    print("RADIO CHIP: %s" % ("%d FAILED" % len(failed) if failed else "ALL PASSED"))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
