#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Measure the emulator itself: how fast each firmware runs compared with a real radio (1.0 = real time), and how much
of the hardware it touches is emulated.

    python tools/metrics.py speed work/ferrite-0.9.18/mcu.bin work/hello-rt950/mcu.bin [--json now.json]
    python tools/metrics.py speed work/*/mcu.bin --against before.json

start    seconds of wall time until the radio runs (Renode starts and compiles the models)
boot     speed over the first 3 virtual seconds
idle     speed over 5 virtual seconds on the main screen
busy     speed over 5 virtual seconds with a key or a knob step every 0.25 s
    python tools/metrics.py coverage work/*/mcu.bin [--json now.json]

Runs each firmware for a few seconds with keys, the knob and PTT, collects every register and chip command it uses and
sorts them: works = the model does something with it, stored = kept and read back but without effect, missing = the
model does not know it. The per cent is works / used. Registers a firmware never touched are not counted.

Firmwares run one after another, with nothing beside them; close other heavy programs. The best of --runs counts.
"""
import argparse
import json
import os
import re
import sys
import time
from concurrent.futures import ProcessPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "emu"))
import run  # noqa: E402
from webui import Monitor  # noqa: E402

KINDS = ("start", "boot", "idle", "busy")


def speed(image, extra=()):
    port = run.own_port()
    t0 = time.time()
    proc = run.main([image, "--name", "metrics", "--serve", str(port)] + list(extra))
    try:
        mon = Monitor(port)
        res = {"start": time.time() - t0}

        def go(seconds, step=None, act=()):
            step, t, n = step or seconds, time.time(), 0
            while n * step < seconds - 1e-9:
                if act:
                    mon.do(act[n % len(act)])
                mon.do('emulation RunFor "%g"' % step)
                n += 1
            return seconds / (time.time() - t)

        res["boot"] = go(3)
        for key in ("HASH", "HASH"):                    # out of a setup wizard, if there is one
            mon.do('keypad Press "%s" 150' % key)
            go(0.7)
        mon.do('keypad Press "EXIT" 1000')
        go(3)
        res["idle"] = go(5)
        res["busy"] = go(5, 0.25, ("board Knob 1", 'keypad Press "MENU" 100', 'keypad Press "DOWN" 100', 'keypad Press "EXIT" 100'))
        ran = mon.do("cpu ExecutedInstructions").strip()
        if not ran.startswith("0x") or int(ran, 16) < 10000:
            sys.exit("%s did not run: %s (see emu/out/metrics/renode-serve.txt)" % (image, ran))
        try:
            mon.do("quit")
        except (Exception, SystemExit):
            pass
    finally:
        try:
            proc.wait(timeout=10)
        except Exception:
            proc.kill()
    return {k: round(v, 2) for k, v in res.items()}


MODELS = os.path.join(ROOT, "emu", "models")


def acted_on():
    """What the chip models do something with, read out of their source."""
    def src(name):
        return open(os.path.join(MODELS, name), encoding="utf-8").read()
    bk = {int(x, 16) for x in re.findall(r"(?:regs\[|case |\br(?:eg)? == )0x([0-9A-F]{2})\b", src("Bk4829.cs"))} | {0}
    si = src("Si4732.cs")
    lcd = src("Rt950Lcd.cs")
    return {"BK4829": {"%02X" % r for r in bk},
            "SI4732": set(re.findall(r"case 0x([0-9A-F]{2}):", si)) | {"15", "16"} | set(re.findall(r"Prop\(0x([0-9A-F]{4})", si)),
            "display": set(re.findall(r"case 0x([0-9A-F]{2}):", lcd[lcd.index("private void Latch"):])),
            "flash": set(re.findall(r"case 0x([0-9A-F]{2}):", src("W25qFlash.cs"))) | {"06", "04"}}


def plain_memory():
    """Peripherals of the platform that are only memory: what is written is read back, nothing happens."""
    repl = open(os.path.join(ROOT, "emu", "rt950.repl"), encoding="utf-8").read()
    return {n: int(a, 16) for n, a in re.findall(r"^(\w+): Memory\.MappedMemory @ sysbus 0x([0-9A-F]+)", repl, re.M)
            if a[0] in "4E"}


# Processor registers the models take and give back, but do nothing with. Read from the models by hand: when a model
# learns one, take it out of here.
KEPT = {
    "adc": (0x0C, 0x10),                             # sampling times: a conversion takes no time
    "afio": (0x24, 0x2C),                            # pin routing of blocks the emulator wires directly
    "crm": (0x08, 0x28),                             # clock interrupts, Ethernet reset
    "timer": (0x08, 0x30, 0x48),                     # slave mode, repetition counter, DMA burst
    "timer3": (0x18, 0x1C, 0x20), "timer6": (0x18, 0x1C, 0x20), "timer7": (0x18, 0x1C, 0x20),   # outputs that lead nowhere
    "flashCtrl": (0x00, 0xCC),                       # wait states
    "spi": (0x1C,), "usart": (0x14,),                # I2S; DMA and flow control
}


def only_kept(part, offset):
    return offset in KEPT.get(part.rstrip("0123456789"), ()) + KEPT.get(part, ())


KEYS = "MENU UP DOWN LEFT RIGHT SLOT EXIT VM 1 2 3 4 5 6 7 8 9 STAR 0 HASH".split()


def coverage(image, name="metrics", deep=False):
    """{part: {"works": [...], "stored": [...], "missing": [...]}} for what one firmware uses."""
    port = run.own_port()
    proc = run.main([image, "--name", name, "--serve", str(port)])
    log = os.path.join(ROOT, "emu", "out", name, "renode.log")
    try:
        mon = Monitor(port)
        mon.do("sysbus LogAllPeripheralsAccess true")
        mon.do('emulation RunFor "2.5"')
        mon.do("sysbus LogAllPeripheralsAccess false")
        for act in ('keypad Press "HASH" 150', 'keypad Press "HASH" 150', 'keypad Press "EXIT" 1000', "board Knob 1",
                    'keypad Press "MENU" 100', 'keypad Press "DOWN" 100', 'keypad Press "MENU" 100', 'keypad Press "EXIT" 1000'):
            mon.do(act)
            mon.do('emulation RunFor "0.7"')
        if deep:                                                # every key, short and long, each from the main screen
            for hold in (100, 1000):
                for key in KEYS:
                    mon.do('keypad Press "%s" %d' % (key, hold))
                    mon.do('emulation RunFor "%.1f"' % (hold / 1000.0 + 0.3))
                    mon.do("board Knob 1")
                    mon.do('emulation RunFor "0.1"')
                    mon.do('keypad Press "EXIT" 120')
                    mon.do('emulation RunFor "0.25"')
        mon.do("sysbus LogAllPeripheralsAccess true")
        mon.do('board Press "E3" 400')
        mon.do('emulation RunFor "0.6"')
        said = {k: mon.do(c) for k, c in (("bk0", "bk0 Used"), ("bk1", "bk1 Used"), ("si", "si Used"), ("lcd", "lcd Used"),
                                           ("flash", "spi2.spiFlash Stats"))}
        try:
            mon.do("quit")
        except (Exception, SystemExit):
            pass
    finally:
        try:
            proc.wait(timeout=20)
        except Exception:
            proc.kill()
    knows, used = acted_on(), {}
    used["BK4829"] = set(re.findall(r"\b[0-9A-F]{2}\b", said["bk0"] + " " + said["bk1"]))
    used["SI4732"] = set(re.findall(r"\b(?:[0-9A-F]{4}|[0-9A-F]{2})\b", said["si"]))
    used["display"] = set(re.findall(r"\b[0-9A-F]{2}\b", said["lcd"]))
    used["flash"] = set(re.findall(r"\b([0-9A-F]{2}):", said["flash"]))
    res = {p: {"works": sorted(u & knows[p]), "stored": sorted(u - knows[p]), "missing": []} for p, u in used.items()}
    touched, missing, memory = set(), set(), plain_memory()
    with open(log, encoding="utf-8", errors="replace") as f:
        for line in f:
            m = re.search(r"\] (\w+): \[cpu: 0x\w+\] (?:Read|Write)\w+ (?:to|from) 0x([0-9A-Fa-f]+)", line)
            if m:
                if m.group(1) not in ("lcd", "idle", "flashPort", "nvic", "dwt", "sram", "flash", "flashAlias", "spiFlashMem"):
                    touched.add((m.group(1), int(m.group(2), 16) & ~3))
                continue
            m = re.search(r"\] (\w+): Unhandled (?:read|write) (?:to|from) offset 0x([0-9A-Fa-f]+)", line)
            if m:
                missing.add((m.group(1), int(m.group(2), 16) & ~3))
                continue
            m = re.search(r"non existing peripheral at 0x([0-9A-Fa-f]+)", line)
            if m and m.group(1).upper()[0] in "4E" and len(m.group(1)) == 8:
                missing.add(("0x" + m.group(1).upper(), 0))
    os.remove(log)                                              # up to 200 MB
    show = lambda regs: sorted("%s+%02X" % r if r[1] or not r[0].startswith("0x") else r[0] for r in regs)  # noqa: E731
    touched |= missing
    stored = {r for r in touched - missing if r[0] in memory or only_kept(*r)}
    res["MCU"] = {"works": show(touched - missing - stored), "stored": show(stored), "missing": show(missing)}
    return res


def print_coverage(images, jobs=4, deep=False):
    rows, total = {}, {}
    print("%-28s %s   all" % ("firmware", "  ".join("%-12s" % p for p in ("MCU", "BK4829", "SI4732", "display", "flash"))))
    with ProcessPoolExecutor(jobs) as pool:                 # the count does not depend on speed, so several at once
        results = list(zip(images, pool.map(coverage, images, ["metrics-%d" % i for i in range(len(images))], [deep] * len(images))))
    for image, res in results:
        name = os.path.basename(os.path.dirname(os.path.abspath(image)))
        rows[name] = res
        cells, a, b = [], 0, 0
        for part in ("MCU", "BK4829", "SI4732", "display", "flash"):
            w, n = len(res[part]["works"]), sum(len(v) for v in res[part].values())
            a, b = a + w, b + n
            cells.append("%-12s" % ("%d/%d %.0f%%" % (w, n, 100 * w / n) if n else "-"))
            for kind, what in res[part].items():
                for x in what:
                    total.setdefault(part, {}).setdefault(x, {}).setdefault(kind, []).append(name)
        print("%-28s %s   %.1f%%" % (name[:28], "  ".join(cells), 100 * a / max(b, 1)), flush=True)
    print("\nnot fully emulated (and how many of the firmwares use it):")
    a = b = 0
    for part, regs in total.items():
        gaps = {x: k for x, k in regs.items() if "missing" in k or "stored" in k}
        a, b = a + len(regs) - len(gaps), b + len(regs)
        for kind in ("missing", "stored"):
            row = ["%s (%d)" % (x, len(set(k[kind]))) for x, k in sorted(gaps.items(), key=lambda g: -len(g[1].get(kind, ())))
                   if kind in k and not (kind == "stored" and "missing" in k)]
            if row:
                print("  %s, %s: %s" % (part, kind, ", ".join(row)))
    print("together: %d of %d used registers and commands work, %.1f%%" % (a, b, 100 * a / max(b, 1)))
    return rows


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=["speed", "coverage"])
    ap.add_argument("images", nargs="+")
    ap.add_argument("--runs", type=int, default=1)
    ap.add_argument("--deep", action="store_true", help="coverage: press every key too, short and long (about a minute more)")
    ap.add_argument("--jobs", type=int, default=4, help="coverage: how many firmwares at once")
    ap.add_argument("--json", help="write the numbers here")
    ap.add_argument("--against", help="an earlier --json to compare with")
    ap.add_argument("--exact", action="store_true", help="without the firmware fast paths")
    a = ap.parse_args()
    if a.what == "coverage":
        rows = print_coverage(a.images, a.jobs, a.deep)
        if a.json:
            with open(a.json, "w", encoding="utf-8") as f:
                json.dump(rows, f, indent=1)
        return
    before = json.load(open(a.against, encoding="utf-8")) if a.against else {}
    rows = {}
    print("%-28s %8s %8s %8s %8s" % ("firmware", "start,s", "boot,x", "idle,x", "busy,x"))
    for image in a.images:
        name = os.path.basename(os.path.dirname(os.path.abspath(image)))
        tries = [speed(image, ["--exact"] if a.exact else []) for _ in range(a.runs)]
        r = {k: (min if k == "start" else max)(t[k] for t in tries) for k in KINDS}
        rows[name] = r
        old = before.get(name)
        print("%-28s %8.1f %8.2f %8.2f %8.2f" % ((name[:28],) + tuple(r[k] for k in KINDS))
              + ("   was %.1f / %.2f / %.2f / %.2f" % tuple(old[k] for k in KINDS) if old else ""), flush=True)
    if a.json:
        with open(a.json, "w", encoding="utf-8") as f:
            json.dump(rows, f, indent=1)


if __name__ == "__main__":
    main()
