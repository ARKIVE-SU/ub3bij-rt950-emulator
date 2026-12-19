#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Clean-room KISS TNC framing and AX.25 UI APRS probe (pure Python stdlib).

    python tools/kiss_probe.py --port 9950 --send --src UB3BIJ-7 --dst APZ950 --path WIDE1-1,WIDE2-1 \\
        --info "!5545.00N/03737.00E>KISS test"
    python tools/kiss_probe.py --port 9950 [--monitor 1350] --listen --seconds 3

Works against an emulator running with --uart4-port or --bt-port.
"""
import argparse
import os
import socket
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "emu"))

FEND = 0xC0
FESC = 0xDB
TFEND = 0xDC
TFESC = 0xDD


def kiss_encode(payload: bytes, cmd: int = 0x00) -> bytes:
    out = bytearray([FEND, cmd & 0xFF])
    for b in payload:
        if b == FEND:
            out.extend((FESC, TFEND))
        elif b == FESC:
            out.extend((FESC, TFESC))
        else:
            out.append(b)
    out.append(FEND)
    return bytes(out)


def kiss_decode_stream(data: bytes) -> list:
    frames = []
    for chunk in data.split(bytes([FEND])):
        if not chunk:
            continue
        raw = bytearray()
        i = 0
        n = len(chunk)
        valid = True
        while i < n:
            b = chunk[i]
            if b == FESC:
                i += 1
                if i >= n:
                    valid = False
                    break
                if chunk[i] == TFEND:
                    raw.append(FEND)
                elif chunk[i] == TFESC:
                    raw.append(FESC)
                else:
                    valid = False
                    break
            else:
                raw.append(b)
            i += 1
        if valid and len(raw) >= 1:
            frames.append((raw[0], bytes(raw[1:])))
    return frames


def _encode_call(call_ssid: str, last: bool = False) -> bytes:
    parts = call_ssid.strip().upper().split("-", 1)
    call = parts[0]
    ssid = int(parts[1]) if len(parts) == 2 and parts[1] else 0
    if not (0 <= ssid <= 15):
        raise ValueError("SSID out of range: %r" % (call_ssid,))
    out = bytearray((ord(c) << 1) & 0xFE for c in call.ljust(6)[:6])
    out.append(0x60 | ((ssid & 0x0F) << 1) | (1 if last else 0))
    return bytes(out)


def _decode_call(raw7: bytes) -> tuple:
    call = "".join(chr((b >> 1) & 0x7F) for b in raw7[:6]).strip()
    ssid = (raw7[6] >> 1) & 0x0F
    last = bool(raw7[6] & 0x01)
    s = ("%s-%d" % (call, ssid)) if ssid else call
    return s, last


def encode_ax25_ui_nofcs(src: str, info: str, dst: str = "APZ950", path: str = "WIDE1-1") -> bytes:
    addrs = [dst, src]
    if path.strip():
        addrs.extend(p.strip() for p in path.split(",") if p.strip())
    frame = bytearray()
    for i, addr in enumerate(addrs):
        frame.extend(_encode_call(addr, last=(i == len(addrs) - 1)))
    frame.append(0x03)
    frame.append(0xF0)
    frame.extend(info.encode("utf-8"))
    return bytes(frame)


def decode_ax25_ui_nofcs(frame: bytes):
    if len(frame) < 16:
        return None
    addrs = []
    off = 0
    while off + 7 <= len(frame):
        cs, last = _decode_call(frame[off:off + 7])
        addrs.append(cs)
        off += 7
        if last:
            break
    if len(addrs) < 2 or off + 2 > len(frame):
        return None
    ctrl = frame[off]
    pid = frame[off + 1]
    info = frame[off + 2:].decode("utf-8", errors="replace")
    dst = addrs[0]
    src = addrs[1]
    path = addrs[2:]
    hdr = src + ">" + dst + ("," + ",".join(path) if path else "")
    return {
        "src": src,
        "dst": dst,
        "path": path,
        "control": ctrl,
        "pid": pid,
        "info": info,
        "tnc2": "%s:%s" % (hdr, info),
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, required=True, help="TCP port from --uart4-port or --bt-port")
    ap.add_argument("--monitor", type=int, default=0, help="optional Renode monitor TCP port")
    ap.add_argument("--send", action="store_true", help="send one KISS AX.25 UI APRS frame")
    ap.add_argument("--listen", action="store_true", help="listen for KISS frames and print decoded TNC2 lines")
    ap.add_argument("--seconds", type=float, default=3.0, help="seconds to listen (default 3.0)")
    ap.add_argument("--src", default="UB3BIJ-7")
    ap.add_argument("--dst", default="APZ950")
    ap.add_argument("--path", default="WIDE1-1")
    ap.add_argument("--info", default="!5545.00N/03737.00E>RT-950 Pro Emu")
    a = ap.parse_args()

    mon = None
    if a.monitor:
        from webui import Monitor
        mon = Monitor(a.monitor)

    sock = socket.create_connection((a.host, a.port), timeout=10.0)
    sock.settimeout(0.2)
    try:
        if a.send:
            ax = encode_ax25_ui_nofcs(a.src, a.info, dst=a.dst, path=a.path)
            pkt = kiss_encode(ax, cmd=0x00)
            sock.sendall(pkt)
            print("Sent KISS frame (%d bytes): %s>%s%s:%s" % (
                len(pkt), a.src, a.dst, ("," + a.path if a.path else ""), a.info))
        if a.listen or not a.send:
            buf = bytearray()
            elapsed = 0.0
            t0 = time.time()
            while (elapsed if mon else (time.time() - t0)) < a.seconds:
                if mon:
                    mon.do('emulation RunFor "0.1"')
                    elapsed += 0.1
                try:
                    chunk = sock.recv(4096)
                    if chunk:
                        buf.extend(chunk)
                except socket.timeout:
                    pass
            frames = kiss_decode_stream(bytes(buf))
            print("Received %d KISS frame(s) (%d raw bytes)" % (len(frames), len(buf)))
            for cmd, payload in frames:
                dec = decode_ax25_ui_nofcs(payload) if cmd == 0x00 else None
                if dec:
                    print("  cmd=0x%02X %s" % (cmd, dec["tnc2"]))
                else:
                    print("  cmd=0x%02X hex=%s" % (cmd, payload.hex()))
    finally:
        sock.close()


if __name__ == "__main__":
    main()
