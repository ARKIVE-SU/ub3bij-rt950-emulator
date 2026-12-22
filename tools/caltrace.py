#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Differential SPI-calibration to BK4829 register tracer.

    python tools/caltrace.py work/RT_950Pro_V0.27_260203/mcu.bin --ptt --jobs 3 \\
        --report work/caltrace/report.md --json work/caltrace/report.json

Runs a firmware image against a base SPI calibration sector, then perturbs
16-byte blocks (coarse pass) and individual bytes (fine pass) with XOR 0x01
to identify which SPI calibration offsets affect which BK4829 register writes
in RX and TX phases.
"""
import argparse
import contextlib
import io
import json
import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
EMU = os.path.join(ROOT, "emu")
sys.path.insert(0, HERE)
sys.path.insert(0, EMU)
import make_calibration  # noqa: E402
import run  # noqa: E402

BK_WRITE_RE = re.compile(r"\b(bk[01]):\s+BK write 0x([0-9A-Fa-f]{2})\s*=\s*0x([0-9A-Fa-f]{4})")
SPI_READ_RE = re.compile(r"W25Q:\s+read\s+0x([0-9A-Fa-f]+)\s+\+(\d+)")
DEFAULT_REGS = "0x49,0x4A,0x7E,0x44,0x45,0x48,0x36,0x37"


def parse_regs(spec: str) -> list:
    out = []
    for part in spec.split(","):
        s = part.strip()
        if s:
            out.append(int(s, 0) & 0x7F)
    return out


def parse_renode_log(log_path: str, cal_base: int, cal_len: int):
    text = open(log_path, "r", encoding="utf-8", errors="replace").read()
    writes = []
    for m in BK_WRITE_RE.finditer(text):
        writes.append((m.group(1), int(m.group(2), 16), int(m.group(3), 16)))
    read_addrs = set()
    read_ranges = set()
    cal_end = cal_base + cal_len
    for m in SPI_READ_RE.finditer(text):
        start = int(m.group(1), 16)
        length = int(m.group(2))
        lo = max(cal_base, start)
        hi = min(cal_end, start + length)
        if lo < hi:
            read_addrs.update(range(lo, hi))
            read_ranges.add((lo, hi - lo))
    return writes, sorted(read_addrs), sorted(read_ranges)


def split_phases(writes: list) -> dict:
    """Split each chip's ordered (reg, val) writes into RX and TX phases via REG_30 bit 1."""
    out = {"bk0": {"rx": [], "tx": []}, "bk1": {"rx": [], "tx": []}}
    in_tx = {"bk0": False, "bk1": False}
    for chip, reg, val in writes:
        if chip not in out:
            continue
        if reg == 0x30:
            in_tx[chip] = bool(val & 0x0002)
        phase = "tx" if in_tx[chip] else "rx"
        out[chip][phase].append((reg, val))
    return out


def build_signature(writes: list, target_regs: list) -> dict:
    phases = split_phases(writes)
    sig = {}
    for chip in ("bk0", "bk1"):
        sig[chip] = {}
        for reg in target_regs:
            rx_vals = [v for r, v in phases[chip]["rx"] if r == reg]
            tx_vals = [v for r, v in phases[chip]["tx"] if r == reg]
            all_vals = sorted(set(rx_vals + tx_vals))
            sig[chip]["0x%02X" % reg] = {
                "rx_last": rx_vals[-1] if rx_vals else None,
                "tx_last": tx_vals[-1] if tx_vals else None,
                "distinct": all_vals,
                "rx_distinct": sorted(set(rx_vals)),
                "tx_distinct": sorted(set(tx_vals)),
            }
    return sig


def diff_signatures(base_sig: dict, var_sig: dict, target_regs: list) -> list:
    diffs = []
    for chip in ("bk0", "bk1"):
        for reg in target_regs:
            rk = "0x%02X" % reg
            b = base_sig[chip][rk]
            v = var_sig[chip][rk]
            for phase_key, field in (("rx", "rx_last"), ("tx", "tx_last")):
                if b[field] != v[field]:
                    diffs.append({
                        "chip": chip,
                        "phase": phase_key,
                        "reg": rk,
                        "base": b[field],
                        "observed": v[field],
                    })
            if b["distinct"] != v["distinct"] and not any(
                d["chip"] == chip and d["reg"] == rk for d in diffs
            ):
                diffs.append({
                    "chip": chip,
                    "phase": "any",
                    "reg": rk,
                    "base": b["distinct"],
                    "observed": v["distinct"],
                })
    return diffs


