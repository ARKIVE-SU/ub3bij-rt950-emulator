#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""SPI flash image map, known-region annotator, hexdump, and diff tool.

    python tools/spi_inspect.py spi.img [--json]
    python tools/spi_inspect.py spi.img --hexdump 0xF200 [--len 64]
    python tools/spi_inspect.py --diff before.img after.img [--max-hunks 32] [--fail-on-diff] [--json]
"""
import argparse
import json
import sys

KNOWN_REGIONS = [
    (0x00F000, 0x010000, "Calibration / battery gauge"),
    (0x15C000, 0x160000, "Stock font 13x24 1-bpp ASCII"),
    (0x1986C0, 0x199000, "Stock font 8x16 1-bpp ASCII"),
    (0x1C3C40, 0x1C4000, "Stock font 6x12 1-bpp ASCII"),
    (0x1CCF00, 0x1D0264, "Stock font large white RGB565"),
    (0x1D0264, 0x1D35C8, "Stock font large selected RGB565"),
    (0x1D35C8, 0x1D4090, "Stock font small VFO white RGB565"),
    (0x1D4090, 0x1D4B58, "Stock font small VFO selected RGB565"),
]


def labels_for_range(start: int, end: int) -> list:
    out = []
    for lo, hi, label in KNOWN_REGIONS:
        if start < hi and end > lo:
            out.append(label)
    return out


def _ascii_preview(chunk: bytes, limit: int = 32) -> str:
    chars = []
    for b in chunk:
        if 32 <= b < 127:
            chars.append(chr(b))
        elif b in (0x00, 0xFF):
            if chars and chars[-1] != " ":
                chars.append(" ")
        else:
            chars.append(".")
        if len(chars) >= limit:
            break
    return "".join(chars).strip()


def scan_runs(data: bytes, sector_size: int = 0x1000) -> list:
    n = len(data)
    erased_sector = b"\xFF" * sector_size
    zero_sector = b"\x00" * sector_size
    runs = []
    cur = None

    for addr in range(0, n, sector_size):
        end = min(n, addr + sector_size)
        sec = data[addr:end]
        is_erased = (sec == erased_sector) if len(sec) == sector_size else all(b == 0xFF for b in sec)
        if is_erased:
            if cur is not None:
                runs.append(cur)
                cur = None
            continue
        is_zero = (sec == zero_sector) if len(sec) == sector_size else all(b == 0x00 for b in sec)
        non_ff = sum(1 for b in sec if b != 0xFF)
        if cur is None:
            cur = {
                "start": addr,
                "end": end,
                "size": end - addr,
                "non_ff": non_ff,
                "all_zero": is_zero,
                "sample": sec[:128],
            }
        else:
            cur["end"] = end
            cur["size"] += end - addr
            cur["non_ff"] += non_ff
            cur["all_zero"] = cur["all_zero"] and is_zero

    if cur is not None:
        runs.append(cur)

    for r in runs:
        sample = r.pop("sample")
        r["labels"] = labels_for_range(r["start"], r["end"])
        r["ascii_preview"] = _ascii_preview(sample)
    return runs


def format_hexdump(data: bytes, base: int, length: int) -> str:
    lines = []
    end = min(len(data), base + max(0, length))
    for off in range(max(0, base), end, 16):
        chunk = data[off:min(end, off + 16)]
        hx = " ".join("%02X" % b for b in chunk)
        asc = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        lines.append("%08X: %-47s |%s|" % (off, hx, asc))
    return "\n".join(lines)


def diff_images(a: bytes, b: bytes, sector_size: int = 0x1000, max_hunks: int = 32) -> dict:
    total_len = max(len(a), len(b))
    changed_sectors = set()
    hunks = []
    total_changed_bytes = 0
    cur_start = None
    cur_end = None
    total_hunks = 0

    def flush_hunk(s: int, e: int) -> None:
        nonlocal total_hunks
        total_hunks += 1
        if len(hunks) >= max_hunks:
            return
        ba = a[s:e] if s < len(a) else b""
        if len(ba) < (e - s):
            ba = ba + b"\xFF" * ((e - s) - len(ba))
        bb = b[s:e] if s < len(b) else b""
        if len(bb) < (e - s):
            bb = bb + b"\xFF" * ((e - s) - len(bb))
        hunks.append({
            "offset": s,
            "len": e - s,
            "before_hex": ba[:32].hex().upper(),
            "after_hex": bb[:32].hex().upper(),
            "labels": labels_for_range(s, e),
        })

    for i in range(total_len):
        va = a[i] if i < len(a) else 0xFF
        vb = b[i] if i < len(b) else 0xFF
        if va != vb:
            total_changed_bytes += 1
            changed_sectors.add((i // sector_size) * sector_size)
            if cur_start is None:
                cur_start = i
                cur_end = i + 1
            elif i - cur_end <= 4:
                cur_end = i + 1
            else:
                flush_hunk(cur_start, cur_end)
                cur_start = i
                cur_end = i + 1

    if cur_start is not None:
        flush_hunk(cur_start, cur_end)

    return {
        "identical": total_changed_bytes == 0 and len(a) == len(b),
        "size_a": len(a),
        "size_b": len(b),
        "changed_bytes": total_changed_bytes,
        "changed_sectors": sorted(changed_sectors),
        "total_hunks": total_hunks,
        "truncated": total_hunks > len(hunks),
        "hunks": hunks,
    }


def _parse_int(s: str) -> int:
    return int(s, 0)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("image", nargs="?", help="SPI flash image path")
    ap.add_argument("--hexdump", type=_parse_int, default=None, help="dump hex+ASCII starting at offset")
    ap.add_argument("--len", dest="length", type=_parse_int, default=64, help="length for --hexdump (default 64)")
    ap.add_argument("--diff", nargs=2, metavar=("BEFORE", "AFTER"), help="compare two SPI flash images")
    ap.add_argument("--sector-size", type=_parse_int, default=0x1000)
    ap.add_argument("--max-hunks", type=int, default=32)
    ap.add_argument("--fail-on-diff", action="store_true", help="exit 1 when --diff finds differences")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    if a.diff:
        before = open(a.diff[0], "rb").read()
        after = open(a.diff[1], "rb").read()
        res = diff_images(before, after, sector_size=a.sector_size, max_hunks=a.max_hunks)
        if a.json:
            print(json.dumps(res, indent=2))
        else:
            if res["identical"]:
                print("IDENTICAL (%d bytes)" % res["size_a"])
            else:
                print("DIFF: %d byte(s) changed across %d sector(s), %d hunk(s)%s" % (
                    res["changed_bytes"], len(res["changed_sectors"]), res["total_hunks"],
                    " (truncated)" if res["truncated"] else ""))
                if res["changed_sectors"]:
                    print("Sectors: " + ", ".join("0x%06X" % s for s in res["changed_sectors"][:16]))
                for h in res["hunks"]:
                    lbl = ("  [" + ", ".join(h["labels"]) + "]") if h["labels"] else ""
                    print("  0x%06X (+%d): %s -> %s%s" % (
                        h["offset"], h["len"], h["before_hex"], h["after_hex"], lbl))
        if a.fail_on_diff and not res["identical"]:
            sys.exit(1)
        return

    if not a.image:
        ap.error("provide an image path or use --diff BEFORE AFTER")

    data = open(a.image, "rb").read()
    if a.hexdump is not None:
        print(format_hexdump(data, a.hexdump, a.length))
        return

    runs = scan_runs(data, sector_size=a.sector_size)
    total_sectors = (len(data) + a.sector_size - 1) // a.sector_size
    used_sectors = sum((r["size"] + a.sector_size - 1) // a.sector_size for r in runs)
    summary = {
        "image": a.image,
        "size": len(data),
        "sector_size": a.sector_size,
        "total_sectors": total_sectors,
        "used_sectors": used_sectors,
        "erased_sectors": total_sectors - used_sectors,
        "runs": runs,
    }
    if a.json:
        print(json.dumps(summary, indent=2))
        return

    print("SPI image: %s (%d bytes, %d/%d sectors non-FF)" % (
        a.image, len(data), used_sectors, total_sectors))
    for r in runs:
        tag = " [ALL-ZERO]" if r["all_zero"] else ""
        lbl = ("  [" + ", ".join(r["labels"]) + "]") if r["labels"] else ""
        prev = ("  |%s|" % r["ascii_preview"]) if r["ascii_preview"] else ""
        print("  0x%06X..0x%06X (%7d B, %6d non-FF)%s%s%s" % (
            r["start"], r["end"] - 1, r["size"], r["non_ff"], tag, lbl, prev))


if __name__ == "__main__":
    main()
