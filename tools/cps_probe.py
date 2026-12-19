#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""CPS protocol probe for an RT-950 Pro running in the emulator (over --uart4-port or --bt-port).

    # Against a running webui.py --uart4-port 9950:
    python tools/cps_probe.py --port 9950 --read 0xF200

    # Against a headless run.py --serve 1350 --uart4-port 9950 (advances virtual time automatically):
    python tools/cps_probe.py --port 9950 --monitor 1350 --read 0xF200

Our own clean-room implementation of the RT-950 Pro CPS UART framing (facts only).
"""
import argparse
import socket
import struct
import sys
import time
import os

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "emu"))
from webui import Monitor  # noqa: E402

KEY0 = b"BHT "  # session key index 0 (used with selector 0x10 and all-zero payload)


def xor_block(data: bytes, key: bytes = KEY0) -> bytes:
    out = bytearray(len(data))
    for i, b in enumerate(data):
        k = key[i & 3]
        if k == 0x20 or b in (0x00, 0xFF, k, (~k) & 0xFF):
            out[i] = b
        else:
            out[i] = b ^ k
    return bytes(out)


class CpsClient:
    def __init__(self, port: int, monitor_port: int = 0, host: str = "127.0.0.1"):
        self.mon = Monitor(monitor_port) if monitor_port else None
        if self.mon:
            # Let firmware finish booting if it has not run yet.
            self.mon.do('emulation RunFor "3"')
        self.sock = socket.create_connection((host, port), timeout=10.0)
        self.sock.settimeout(0.2)
        self.buf = bytearray()

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    def _pump(self, slice_s: float = 0.05):
        if self.mon:
            self.mon.do('emulation RunFor "%s"' % slice_s)
        try:
            chunk = self.sock.recv(4096)
            if chunk:
                self.buf += chunk
        except socket.timeout:
            pass

    def read_exact(self, n: int, retries: int = 60, slice_s: float = 0.05) -> bytes:
        for _ in range(retries):
            if len(self.buf) >= n:
                out = bytes(self.buf[:n])
                del self.buf[:n]
                return out
            self._pump(slice_s)
        raise TimeoutError("wanted %d bytes, got %d (%s)" % (n, len(self.buf), self.buf.hex()))

    def send_and_read(self, payload: bytes, expect: int, retries: int = 60, slice_s: float = 0.05) -> bytes:
        self.sock.sendall(payload)
        return self.read_exact(expect, retries=retries, slice_s=slice_s)


def hexdump(data: bytes, base: int = 0) -> str:
    lines = []
    for off in range(0, len(data), 16):
        chunk = data[off:off + 16]
        hexpart = " ".join("%02X" % b for b in chunk)
        asc = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        lines.append("  %04X: %-47s  %s" % (base + off, hexpart, asc))
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, required=True, help="TCP port from --uart4-port or --bt-port")
    ap.add_argument("--monitor", type=int, default=0, help="optional Renode monitor TCP port (from --serve)")
    ap.add_argument("--read", type=lambda x: int(x, 0), default=0xF200, help="16-bit CPS address to read (default 0xF200)")
    ap.add_argument("--len", type=int, default=128, help="bytes to read (default 128)")
    ap.add_argument("--quit", action="store_true", help="send 'quit' to the Renode monitor when finished")
    a = ap.parse_args()

    client = CpsClient(a.port, a.monitor, a.host)
    try:
        # 1. Handshake
        ack = client.send_and_read(b"PROGRAMBT9000U", 1)
        if ack != b"\x06":
            sys.exit("handshake failed: got %s (expected 06)" % ack.hex())
        print("Handshake: ACK (0x06)")

        # 2. Band edges ('F' -> 16 bytes)
        edges = client.send_and_read(b"F", 16)
        print("Band edges (16 B): %s" % edges.hex())

        # 3. Model ('M' -> 12 bytes)
        model = client.send_and_read(b"M", 12)
        print("Model (12 B): %r" % model.decode("ascii", errors="replace"))

        # 4. Session key ('S' + 3 pad + selector 0x10 + 20 zero bytes -> 0x06)
        key_pkt = b"S" + b"\x00\x00\x00" + b"\x10" + (b"\x00" * 20)
        ack = client.send_and_read(key_pkt, 1)
        if ack != b"\x06":
            sys.exit("key select failed: got %s (expected 06)" % ack.hex())
        print("Session key 0: ACK (0x06)")

        # 5. Read block
        n = max(1, min(128, a.len))
        req = b"R" + struct.pack(">HB", a.read & 0xFFFF, n)
        resp = client.send_and_read(req, 4 + n)
        hdr, raw = resp[:4], resp[4:]
        data = raw if (a.read & 0xFFFF) >= 0xF000 else xor_block(raw)
        print("Read 0x%04X (%d B, hdr=%s):" % (a.read & 0xFFFF, n, hdr.hex()))
        print(hexdump(data, a.read & 0xFFFF))

        # 6. End session ('E' -> 0x06)
        ack = client.send_and_read(b"E", 1)
        print("End session: %s" % ("ACK (0x06)" if ack == b"\x06" else ack.hex()))
    finally:
        if a.quit and client.mon:
            try:
                client.mon.s.send(b"quit\n")
            except OSError:
                pass
        client.close()


if __name__ == "__main__":
    main()