def run_variant(image: str, spi_path: str, name: str, seconds: float, ptt: bool,
                cal_base: int, cal_len: int, log_spi: bool = False, flash: str = ""):
    argv = [
        image,
        "--spi", spi_path,
        "--name", name,
        "--seconds", str(seconds),
        "--extra", "bk0 Trace true",
        "--extra", "bk1 Trace true",
    ]
    if flash:
        argv += ["--flash", flash]
    if log_spi:
        argv += [
            "--extra", "spi2.spiFlash TraceReads true",
            "--extra", "spi2.spiFlash TraceMin 0x%X" % cal_base,
            "--extra", "spi2.spiFlash TraceMax 0x%X" % (cal_base + cal_len - 1),
        ]
    if ptt:
        argv += [
            "--then", '0|board Set "E3" false',
            "--then", '1.0|board Set "E3" true',
            "--then", "0.5|",
        ]
    run.main(argv)
    log_path = os.path.join(EMU, "out", name, "renode.log")
    return parse_renode_log(log_path, cal_base, cal_len)


def fmt_hex(v) -> str:
    if v is None:
        return "-"
    if isinstance(v, list):
        return ", ".join("0x%04X" % x for x in v)
    return "0x%04X" % v


def render_markdown(result: dict) -> str:
    lines = [
        "# SPI Calibration to BK4829 Register Trace",
        "",
        "## Method & Run Command",
        "",
        "- Command: `%s`" % result["command"],
        "- Image: `%s`" % os.path.basename(result["image"]),
        "- Calibration window: `0x%06X`..`0x%06X` (%d bytes)" % (
            result["cal_base"], result["cal_base"] + result["cal_len"] - 1, result["cal_len"]),
        "- Synthetic calibration injected: `%s`" % result["synthetic_cal_used"],
        "- Base BK4829 writes captured: `%d` (TX phase present: `bk0=%s, bk1=%s`)" % (
            result["base_write_count"], result["tx_present"]["bk0"], result["tx_present"]["bk1"]),
        "- SPI calibration reads observed: `%d` byte(s) in `%d` range(s)%s" % (
            len(result.get("read_addrs", [])),
            len(result.get("read_ranges", [])),
            (" — " + ", ".join("`%s +%d`" % (r["addr"], r["len"]) for r in result["read_ranges"][:12]))
            if result.get("read_ranges") else "",
        ),
        "- Coarse blocks tested: `%d`, changed blocks: `%d`, fine byte runs: `%d`" % (
            len(result["coarse_blocks"]), len(result["changed_blocks"]), len(result["fine_results"])),
        "",
        "## Base Register Values",
        "",
        "| Chip | Reg | RX last | TX last | Distinct values |",
        "|---|---|---|---|---|",
    ]
    for chip in ("bk0", "bk1"):
        for rk, info in result["base_signature"][chip].items():
            lines.append("| %s | `%s` | `%s` | `%s` | `%s` |" % (
                chip, rk, fmt_hex(info["rx_last"]), fmt_hex(info["tx_last"]),
                fmt_hex(info["distinct"]) if info["distinct"] else "-"))
    lines += [
        "",
        "## REG_37 Observed Values (RX / TX)",
        "",
        "| Chip | RX distinct | TX distinct |",
        "|---|---|---|",
    ]
    for chip in ("bk0", "bk1"):
        r37 = result["reg37"][chip]
        lines.append("| %s | `%s` | `%s` |" % (
            chip,
            fmt_hex(r37["rx_distinct"]) if r37["rx_distinct"] else "-",
            fmt_hex(r37["tx_distinct"]) if r37["tx_distinct"] else "-"))
    lines += [
        "",
        "## Differential Mapping (SPI Offset -> BK4829 Register)",
        "",
    ]
    if result["mapping"]:
        lines += [
            "| Chip | Phase | Reg | Base | SPI Offsets (XOR 0x01) | Observed Values |",
            "|---|---|---|---|---|---|",
        ]
        for row in result["mapping"]:
            offs = ", ".join("`0x%06X`" % o for o in row["offsets"])
            obs = ", ".join("`0x%06X -> %s`" % (c["offset"], fmt_hex(c["observed"])) for c in row["changes"])
            lines.append("| %s | %s | `%s` | `%s` | %s | %s |" % (
                row["chip"], row["phase"], row["reg"], fmt_hex(row["base"]), offs, obs))
    else:
        lines.append("No target BK4829 register changed under XOR 0x01 perturbation in the tested window.")
    lines += [
        "",
        "## Caveats",
        "",
        "- Base SPI calibration uses a synthetic stand-in sector when the input image is erased (`0xFF`).",
        "- Only the default boot channel/band and a single PTT cycle are exercised.",
        "- Perturbation flips bit 0 (`XOR 0x01`); a firmware may fall back to defaults if checksums/bounds fail.",
        "- All values are observed inside the emulator, not measured on physical hardware.",
        "",
    ]
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("image", help="plain application binary (mcu.bin)")
    ap.add_argument("--spi", default="", help="base SPI image (default: spi.img next to image)")
    ap.add_argument("--cal-base", type=lambda s: int(s, 0), default=0xF000)
    ap.add_argument("--cal-len", type=lambda s: int(s, 0), default=0x300)
    ap.add_argument("--seconds", type=float, default=3.0)
    ap.add_argument("--ptt", action="store_true", help="hold PTT for 1.0 s after boot, then release for 0.5 s")
    ap.add_argument("--regs", default=DEFAULT_REGS, help="comma-separated BK4829 register numbers")
    ap.add_argument("--flash", default="", help="SPI flash profile passed to run.py (w25q128, zbit4m)")
    ap.add_argument("--jobs", type=int, default=3)
    ap.add_argument("--all-blocks", action="store_true", help="test all 16-byte blocks even if TraceReads narrows the range")
    ap.add_argument("--work", default=os.path.join(ROOT, "work", "caltrace"))
    ap.add_argument("--report", default="", help="write Markdown report to this path")
    ap.add_argument("--json", default="", help="write JSON results to this path")
    a = ap.parse_args()

    target_regs = parse_regs(a.regs)
    if 0x37 not in target_regs:
        target_regs.append(0x37)

    spi_src = a.spi or os.path.join(os.path.dirname(os.path.abspath(a.image)), "spi.img")
    if not os.path.isfile(spi_src):
        sys.exit("SPI image not found: %s" % spi_src)

    os.makedirs(a.work, exist_ok=True)
    base_bytes = bytearray(open(spi_src, "rb").read())
    synthetic_used = False
    if all(b == 0xFF for b in base_bytes[a.cal_base:a.cal_base + a.cal_len]):
        base_bytes[make_calibration.CAL:make_calibration.CAL + 0x1000] = make_calibration.sector()
        synthetic_used = True
    base_spi = os.path.join(a.work, "base.img")
    open(base_spi, "wb").write(base_bytes)

    # Phase 0: base run
    with contextlib.redirect_stdout(io.StringIO()):
        base_writes, read_addrs, read_ranges = run_variant(
            a.image, base_spi, "caltrace-base", a.seconds, a.ptt, a.cal_base, a.cal_len, log_spi=True, flash=a.flash
        )
    base_sig = build_signature(base_writes, target_regs)
    base_phases = split_phases(base_writes)
    tx_present = {c: len(base_phases[c]["tx"]) > 0 for c in ("bk0", "bk1")}
    print("Base run: %d BK writes, TX present=%s, SPI cal reads logged=%d byte(s) (%d range(s))" % (
        len(base_writes), tx_present, len(read_addrs), len(read_ranges)), flush=True)

    # Select 16-byte blocks overlapping logged reads (fallback to all blocks if none logged or --all-blocks)
    nblocks = (a.cal_len + 15) // 16
    if read_addrs and not a.all_blocks:
        coarse_blocks = sorted({(addr - a.cal_base) // 16 for addr in read_addrs})
    else:
        coarse_blocks = list(range(nblocks))
    print("Coarse pass: %d block(s) with %d worker(s)..." % (len(coarse_blocks), a.jobs), flush=True)

    def run_block(bidx: int):
        start = a.cal_base + bidx * 16
        end = min(a.cal_base + a.cal_len, start + 16)
        vbytes = bytearray(base_bytes)
        for off in range(start, end):
            vbytes[off] ^= 0x01
        vspi = os.path.join(a.work, "b%02d.img" % bidx)
        open(vspi, "wb").write(vbytes)
        writes, _, _ = run_variant(a.image, vspi, "caltrace-b%02d" % bidx, a.seconds, a.ptt, a.cal_base, a.cal_len, flash=a.flash)
        sig = build_signature(writes, target_regs)
        return bidx, diff_signatures(base_sig, sig, target_regs)

    real_out, sys.stdout = sys.stdout, io.StringIO()
    try:
        with ThreadPoolExecutor(a.jobs) as ex:
            coarse_res = list(ex.map(run_block, coarse_blocks))
    finally:
        sys.stdout = real_out

    changed_blocks = [(bidx, diffs) for bidx, diffs in coarse_res if diffs]
    print("Coarse pass done: %d/%d block(s) changed target registers: %s" % (
        len(changed_blocks), len(coarse_blocks), [b for b, _ in changed_blocks]), flush=True)

    # Fine pass: 16 single-byte variants per changed block
    fine_offsets = []
    for bidx, _ in changed_blocks:
        start = a.cal_base + bidx * 16
        end = min(a.cal_base + a.cal_len, start + 16)
        fine_offsets.extend(range(start, end))

    fine_results = []
    if fine_offsets:
        print("Fine pass: %d single-byte variant(s)..." % len(fine_offsets), flush=True)

        def run_byte(off: int):
            vbytes = bytearray(base_bytes)
            vbytes[off] ^= 0x01
            vspi = os.path.join(a.work, "off_%06X.img" % off)
            open(vspi, "wb").write(vbytes)
            writes, _, _ = run_variant(a.image, vspi, "caltrace-o%06X" % off, a.seconds, a.ptt, a.cal_base, a.cal_len, flash=a.flash)
            sig = build_signature(writes, target_regs)
            return off, diff_signatures(base_sig, sig, target_regs)

        real_out, sys.stdout = sys.stdout, io.StringIO()
        try:
            with ThreadPoolExecutor(a.jobs) as ex:
                for off, diffs in ex.map(run_byte, fine_offsets):
                    if diffs:
                        fine_results.append({"offset": off, "diffs": diffs})
        finally:
            sys.stdout = real_out
        print("Fine pass done: %d byte offset(s) changed target registers" % len(fine_results), flush=True)

    # Aggregate mapping by (chip, phase, reg)
    grouped = {}
    for item in fine_results:
        off = item["offset"]
        for d in item["diffs"]:
            key = (d["chip"], d["phase"], d["reg"])
            if key not in grouped:
                grouped[key] = {
                    "chip": d["chip"],
                    "phase": d["phase"],
                    "reg": d["reg"],
                    "base": d["base"],
                    "offsets": [],
                    "changes": [],
                }
            grouped[key]["offsets"].append(off)
            grouped[key]["changes"].append({"offset": off, "observed": d["observed"]})
    mapping = [grouped[k] for k in sorted(grouped.keys())]

    result = {
        "command": "python tools/caltrace.py " + " ".join(sys.argv[1:]),
        "image": os.path.abspath(a.image),
        "cal_base": a.cal_base,
        "cal_len": a.cal_len,
        "synthetic_cal_used": synthetic_used,
        "base_write_count": len(base_writes),
        "tx_present": tx_present,
        "read_addrs": read_addrs,
        "read_ranges": [{"addr": "0x%06X" % addr, "len": length} for addr, length in read_ranges],
        "target_regs": ["0x%02X" % r for r in target_regs],
        "base_signature": base_sig,
        "reg37": {c: base_sig[c]["0x37"] for c in ("bk0", "bk1")},
        "coarse_blocks": coarse_blocks,
        "changed_blocks": [{"block": b, "diffs": d} for b, d in changed_blocks],
        "fine_results": fine_results,
        "mapping": mapping,
    }

    if a.json:
        os.makedirs(os.path.dirname(os.path.abspath(a.json)), exist_ok=True)
        open(a.json, "w", encoding="utf-8").write(json.dumps(result, indent=2) + "\n")
        print("Wrote JSON -> %s" % a.json, flush=True)
    if a.report:
        os.makedirs(os.path.dirname(os.path.abspath(a.report)), exist_ok=True)
        open(a.report, "w", encoding="utf-8", newline="\n").write(render_markdown(result))
        print("Wrote report -> %s" % a.report, flush=True)

    print("CALTRACE DONE: %d mapped (chip, phase, reg) entries" % len(mapping), flush=True)


if __name__ == "__main__":
    main()
