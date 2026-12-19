#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Cortex-M4 crash / HardFault diagnostic analyzer for Radtel RT-950 Pro firmware.

    python tools/crash_report.py work/myfw/mcu.bin [--elf build/myfw.elf] [--spi FILE] [--boot] [--seconds 2.0] [--json]

Reads Cortex-M4 SCB fault registers (ICSR, CFSR, HFSR, MMFAR, BFAR), unwinds the
stacked exception frame (R0-R3, R12, LR, PC, xPSR), decodes fault bits, and
symbolizes faulting addresses using arm-none-eabi-addr2line when --elf is given.
"""
import argparse
import glob
import json
import os
import shutil
import socket
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
EMU = os.path.join(ROOT, "emu")
if EMU not in sys.path:
    sys.path.insert(0, EMU)

EXCEPTION_NAMES = {
    0: "Thread",
    2: "NMI",
    3: "HardFault",
    4: "MemManage",
    5: "BusFault",
    6: "UsageFault",
    11: "SVCall",
    12: "DebugMon",
    14: "PendSV",
    15: "SysTick",
}

CFSR_BITS = [
    # MMFSR (0..7)
    (0, "IACCVIOL"),
    (1, "DACCVIOL"),
    (3, "MUNSTKERR"),
    (4, "MSTKERR"),
    (5, "MLSPERR"),
    (7, "MMARVALID"),
    # BFSR (8..15)
    (8, "IBUSERR"),
    (9, "PRECISERR"),
    (10, "IMPRECISERR"),
    (11, "UNSTKERR"),
    (12, "STKERR"),
    (13, "LSPERR"),
    (15, "BFARVALID"),
    # UFSR (16..31)
    (16, "UNDEFINSTR"),
    (17, "INVSTATE"),
    (18, "INVPC"),
    (19, "NOCP"),
    (24, "UNALIGNED"),
    (25, "DIVBYZERO"),
]

HFSR_BITS = [
    (1, "VECTTBL"),
    (30, "FORCED"),
    (31, "DEBUGEVT"),
]


def _to_int(s: str) -> int:
    s = s.strip().strip('"')
    return int(s, 16) if s.lower().startswith("0x") else int(s)


def decode_icsr(icsr: int) -> dict:
    v = icsr & 0x1FF
    if v in EXCEPTION_NAMES:
        name = EXCEPTION_NAMES[v]
    elif v >= 16:
        name = "IRQ%d" % (v - 16)
    else:
        name = "EXC%d" % v
    return {
        "vectactive": v,
        "exception": name,
        "in_fault": v in (3, 4, 5, 6),
    }


def decode_cfsr(cfsr: int) -> list:
    return [name for bit, name in CFSR_BITS if (cfsr >> bit) & 1]


def decode_hfsr(hfsr: int) -> list:
    return [name for bit, name in HFSR_BITS if (hfsr >> bit) & 1]


def find_addr2line() -> str:
    found = shutil.which("arm-none-eabi-addr2line")
    if found:
        return found
    for env in ("ProgramFiles(x86)", "ProgramFiles"):
        base = os.environ.get(env, "")
        if not base:
            continue
        matches = sorted(
            glob.glob(os.path.join(base, "Arm GNU Toolchain*", "*", "bin", "arm-none-eabi-addr2line.exe")),
            reverse=True,
        )
        if matches:
            return matches[0]
    return ""


def symbolize(elf: str, addrs: list) -> dict:
    if not elf or not os.path.isfile(elf):
        return {}
    a2l = find_addr2line()
    if not a2l:
        return {}
    uniq = []
    for a in addrs:
        val = int(a) & 0xFFFFFFFE
        if val and val not in uniq:
            uniq.append(val)
    if not uniq:
        return {}
    cmd = [a2l, "-e", elf, "-f", "-C"] + ["0x%08X" % a for a in uniq]
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    except Exception:
        return {}
    if p.returncode != 0:
        return {}
    lines = [l.strip() for l in p.stdout.splitlines()]
    out = {}
    for i, a in enumerate(uniq):
        if i * 2 + 1 < len(lines):
            fn = lines[i * 2]
            loc = lines[i * 2 + 1]
            if fn != "??" or loc != "??:0":
                out["0x%08X" % a] = "%s @ %s" % (fn, loc)
    return out


def _read_u32(mon, addr: int) -> int:
    s = mon.do("sysbus ReadDoubleWord 0x%08X" % addr).strip()
    return _to_int(s) if s else 0


def _read_frame(mon, sp: int) -> dict:
    def valid_frame(base: int):
        if not (0x20000000 <= base <= 0x20037FE0):
            return None
        words = [_read_u32(mon, base + i * 4) for i in range(8)]
        pc_w, xpsr_w = words[6], words[7]
        if (xpsr_w & 0x01000000) != 0 and (0x08000000 <= pc_w < 0x08100000):
            return {
                "frame_sp": "0x%08X" % base,
                "r0": "0x%08X" % words[0],
                "r1": "0x%08X" % words[1],
                "r2": "0x%08X" % words[2],
                "r3": "0x%08X" % words[3],
                "r12": "0x%08X" % words[4],
                "lr": "0x%08X" % words[5],
                "pc": "0x%08X" % words[6],
                "xpsr": "0x%08X" % words[7],
            }
        return None

    # Scan sp..sp+32 in case a C Fault_Handler pushed registers before spinning.
    for off in range(0, 36, 4):
        f = valid_frame(sp + off)
        if f is not None:
            return f
    return {}


def inspect_monitor(mon, elf: str = "") -> dict:
    pc = _to_int(mon.do("cpu PC"))
    sp = _to_int(mon.do("cpu GetRegister 13"))
    lr = _to_int(mon.do("cpu GetRegister 14"))
    halted = "true" in mon.do("cpu IsHalted").strip().lower()
    icsr = _read_u32(mon, 0xE000ED04)
    cfsr = _read_u32(mon, 0xE000ED28)
    hfsr = _read_u32(mon, 0xE000ED2C)
    mmfar = _read_u32(mon, 0xE000ED34)
    bfar = _read_u32(mon, 0xE000ED38)

    icsr_info = decode_icsr(icsr)
    cfsr_flags = decode_cfsr(cfsr)
    hfsr_flags = decode_hfsr(hfsr)
    faulted = icsr_info["in_fault"] or cfsr != 0 or hfsr != 0

    stacked = _read_frame(mon, sp) if faulted else {}
    addrs = [pc, lr]
    if stacked:
        addrs.append(_to_int(stacked["pc"]))
        addrs.append(_to_int(stacked["lr"]))
    syms = symbolize(elf, addrs) if elf else {}

    flags = hfsr_flags + cfsr_flags
    if faulted:
        parts = [icsr_info["exception"]]
        if flags:
            parts.append("[" + ", ".join(flags) + "]")
        if stacked:
            fpc = stacked["pc"]
            fpc_sym = syms.get("0x%08X" % (_to_int(fpc) & 0xFFFFFFFE))
            parts.append("faulting PC=%s%s" % (fpc, (" (" + fpc_sym + ")") if fpc_sym else ""))
        else:
            parts.append("PC=0x%08X" % pc)
        if "BFARVALID" in cfsr_flags:
            parts.append("BFAR=0x%08X" % bfar)
        if "MMARVALID" in cfsr_flags:
            parts.append("MMFAR=0x%08X" % mmfar)
        summary = " ".join(parts)
    else:
        summary = "no Cortex-M fault (mode=%s, CFSR=0x00000000)" % icsr_info["exception"]

    return {
        "faulted": faulted,
        "exception": icsr_info["exception"],
        "vectactive": icsr_info["vectactive"],
        "halted": halted,
        "pc": "0x%08X" % pc,
        "sp": "0x%08X" % sp,
        "lr": "0x%08X" % lr,
        "icsr": "0x%08X" % icsr,
        "cfsr": "0x%08X" % cfsr,
        "cfsr_flags": cfsr_flags,
        "hfsr": "0x%08X" % hfsr,
        "hfsr_flags": hfsr_flags,
        "mmfar": "0x%08X" % mmfar,
        "bfar": "0x%08X" % bfar,
        "stacked": stacked,
        "symbols": syms,
        "summary": summary,
    }


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("image", help="raw firmware mcu.bin path")
    ap.add_argument("--elf", default="", help="optional matching ELF with debug symbols")
    ap.add_argument("--spi", default="", help="optional SPI flash image")
    ap.add_argument("--flash", choices=["w25q128", "zbit4m"], default="w25q128")
    ap.add_argument("--boot", action="store_true", help="start from the stock bootloader")
    ap.add_argument("--seconds", type=float, default=2.0)
    ap.add_argument("--name", default="crash-report")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    import run  # noqa: E402
    from webui import Monitor  # noqa: E402

    mport = _free_port()
    argv = [a.image, "--name", a.name, "--serve", str(mport), "--flash", a.flash]
    if a.spi:
        argv += ["--spi", a.spi]
    if a.boot:
        argv.append("--boot")
    proc = run.main(argv)
    try:
        mon = Monitor(mport)
        mon.do('emulation RunFor "%s"' % a.seconds)
        rep = inspect_monitor(mon, elf=a.elf)
        try:
            mon.do("quit")
        except Exception:
            pass
    finally:
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()

    if a.json:
        print(json.dumps(rep, indent=2))
    else:
        print("CRASH REPORT: %s" % rep["summary"])
        print("  mode=%s halted=%s PC=%s SP=%s LR=%s" % (
            rep["exception"], rep["halted"], rep["pc"], rep["sp"], rep["lr"]))
        print("  ICSR=%s CFSR=%s HFSR=%s MMFAR=%s BFAR=%s" % (
            rep["icsr"], rep["cfsr"], rep["hfsr"], rep["mmfar"], rep["bfar"]))
        if rep["stacked"]:
            st = rep["stacked"]
            print("  stacked @ %s: R0=%s R1=%s R2=%s R3=%s" % (st["frame_sp"], st["r0"], st["r1"], st["r2"], st["r3"]))
            print("    R12=%s LR=%s PC=%s xPSR=%s" % (st["r12"], st["lr"], st["pc"], st["xpsr"]))
        if rep["symbols"]:
            for addr, sym in rep["symbols"].items():
                print("  sym %s -> %s" % (addr, sym))
    sys.exit(1 if rep["faulted"] else 0)


if __name__ == "__main__":
    main()
