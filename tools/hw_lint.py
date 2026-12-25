#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Hardware safety linter for RT-950 Pro firmware images.

    python tools/hw_lint.py work/hiram-tx/mcu.bin [--spi FILE] [--flash w25q128|zbit4m] [--seconds 3] [--json]

Catches real-radio pitfalls that an emulator might otherwise hide:
  1. Static image header (SP in RAM, Thumb reset vector inside image, 'RT-950      ' tag at 0x3E0).
  2. Boot & fault state (CPU not halted, PC non-zero).
  3. Power latch (PA11 PWR_HOLD = 1; otherwise the radio powers off when the switch is released).
  4. Display activity (lcd PixelWrites > 0).
  5. BK4829 TX / PA sanity (when transmitting: PA bias REG_36<15:8> != 0 and REG_37<2:0> == 0x7).
  6. Unhandled peripheral accesses in renode.log.
"""
import argparse
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
EMU = os.path.join(ROOT, "emu")
sys.path.insert(0, HERE)
sys.path.insert(0, EMU)
import crash_report  # noqa: E402
import fwunpack  # noqa: E402
import run  # noqa: E402
from webui import Monitor, ppm_to_png  # noqa: E402


def _to_int(s: str) -> int:
    s = s.strip().strip('"')
    return int(s, 16) if s.lower().startswith("0x") else int(s)


def chip_blocks():
    """Address ranges the AT32F403A has something at, from its SVD, plus the factory information block."""
    blocks = [(0x1FFFF000, 0x1FFFF810), (0xE0000000, 0xE0100000)]
    svd = os.path.join(ROOT, "ref", "at32f403a.svd")
    with open(svd, encoding="utf-8", errors="replace") as f:
        for base in re.findall(r"<baseAddress>\s*(0x[0-9A-Fa-f]+)", f.read()):
            blocks.append((int(base, 16), int(base, 16) + 0x400))
    return blocks


def unhandled_accesses(log):
    """(addresses the chip has nothing at, registers or bits only the emulator lacks), from renode.log."""
    nowhere, unmodelled, blocks = set(), set(), None
    for line in log.splitlines():
        m = re.search(r"non existing peripheral at (0x[0-9A-Fa-f]+)", line)
        if m:
            blocks = blocks or chip_blocks()
            known = any(a <= int(m.group(1), 16) < b for a, b in blocks)
            (unmodelled if known else nowhere).add(m.group(1))
            continue
        m = re.search(r"(\w+): Unhandled (?:read|write)[^\n]*?(0x[0-9A-Fa-f]+)", line)
        if m:
            unmodelled.add("%s+%s" % m.groups())
    return sorted(nowhere), sorted(unmodelled)


def ptt_shot(path):
    """Where the screenshot taken with PTT held goes: screen.png -> screen_ptt.png"""
    return "%s_ptt%s" % os.path.splitext(path)


def lint(image: str, spi: str = "", flash: str = "w25q128", seconds: float = 3.0, name: str = "hw-lint",
         ptt: bool = False, ptt_seconds: float = 0.8, screenshot_out: str = "", boot: bool = False,
         elf: str = "") -> dict:
    checks = []

    def add(level: str, check: str, detail: str) -> None:
        checks.append({"level": level, "check": check, "detail": detail})

    # 1. Static image validation
    img = open(image, "rb").read()
    desc = fwunpack.describe(img)
    if desc["problems"]:
        add("FAIL", "static_header", "; ".join(desc["problems"]))
    else:
        add("OK", "static_header", "SP=%s reset=%s tag=%r (%d B)" % (
            desc["initial_sp"], desc["reset"], desc["model_tag"], desc["size"]))

    if boot and not os.path.isfile(run.BOOTLOADER):
        add("FAIL", "bootloader", "stock bootloader not found at %s (set RT950_BOOTLOADER or place work/bootloader.bin)" % run.BOOTLOADER)
        return {
            "image": os.path.abspath(image),
            "fails": sum(1 for c in checks if c["level"] == "FAIL"),
            "warns": sum(1 for c in checks if c["level"] == "WARN"),
            "checks": checks,
            "screenshot": "",
        }

    # 2. Live boot check
    mport = run.own_port()
    out_dir = os.path.join(EMU, "out", name)
    argv = [image, "--name", name, "--serve", str(mport), "--flash", flash]
    if boot:
        argv.append("--boot")
    if spi:
        argv += ["--spi", spi]
    proc = run.main(argv)
    try:
        mon = Monitor(mport)
        mon.do('emulation RunFor "%s"' % seconds)

        def picture():
            ppm = os.path.join(out_dir, "lint_lcd.ppm").replace("\\", "/")
            mon.do("lcd Screenshot @%s" % ppm)
            if not os.path.isfile(ppm):
                return b""
            with open(ppm, "rb") as f:
                return f.read()

        def empty():
            dots = picture()[-240 * 320 * 3:]
            return dots == dots[:3] * (len(dots) // 3)

        late = 0
        while late < 5 and empty():             # some start slowly, or restart once to change the chip's option bytes
            mon.do('emulation RunFor "1"')
            late += 1
        seconds += late

        halted_s = mon.do("cpu IsHalted").strip().lower()
        pc_s = mon.do("cpu PC").strip()
        pc = _to_int(pc_s) if pc_s else 0
        if "true" in halted_s or pc == 0:
            add("FAIL", "boot_state", "CPU halted=%s PC=%s" % (halted_s, pc_s))
        else:
            add("OK", "boot_state", "running at PC=%s after %.1f s" % (pc_s, seconds))

        cr = crash_report.inspect_monitor(mon, elf=elf)
        if cr["faulted"]:
            add("FAIL", "fault_state", cr["summary"])
        else:
            add("OK", "fault_state", cr["summary"])

        if boot:
            if pc < run.APP_BASE:
                add("FAIL", "bootloader_handoff",
                    "CPU stayed inside bootloader at PC=%s (expected >= 0x%08X) — real radio will hang in flash mode"
                    % (pc_s, run.APP_BASE))
            else:
                add("OK", "bootloader_handoff",
                    "stock bootloader accepted image and jumped to app (PC=%s)" % pc_s)

        pw = mon.do("board Power").strip().strip('"')
        if "PWR_HOLD(PA11)=1" in pw:
            add("OK", "power_latch", pw)
        else:
            add("WARN", "power_latch", "PA11 is not high (%s) — real radio may shut down" % pw)

        px_s = mon.do("lcd PixelWrites").strip()
        px = _to_int(px_s) if px_s else 0
        if px > 0:
            add("OK", "display_activity", "%d pixel writes%s" % (px, ", a picture after %.0f s" % seconds if 0 < late < 5 else ""))
        else:
            add("FAIL", "display_activity", "nothing drawn on the screen in %.1f s" % seconds)

        panel = mon.do("lcd Panel").strip()
        if px > 0:
            if "asleep" in panel or " off" in panel:
                add("FAIL", "display_on", "the panel was never woken (command 0x11) or switched on (0x29): the radio's screen stays black")
            elif "negative" in panel:
                add("WARN", "display_on", "no inversion command (0x21): this radio's panel shows negative colours without it")
            elif "TURNED" in panel:
                add("WARN", "display_on", "the picture is turned or mirrored on the radio's screen: command 0x36 is %s, upright is 0xC0"
                    % re.search(r"TURNED-(\w+)", panel).group(1))
            else:
                add("OK", "display_on", "awake, on, true colours")
            hz = re.search(r"(\d+) Hz", panel)
            if "BEYOND-SUPPLY" in panel:
                add("WARN", "display_drive", "dot voltages above the panel's own supply (0xC3, 0xC4, 0xBB against 0xD0): " + panel.split(", ", 1)[-1])
            elif hz and not 40 <= int(hz.group(1)) <= 120:
                add("WARN", "display_drive", "%s pictures a second (0xC6, 0xB2): below 40 it flickers, 119 is the most the panel is made for" % hz.group(1))
            else:
                add("OK", "display_drive", panel.split(", ", 1)[-1])
        pb4 = (_to_int(mon.do("sysbus ReadDoubleWord 0x40010C00")) >> 16) & 0xF
        if pb4 != 4 and "True" not in mon.do("afio JtagFreed"):
            add("WARN", "knob_pins", "PB4 (the knob) is set up but still belongs to JTAG: free it with SWJTAG in IOMUX_REMAP or REMAP7")

        for chip in ("bk0", "bk1"):
            r30 = _to_int(mon.do("%s Peek 0x30" % chip))
            r36 = _to_int(mon.do("%s Peek 0x36" % chip))
            r37 = _to_int(mon.do("%s Peek 0x37" % chip))
            if (r30 & 0x0002) != 0:
                if "WARN_BIAS0" in mon.do("%s TxPower" % chip):
                    add("WARN", chip + "_tx_pa", "TX active with PA bias 0 (REG_36=0x%04X) and DAC2 at 0" % r36)
                elif (r30 & 0x0008) == 0:
                    add("WARN", chip + "_tx_pa", "TX active with the PA gain stage off (REG_30=0x%04X, bit 3): no power goes out" % r30)
                elif (r37 & 0x07) != 0x07:
                    add("WARN", chip + "_tx_ldo", "TX active with DSP/XTAL/BG off (REG_37=0x%04X)" % r37)
                else:
                    add("OK", chip + "_tx", "TX sanity OK (REG_36=0x%04X REG_37=0x%04X)" % (r36, r37))
            else:
                add("OK", chip + "_idle", "RX/idle (REG_30=0x%04X REG_37=0x%04X)" % (r30, r37))

        ind = mon.do("board Indicators").strip().strip('"')
        add("OK", "indicators", ind)

        def shot(out):
            ppm = picture()
            if ppm:
                os.makedirs(os.path.dirname(os.path.abspath(out)), exist_ok=True)
                with open(out, "wb") as f:
                    f.write(ppm_to_png(ppm))

        if screenshot_out:
            shot(screenshot_out)

        if ptt and px > 0:                      # with a dead screen PTT says nothing more
            def hold_ptt():
                mon.do('board Set "E3" false')
                mon.do('emulation RunFor "%s"' % ptt_seconds)
                return [c for c in ("bk0", "bk1") if _to_int(mon.do("%s Peek 0x30" % c)) & 0x0002]

            sending = hold_ptt()
            how = ""
            if not sending:
                # Ferrite and its relatives begin with a wizard (# skips it, # again starts; a held BACK goes home from
                # any page) and on 146.520 MHz, which they refuse to send on until a region is set; 145.500 is in the
                # 2 m band everywhere.
                mon.do('board Set "E3" true')
                mon.do('emulation RunFor "1"')
                for key in ("EXIT", "HASH", "HASH", "EXIT:1000", "1", "4", "5", "5", "0", "0"):
                    key, _, ms = key.partition(":")
                    mon.do('keypad Press "%s" %s' % (key, ms or 150))
                    mon.do('emulation RunFor "%s"' % (1.5 if ms else 0.6))
                mon.do('emulation RunFor "1.5"')
                sending = hold_ptt()
                how = " after skipping the setup and typing 145.500"
            if screenshot_out:
                shot(ptt_shot(screenshot_out))
            ind_ptt = mon.do("board Indicators").strip().strip('"')
            for chip in sending:
                r37 = _to_int(mon.do("%s Peek 0x37" % chip))
                tp = mon.do("%s TxPower" % chip).strip().strip('"')
                if "WARN_BIAS0" in tp:
                    add("WARN", "ptt_tx_pa", "%s transmits, but neither REG_36 nor DAC2 drives the power amplifier (%s)" % (chip, tp))
                elif (r37 & 0x07) != 0x07:
                    add("WARN", "ptt_tx_ldo", "%s TX active with DSP/XTAL/BG off (REG_37=0x%04X)" % (chip, r37))
                else:
                    add("OK", "ptt_tx", "%s %s%s (%s)" % (chip, tp, how, ind_ptt))
            if not sending:
                add("NOTE", "ptt_tx", "did not transmit in %.1f s, so transmitting was not checked; the second screenshot may "
                    "show why (%s)" % (ptt_seconds, ind_ptt))

            mon.do('board Set "E3" true')
            waited = 0.0                       # a tail (roger beep, tail tone) may follow the release
            while waited < 5:
                mon.do('emulation RunFor "0.5"')
                waited += 0.5
                stuck = [c for c in ("bk0", "bk1") if _to_int(mon.do("%s Peek 0x30" % c)) & 0x0002]
                if not stuck:
                    break
            if stuck:
                add("FAIL", "ptt_release", "%s still transmits %.0f s after PTT was released" % (stuck[0], waited))
            elif sending:
                add("OK", "ptt_release", "back to receiving within %.1f s of the release" % waited)

        try:
            mon.do("quit")
        except (Exception, SystemExit):         # the monitor closes the line in answer
            pass
    finally:
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()

    # 6. Check renode.log for unhandled peripheral accesses
    log_path = os.path.join(out_dir, "renode.log")
    if os.path.isfile(log_path):
        txt = open(log_path, "r", encoding="utf-8", errors="replace").read()
        unhandled, unmodelled = unhandled_accesses(txt)
        if unhandled:
            add("WARN", "unhandled_io", "%d address(es) used where the chip has nothing; a real one would fault: %s" % (len(unhandled), ", ".join(unhandled[:8])))
        else:
            add("OK", "unhandled_io", "every address used exists in the chip" + (
                "; the emulator leaves out: " + ", ".join(unmodelled[:6]) if unmodelled else ""))

    fails = sum(1 for c in checks if c["level"] == "FAIL")
    warns = sum(1 for c in checks if c["level"] == "WARN")
    return {
        "image": os.path.abspath(image),
        "fails": fails,
        "warns": warns,
        "checks": checks,
        "screenshot": os.path.abspath(screenshot_out) if (screenshot_out and os.path.isfile(screenshot_out)) else "",
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("image", help="raw firmware mcu.bin path")
    ap.add_argument("--spi", default="", help="optional SPI flash image")
    ap.add_argument("--flash", choices=["w25q128", "zbit4m"], default="w25q128")
    ap.add_argument("--seconds", type=float, default=3.0)
    ap.add_argument("--name", default="hw-lint")
    ap.add_argument("--ptt", action="store_true", help="hold PTT and verify BK4829 TX/PA registers and clean return to RX")
    ap.add_argument("--ptt-seconds", type=float, default=0.8, help="virtual seconds to hold PTT with --ptt")
    ap.add_argument("--boot", action="store_true", help="boot through the real stock bootloader (work/bootloader.bin or RT950_BOOTLOADER)")
    ap.add_argument("--elf", default="", help="optional matching ELF for fault symbolization")
    ap.add_argument("--screenshot", default="", help="optional path to save LCD screenshot PNG after boot")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    res = lint(a.image, spi=a.spi, flash=a.flash, seconds=a.seconds, name=a.name,
               ptt=a.ptt, ptt_seconds=a.ptt_seconds, screenshot_out=a.screenshot, boot=a.boot, elf=a.elf)
    if a.json:
        print(json.dumps(res, indent=2))
    else:
        for c in res["checks"]:
            print("[%-4s] %-16s %s" % (c["level"], c["check"], c["detail"]))
        print("HW LINT: %d FAIL, %d WARN" % (res["fails"], res["warns"]))
    sys.exit(1 if res["fails"] else 0)


if __name__ == "__main__":
    main()
