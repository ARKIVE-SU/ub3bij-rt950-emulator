#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Trace which firmware PC/LR (and C function with --elf) drew a pixel or LCD rectangle.

    python tools/who_drew.py work/hello-rt950/mcu.bin --rect 20,210,219,263 --seconds 0.8 --elf work/hello-rt950/hello.elf
    python tools/who_drew.py work/hello-rt950/mcu.bin --pixel 100,230 --seconds 0.8 --elf work/hello-rt950/hello.elf --json
    python tools/who_drew.py --from-log emu/out/whodrew/watch.txt --elf work/hello-rt950/hello.elf
"""
import argparse
import collections
import json
import os
import re
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import crash_report  # noqa: E402

WATCH_RE = re.compile(
    r"^(\S+)\s+(\d+),(\d+)\s+colour\s+0x([0-9A-Fa-f]+)\s+pc\s+0x([0-9A-Fa-f]+)\s+lr\s+0x([0-9A-Fa-f]+)$"
)


def parse_rect(rect_s: str = "", pixel_s: str = "") -> tuple:
    if bool(rect_s) == bool(pixel_s):
        raise ValueError("specify exactly one of --rect X0,Y0,X1,Y1 or --pixel X,Y")
    if pixel_s:
        parts = [p for p in re.split(r"[,\s]+", pixel_s.strip()) if p]
        if len(parts) != 2:
            raise ValueError("pixel must be X,Y (got %r)" % pixel_s)
        x, y = int(parts[0]), int(parts[1])
        x0 = x1 = x
        y0 = y1 = y
    else:
        parts = [p for p in re.split(r"[,\s]+", rect_s.strip()) if p]
        if len(parts) != 4:
            raise ValueError("rect must be X0,Y0,X1,Y1 (got %r)" % rect_s)
        x0, y0, x1, y1 = (int(p) for p in parts)
    if not (0 <= x0 <= x1 < 512 and 0 <= y0 <= y1 < 512):
        raise ValueError("rect out of range (0..511): %d,%d..%d,%d" % (x0, y0, x1, y1))
    return x0, y0, x1, y1


def parse_watch_line(line: str):
    m = WATCH_RE.match(line.strip())
    if not m:
        return None
    return {
        "time": m.group(1),
        "x": int(m.group(2)),
        "y": int(m.group(3)),
        "colour": "0x" + m.group(4).upper().zfill(4),
        "pc": int(m.group(5), 16),
        "lr": int(m.group(6), 16),
    }


def analyze_watch_file(path: str, elf: str = "", top: int = 20) -> dict:
    groups = {}
    total = 0
    if os.path.isfile(path):
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                row = parse_watch_line(line)
                if not row:
                    continue
                total += 1
                key = (row["pc"], row["lr"])
                g = groups.get(key)
                if g is None:
                    groups[key] = {
                        "pc": row["pc"],
                        "lr": row["lr"],
                        "hits": 1,
                        "first_t": row["time"],
                        "last_t": row["time"],
                        "min_x": row["x"],
                        "min_y": row["y"],
                        "max_x": row["x"],
                        "max_y": row["y"],
                        "colours": collections.Counter([row["colour"]]),
                    }
                else:
                    g["hits"] += 1
                    g["last_t"] = row["time"]
                    if row["x"] < g["min_x"]:
                        g["min_x"] = row["x"]
                    if row["y"] < g["min_y"]:
                        g["min_y"] = row["y"]
                    if row["x"] > g["max_x"]:
                        g["max_x"] = row["x"]
                    if row["y"] > g["max_y"]:
                        g["max_y"] = row["y"]
                    g["colours"][row["colour"]] += 1

    ordered = sorted(groups.values(), key=lambda g: (-g["hits"], g["pc"], g["lr"]))
    chosen = ordered[: max(1, int(top))]
    addrs = []
    for g in chosen:
        addrs.append(g["pc"])
        addrs.append(g["lr"])
    syms = crash_report.symbolize(elf, addrs) if elf else {}

    callsites = []
    for g in chosen:
        pc_k = "0x%08X" % (g["pc"] & 0xFFFFFFFE)
        lr_k = "0x%08X" % (g["lr"] & 0xFFFFFFFE)
        callsites.append({
            "pc": "0x%08X" % g["pc"],
            "pc_sym": syms.get(pc_k, ""),
            "lr": "0x%08X" % g["lr"],
            "lr_sym": syms.get(lr_k, ""),
            "hits": g["hits"],
            "first_t": g["first_t"],
            "last_t": g["last_t"],
            "bbox": [g["min_x"], g["min_y"], g["max_x"], g["max_y"]],
            "colours": [c for c, _ in g["colours"].most_common(5)],
        })

    return {
        "watch_file": path,
        "total_hits": total,
        "unique_callsites": len(groups),
        "callsites": callsites,
    }


def format_report(rep: dict) -> str:
    lines = [
        "Watch file: %s" % rep["watch_file"],
        "Total hits: %d across %d unique callsite(s)" % (rep["total_hits"], rep["unique_callsites"]),
    ]
    for i, cs in enumerate(rep["callsites"], 1):
        pc_txt = "%s (%s)" % (cs["pc"], cs["pc_sym"]) if cs["pc_sym"] else cs["pc"]
        lr_txt = "%s (%s)" % (cs["lr"], cs["lr_sym"]) if cs["lr_sym"] else cs["lr"]
        lines.append(
            "%2d. %6d px  bbox=%d,%d..%d,%d  colours=%s"
            % (i, cs["hits"], cs["bbox"][0], cs["bbox"][1], cs["bbox"][2], cs["bbox"][3], ",".join(cs["colours"]))
        )
        lines.append("    PC: %s" % pc_txt)
        lines.append("    LR: %s" % lr_txt)
    if not rep["callsites"]:
        lines.append("(no pixel writes recorded in watched region)")
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("image", nargs="?", help="firmware mcu.bin image (omit with --from-log)")
    ap.add_argument("--from-log", default="", help="analyze an existing lcd WatchRect log file offline")
    ap.add_argument("--rect", default="", help="rectangle X0,Y0,X1,Y1 (inclusive, 0..511)")
    ap.add_argument("--pixel", default="", help="single pixel X,Y (0..511)")
    ap.add_argument("--spi", default="", help="optional SPI flash image")
    ap.add_argument("--seconds", type=float, default=2.0, help="virtual seconds to run")
    ap.add_argument("--fast", action="store_true", help="enable --fast (0.25x MIPS, real timers)")
    ap.add_argument("--boot", action="store_true", help="boot via stock bootloader")
    ap.add_argument("--flash", choices=["w25q128", "zbit4m"], default="w25q128")
    ap.add_argument("--name", default="whodrew", help="output directory name under emu/out/")
    ap.add_argument("--then", action="append", default=[], help='extra run.py --then command: "T|CMD"')
    ap.add_argument("--elf", default="", help="optional ELF file with symbols for addr2line")
    ap.add_argument("--top", type=int, default=20, help="maximum callsites to show")
    ap.add_argument("--json", action="store_true", help="emit JSON report")
    a = ap.parse_args()

    if a.from_log:
        rep = analyze_watch_file(a.from_log, elf=a.elf, top=a.top)
    else:
        if not a.image:
            ap.error("image is required unless --from-log is given")
        x0, y0, x1, y1 = parse_rect(a.rect, a.pixel)
        out_dir = os.path.join(ROOT, "emu", "out", a.name)
        os.makedirs(out_dir, exist_ok=True)
        watch_txt = os.path.join(out_dir, "watch.txt")
        if os.path.exists(watch_txt):
            os.remove(watch_txt)
        watch_fwd = watch_txt.replace("\\", "/")

        cmd = [
            sys.executable,
            os.path.join(ROOT, "emu", "run.py"),
            a.image,
            "--name", a.name,
            "--seconds", str(a.seconds),
            "--flash", a.flash,
            "--exact",       # fast paths would show their own address instead of the firmware's
            "--extra", 'lcd WatchRect %d %d %d %d @%s' % (x0, y0, x1, y1, watch_fwd),
        ]
        if a.spi:
            cmd += ["--spi", a.spi]
        if a.fast:
            cmd += ["--fast"]
        if a.boot:
            cmd += ["--boot"]
        for t in a.then:
            cmd += ["--then", t]
        cmd += ["--then", "0|lcd WatchStop"]

        res = subprocess.run(cmd)
        if res.returncode != 0:
            return res.returncode
        rep = analyze_watch_file(watch_txt, elf=a.elf, top=a.top)

    if a.json:
        print(json.dumps(rep, indent=2))
    else:
        print(format_report(rep))
    return 0


if __name__ == "__main__":
    sys.exit(main())
