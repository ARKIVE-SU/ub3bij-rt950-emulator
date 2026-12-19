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
import socket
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


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _to_int(s: str) -> int:
    s = s.strip().strip('"')
    return int(s, 16) if s.lower().startswith("0x") else int(s)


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
    mport = _free_port()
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
            add("OK", "display_activity", "%d pixel writes" % px)
        else:
            add("WARN", "display_activity", "0 pixel writes after %.1f s" % seconds)

        for chip in ("bk0", "bk1"):
            r30 = _to_int(mon.do("%s Peek 0x30" % chip))
            r36 = _to_int(mon.do("%s Peek 0x36" % chip))
            r37 = _to_int(mon.do("%s Peek 0x37" % chip))
            if (r30 & 0x0002) != 0:
                if (r36 & 0xFF00) == 0:
                    add("WARN", chip + "_tx_pa", "TX active with PA bias 0 (REG_36=0x%04X)" % r36)
                elif (r37 & 0x07) != 0x07:
                    add("WARN", chip + "_tx_ldo", "TX active with DSP/XTAL/BG off (REG_37=0x%04X)" % r37)
                else:
                    add("OK", chip + "_tx", "TX sanity OK (REG_36=0x%04X REG_37=0x%04X)" % (r36, r37))
            else:
                add("OK", chip + "_idle", "RX/idle (REG_30=0x%04X REG_37=0x%04X)" % (r30, r37))

        ind = mon.do("board Indicators").strip().strip('"')
        add("OK", "indicators", ind)

        if screenshot_out:
            ppm = os.path.join(out_dir, "lint_lcd.ppm").replace("\\", "/")
            mon.do("lcd Screenshot @%s" % ppm)
            ppm_fs = ppm.replace("/", os.sep)
            if os.path.isfile(ppm_fs):
                os.makedirs(os.path.dirname(os.path.abspath(screenshot_out)), exist_ok=True)
                with open(screenshot_out, "wb") as f:
                    f.write(ppm_to_png(open(ppm_fs, "rb").read()))

        if ptt:
            mon.do('board Set "E3" false')
            mon.do('emulation RunFor "%s"' % ptt_seconds)
            ind_ptt = mon.do("board Indicators").strip().strip('"')
            rp = mon.do("bk0 RadioPower").strip().strip('"')
            any_tx = False
            for chip in ("bk0", "bk1"):
                r30 = _to_int(mon.do("%s Peek 0x30" % chip))
                r36 = _to_int(mon.do("%s Peek 0x36" % chip))
                r37 = _to_int(mon.do("%s Peek 0x37" % chip))
                if (r30 & 0x0002) != 0:
                    any_tx = True
                    if (r36 & 0xFF00) == 0:
                        add("WARN", "ptt_tx_pa", "%s TX active with PA bias 0 (%s)" % (chip, rp))
                    elif (r37 & 0x07) != 0x07:
                        add("WARN", "ptt_tx_ldo", "%s TX active with DSP/XTAL/BG off (REG_37=0x%04X)" % (chip, r37))
                    else:
                        add("OK", "ptt_tx", "%s %s (%s)" % (chip, rp, ind_ptt))
            if not any_tx:
                add("WARN", "ptt_tx", "PTT held %.1f s, neither BK4829 entered TX (%s)" % (ptt_seconds, ind_ptt))

            mon.do('board Set "E3" true')
            mon.do('emulation RunFor "0.5"')
            stuck = False
            for chip in ("bk0", "bk1"):
                if (_to_int(mon.do("%s Peek 0x30" % chip)) & 0x0002) != 0:
                    stuck = True
            if stuck:
                add("FAIL", "ptt_release", "BK4829 stuck in TX after PTT release!")
            else:
                add("OK", "ptt_release", "returned to RX cleanly after PTT release")

        try:
            mon.do("quit")
        except Exception:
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
        unhandled = sorted(set(re.findall(r"Unhandled (?:read|write)[^\n]*?(0x[0-9A-Fa-f]+)", txt)))
        if unhandled:
            sample = ", ".join(unhandled[:8])
            add("WARN", "unhandled_io", "%d unique unhandled address(es): %s" % (len(unhandled), sample))
        else:
            add("OK", "unhandled_io", "0 unhandled peripheral accesses")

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
