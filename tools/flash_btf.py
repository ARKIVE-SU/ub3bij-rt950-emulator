#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Flash or probe the emulated RT-950 Pro stock bootloader over UART4 TCP (--boot --uart4-port).

    # Probe only (holds side keys PA12+PE5 via monitor, checks 0x0A probe + 0x02 model):
    python tools/flash_btf.py --port 9950 --monitor 1350 --probe-only --quit

    # Flash a .btf file in 1 KB blocks (cmd 0x04 count, cmd 0x03 blocks, cmd 0x45 reset):
    python tools/flash_btf.py --port 9950 --monitor 1350 --btf firmware.btf --quit

Our own clean-room implementation of the RT-950 Pro bootloader UART4 framing (facts only).
"""
import argparse
import os
import socket
import struct
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "emu"))

MODEL = b"RT-950      "
ACK = 0x06


def crc16_ccitt(data: bytes) -> int:
    crc = 0
    for b in data:
        crc ^= b << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if (crc & 0x8000) else (crc << 1) & 0xFFFF
    return crc


def build_frame(cmd: int, seq: int = 0, payload: bytes = b"") -> bytes:
    body = struct.pack(">BHH", cmd & 0xFF, seq & 0xFFFF, len(payload)) + payload
    crc = crc16_ccitt(body)
    return b"\xAA" + body + struct.pack(">H", crc) + b"\x55"


def parse_reply(frame: bytes):
    if len(frame) != 9 or frame[0] != 0xAA or frame[8] != 0x55:
        raise ValueError("bad bootloader reply framing: %s" % frame.hex())
    body = frame[1:6]
    got_crc = struct.unpack(">H", frame[6:8])[0]
    exp_crc = crc16_ccitt(body)
    if got_crc != exp_crc:
        raise ValueError("bad bootloader reply CRC: got 0x%04X expected 0x%04X" % (got_crc, exp_crc))
    cmd = body[0]
    status = body[2]
    return cmd, status


class BootClient:
    def __init__(self, port: int, monitor_port: int = 0, host: str = "127.0.0.1"):
        self.mon = None
        if monitor_port:
            from webui import Monitor  # noqa: E402
            self.mon = Monitor(monitor_port)
            # Hold both side keys (PA12 and PE5, active-low) so the stock bootloader enters UPDATE mode.
            self.mon.do('board Set "E5" false')
            self.mon.do('board Set "A12" false')
            self.mon.do('emulation RunFor "0.6"')
            self.mon.do('board Set "E5" true')
            self.mon.do('board Set "A12" true')
            self.mon.do('emulation RunFor "0.1"')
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

    def send_cmd(self, cmd: int, seq: int = 0, payload: bytes = b"", retries: int = 80, slice_s: float = 0.05):
        frame = build_frame(cmd, seq, payload)
        self.sock.sendall(frame)
        for _ in range(retries):
            if len(self.buf) >= 9:
                raw = bytes(self.buf[:9])
                del self.buf[:9]
                return parse_reply(raw)
            self._pump(slice_s)
        raise TimeoutError("cmd 0x%02X seq %d: got %d/9 bytes (%s)" % (cmd, seq, len(self.buf), self.buf.hex()))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, required=True, help="TCP port from --uart4-port")
    ap.add_argument("--monitor", type=int, default=0, help="Renode monitor TCP port (from --serve)")
    ap.add_argument("--btf", help=".btf firmware file to flash in 1 KB blocks")
    ap.add_argument("--probe-only", action="store_true", help="only run 0x0A probe and 0x02 model check")
    ap.add_argument("--quit", action="store_true", help="send 'quit' to Renode monitor when done")
    a = ap.parse_args()

    client = BootClient(a.port, a.monitor, a.host)
    try:
        # 1. Probe (0x0A)
        cmd, st = client.send_cmd(0x0A)
        if st != ACK:
            sys.exit("probe 0x0A failed: status 0x%02X" % st)
        print("Probe 0x0A: ACK (0x06)")

        # 2. Model check (0x02)
        cmd, st = client.send_cmd(0x02, payload=MODEL)
        if st != ACK:
            sys.exit("model 0x02 failed: status 0x%02X" % st)
        print("Model 0x02 ('RT-950      '): ACK (0x06)")

        if a.btf and not a.probe_only:
            data = open(a.btf, "rb").read()
            if len(data) % 1024 != 0:
                data += b"\xFF" * (1024 - (len(data) % 1024))
            total_blocks = len(data) // 1024
            if total_blocks < 2:
                sys.exit("BTF file too short (%d blocks)" % total_blocks)
            blk_count = total_blocks - 1
            cmd, st = client.send_cmd(0x04, payload=struct.pack(">H", blk_count))
            if st != ACK:
                sys.exit("count 0x04 (%d) failed: status 0x%02X" % (blk_count, st))
            print("Count 0x04 (%d blocks, %d total w/ key block): ACK (0x06)" % (blk_count, total_blocks))

            for seq in range(total_blocks):
                blk = data[seq * 1024:(seq + 1) * 1024]
                cmd, st = client.send_cmd(0x03, seq=seq, payload=blk)
                if st != ACK:
                    sys.exit("block 0x03 seq=%d failed: status 0x%02X" % (seq, st))
                if seq == 0 or seq == total_blocks - 1 or (seq + 1) % 16 == 0:
                    print("Block %d/%d: ACK (0x06)" % (seq + 1, total_blocks))

            cmd, st = client.send_cmd(0x45)
            print("Finish 0x45 (reset): %s" % ("ACK (0x06)" if st == ACK else "0x%02X" % st))
            if client.mon:
                print("flashCtrl Erases:", client.mon.do("flashCtrl Erases").strip())
    finally:
        if a.quit and client.mon:
            try:
                client.mon.s.send(b"quit\n")
            except OSError:
                pass
        client.close()


if __name__ == "__main__":
    main()
