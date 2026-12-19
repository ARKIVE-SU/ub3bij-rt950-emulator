#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Export and compare BK4829 register traces (real hardware vs emulator).

    # Export a Renode trace (from bk0/bk1 Trace true) to portable CSV:
    python tools/trace_diff.py emu/out/run1/renode.log --writes-only --export-csv work/run1.csv

    # Compare a real-radio logic analyzer capture (CSV/JSON) with an emulator log:
    python tools/trace_diff.py hardware.csv emu/out/run1/renode.log \\
        --writes-only --ignore-regs 0x67,0x65,0x63,0x02,0x0C \\
        --markdown work/diff.md --json work/diff.json --fail-on-diff
"""
import argparse
import csv
import difflib
import json
import os
import re
import sys

RENODE_RE = re.compile(r"\b(bk[01]):\s+BK (read|write)\s+0x([0-9A-Fa-f]{2})\s*=\s*0x([0-9A-Fa-f]{4})")


def _norm_chip(s: str) -> str:
    v = s.strip().lower()
    if v in ("0", "bk0", "vhf", "chip0"):
        return "bk0"
    if v in ("1", "bk1", "uhf", "chip1"):
        return "bk1"
    return v


def _norm_op(s: str) -> str:
    v = s.strip().lower()
    if v in ("r", "rd", "read"):
        return "read"
    if v in ("w", "wr", "write"):
        return "write"
    return v


def _parse_int(s) -> int:
    if isinstance(s, int):
        return s
    return int(str(s).strip(), 0)


def parse_reg_set(spec: str) -> set:
    out = set()
    for part in (spec or "").split(","):
        p = part.strip()
        if p:
            out.add(int(p, 0) & 0x7F)
    return out


def load_trace(path: str, chip_filter: str = "all", writes_only: bool = False, ignore_regs=None) -> list:
    """Load BK4829 events as [(chip, op, reg, value), ...] from Renode log, CSV, or JSON."""
    ignore = set(ignore_regs) if ignore_regs else set()
    raw = open(path, "r", encoding="utf-8", errors="replace").read()
    stripped = raw.lstrip()
    events = []

    if RENODE_RE.search(raw):
        for m in RENODE_RE.finditer(raw):
            events.append((m.group(1), m.group(2), int(m.group(3), 16), int(m.group(4), 16)))
    elif stripped.startswith("[") or stripped.startswith("{"):
        data = json.loads(raw)
        if isinstance(data, dict):
            data = data.get("events", [])
        for row in data:
            chip = _norm_chip(str(row["chip"]))
            op = _norm_op(str(row["op"]))
            reg = _parse_int(row["reg"]) & 0x7F
            val = _parse_int(row["value"]) & 0xFFFF
            events.append((chip, op, reg, val))
    else:
        reader = csv.reader(line for line in raw.splitlines() if line.strip() and not line.strip().startswith("#"))
        for row in reader:
            cols = [c.strip() for c in row]
            if len(cols) < 4:
                continue
            low0 = cols[0].lower()
            if low0 in ("chip", "time", "timestamp", "t", "ts"):
                continue
            if len(cols) >= 5 and _norm_chip(cols[1]) in ("bk0", "bk1"):
                chip_s, op_s, reg_s, val_s = cols[1], cols[2], cols[3], cols[4]
            else:
                chip_s, op_s, reg_s, val_s = cols[0], cols[1], cols[2], cols[3]
            chip = _norm_chip(chip_s)
            op = _norm_op(op_s)
            if chip not in ("bk0", "bk1") or op not in ("read", "write"):
                continue
            events.append((chip, op, _parse_int(reg_s) & 0x7F, _parse_int(val_s) & 0xFFFF))

    filtered = []
    for chip, op, reg, val in events:
        if chip_filter != "all" and chip != chip_filter:
            continue
        if writes_only and op != "write":
            continue
        if reg in ignore:
            continue
        filtered.append((chip, op, reg, val))
    return filtered


def _reg_summary(events: list) -> dict:
    # Prefer writes if present; otherwise summarize all ops.
    use = [e for e in events if e[1] == "write"] or events
    out = {}
    for chip, _op, reg, val in use:
        key = (chip, reg)
        out.setdefault(key, []).append(val)
    return {
        key: {"last": vals[-1], "distinct": sorted(set(vals)), "count": len(vals)}
        for key, vals in out.items()
    }


def _fmt_ev(ev: tuple) -> str:
    return "%s %s 0x%02X = 0x%04X" % ev


def compare_traces(a: list, b: list, max_hunks: int = 20) -> dict:
    sa = _reg_summary(a)
    sb = _reg_summary(b)
    all_keys = sorted(set(sa.keys()) | set(sb.keys()))
    reg_diffs = []
    for chip, reg in all_keys:
        va = sa.get((chip, reg))
        vb = sb.get((chip, reg))
        if va != vb:
            reg_diffs.append({
                "chip": chip,
                "reg": "0x%02X" % reg,
                "a_last": ("0x%04X" % va["last"]) if va else None,
                "b_last": ("0x%04X" % vb["last"]) if vb else None,
                "a_distinct": ["0x%04X" % x for x in va["distinct"]] if va else [],
                "b_distinct": ["0x%04X" % x for x in vb["distinct"]] if vb else [],
                "a_count": va["count"] if va else 0,
                "b_count": vb["count"] if vb else 0,
            })

    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    hunks = []
    first_idx = None
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        if first_idx is None:
            first_idx = i1
        if len(hunks) < max_hunks:
            hunks.append({
                "op": tag,
                "a_range": [i1, i2],
                "b_range": [j1, j2],
                "a_sample": [_fmt_ev(x) for x in a[i1:min(i2, i1 + 5)]],
                "b_sample": [_fmt_ev(x) for x in b[j1:min(j2, j1 + 5)]],
            })

    return {
        "count_a": len(a),
        "count_b": len(b),
        "identical": a == b,
        "similarity": round(sm.ratio(), 6),
        "register_diffs": reg_diffs,
        "first_diff_index": first_idx,
        "sequence_hunks": hunks,
    }


def export_csv(events: list, out_path: str) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    with open(out_path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["chip", "op", "reg", "value"])
        for chip, op, reg, val in events:
            w.writerow([chip, op, "0x%02X" % reg, "0x%04X" % val])


def render_markdown(diff: dict, label_a: str, label_b: str) -> str:
    lines = [
        "# BK4829 Trace Diff",
        "",
        "- Trace A: `%s` (%d events)" % (label_a, diff["count_a"]),
        "- Trace B: `%s` (%d events)" % (label_b, diff["count_b"]),
        "- Identical: `%s`" % diff["identical"],
        "- Sequence similarity: `%.2f%%`" % (diff["similarity"] * 100.0),
        "- Register summary diffs: `%d`" % len(diff["register_diffs"]),
        "- First divergence index: `%s`" % (diff["first_diff_index"] if diff["first_diff_index"] is not None else "-"),
        "",
    ]
    if diff["register_diffs"]:
        lines += [
            "## Register Differences",
            "",
            "| Chip | Reg | A last | B last | A distinct | B distinct |",
            "|---|---|---|---|---|---|",
        ]
        for d in diff["register_diffs"]:
            lines.append("| %s | `%s` | `%s` | `%s` | `%s` | `%s` |" % (
                d["chip"], d["reg"],
                d["a_last"] or "-", d["b_last"] or "-",
                ", ".join(d["a_distinct"]) or "-", ", ".join(d["b_distinct"]) or "-"))
        lines.append("")
    if diff["sequence_hunks"]:
        lines += ["## Sequence Hunks", ""]
        for h in diff["sequence_hunks"]:
            lines.append("### `%s` A[%d:%d] vs B[%d:%d]" % (
                h["op"], h["a_range"][0], h["a_range"][1], h["b_range"][0], h["b_range"][1]))
            for s in h["a_sample"]:
                lines.append("- A: `%s`" % s)
            for s in h["b_sample"]:
                lines.append("- B: `%s`" % s)
            lines.append("")
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("trace_a", help="first trace (Renode log, CSV, or JSON)")
    ap.add_argument("trace_b", nargs="?", default="", help="second trace to compare against")
    ap.add_argument("--export-csv", default="", help="export trace_a to portable CSV")
    ap.add_argument("--chip", choices=["all", "bk0", "bk1"], default="all")
    ap.add_argument("--writes-only", action="store_true")
    ap.add_argument("--ignore-regs", default="", help="comma-separated volatile register numbers to skip")
    ap.add_argument("--markdown", default="", help="write Markdown diff report")
    ap.add_argument("--json", default="", help="write JSON diff report")
    ap.add_argument("--fail-on-diff", action="store_true", help="exit 1 if traces differ")
    a = ap.parse_args()

    ignore = parse_reg_set(a.ignore_regs)
    ev_a = load_trace(a.trace_a, chip_filter=a.chip, writes_only=a.writes_only, ignore_regs=ignore)

    if a.export_csv:
        export_csv(ev_a, a.export_csv)
        print("Exported %d events -> %s" % (len(ev_a), a.export_csv))
        if not a.trace_b:
            return
    elif not a.trace_b:
        ap.error("provide trace_b to compare, or pass --export-csv")

    ev_b = load_trace(a.trace_b, chip_filter=a.chip, writes_only=a.writes_only, ignore_regs=ignore)
    diff = compare_traces(ev_a, ev_b)

    print("TRACE DIFF: A=%d B=%d identical=%s similarity=%.2f%% reg_diffs=%d first_diff=%s" % (
        diff["count_a"], diff["count_b"], diff["identical"],
        diff["similarity"] * 100.0, len(diff["register_diffs"]),
        diff["first_diff_index"] if diff["first_diff_index"] is not None else "-"))
    for d in diff["register_diffs"][:10]:
        print("  %s %s: A=%s B=%s" % (d["chip"], d["reg"], d["a_last"], d["b_last"]))

    if a.json:
        os.makedirs(os.path.dirname(os.path.abspath(a.json)), exist_ok=True)
        open(a.json, "w", encoding="utf-8").write(json.dumps(diff, indent=2) + "\n")
    if a.markdown:
        os.makedirs(os.path.dirname(os.path.abspath(a.markdown)), exist_ok=True)
        open(a.markdown, "w", encoding="utf-8", newline="\n").write(
            render_markdown(diff, os.path.basename(a.trace_a), os.path.basename(a.trace_b)))

    if a.fail_on_diff and not diff["identical"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
