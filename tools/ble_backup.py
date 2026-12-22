#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Read the settings and channels of an RT-950 Pro on stock firmware over Bluetooth. No cable. Reads only.

    pip install bleak
    python tools/ble_backup.py --scan                    # list radios nearby (Bluetooth on in the radio's menu)
    python tools/ble_backup.py --out my-radio.bin        # read twice, compare, save
    python tools/ble_backup.py --tcp 9951 --out emu.bin  # the same against the emulator (run.py --bt-port 9951)

Two files come out. OUT is what the vendor app's own "read from radio" gives (45,056 bytes: channels, VFOs, settings,
DTMF, APRS), so it holds your callsign and channels: keep it private. OUT.cal is the radio's calibration (4 KB, the
flash at 0x00F000, sent as it is, without the session cipher). It is not a full flash dump: fonts and voice are not
in it. Checked against stock V0.27 in the emulator. The script has no write command at all.

Our own code; the protocol facts come from bartasx/Radtel-RT-950-PRO-bluetooth-reverse-engineering (MIT).
"""
import argparse
import asyncio
import hashlib
import os
import random
import sys

INIT_CHAR = "0000ff31-0000-1000-8000-00805f9b34fb"
DATA_CHAR = "0000ffe1-0000-1000-8000-00805f9b34fb"
NAMES = ("walkie-talkie", "rt-950", "radtel")
READ, READ_ALT = 0x52, 0x54
SEGMENTS = [(READ, 0x0000, 0x2300), (READ, 0x2380, 0x5880), (READ, 0x8000, 0x80), (READ, 0x9000, 0x80),
            (READ, 0xA000, 0x3300), (READ_ALT, 0x0000, 0x80)]
CALIBRATION = (READ, 0xF000, 0x1000)
KEY = b"BHT "          # session key 0: selector 0x10, all indexes 0


def unmask(data):
    """The session cipher: XOR, except bytes that are 00/FF or would become so, and spaces in the key."""
    out = bytearray(data)
    for i, b in enumerate(data):
        k = KEY[i % 4]
        if k != 0x20 and b not in (0, 0xFF, k, k ^ 0xFF):
            out[i] = b ^ k
    return bytes(out)


class Session:
    """One read session over any byte pipe: send(data) coroutine, feed(data) called with what arrives."""

    def __init__(self, send, verbose=False):
        self.send, self.verbose = send, verbose
        self.buf, self.more = bytearray(), asyncio.Event()

    def feed(self, data):
        if self.verbose:
            print("  <", bytes(data).hex())
        self.buf += data
        self.more.set()

    async def take(self, n, timeout):
        end = asyncio.get_running_loop().time() + timeout
        while len(self.buf) < n:
            left = end - asyncio.get_running_loop().time()
            if left <= 0:
                raise TimeoutError("the radio sent %d of %d bytes" % (len(self.buf), n))
            self.more.clear()
            try:
                await asyncio.wait_for(self.more.wait(), left)
            except asyncio.TimeoutError:
                pass
        out = bytes(self.buf[:n])
        del self.buf[:n]
        return out

    async def ack(self, data, timeout):
        self.buf.clear()
        await self.send(data)
        if await self.take(1, timeout) != b"\x06":
            raise RuntimeError("no acknowledgement to %r" % data[:14])

    async def open(self, timeout):
        await self.ack(b"PROGRAMBT9000U", timeout)
        await self.send(b"F")
        await self.take(16, timeout)
        await self.send(b"M")
        await self.take(1, timeout)
        await asyncio.sleep(0.5)
        self.buf.clear()                      # the model name's length differs between firmwares; it isn't needed
        await self.ack(b"SEND\x10" + bytes(20), timeout)

    async def read(self, timeout, label):
        segments = SEGMENTS + [CALIBRATION]
        total, done, out = sum(s[2] for s in segments), 0, bytearray()
        for cmd, start, length in segments:
            for addr in range(start, start + length, 128):
                head = bytes((cmd, addr >> 8, addr & 0xFF, 128))
                for attempt in range(3):
                    self.buf.clear()
                    await self.send(head)
                    try:
                        block = await self.take(132, timeout)
                        if block[:4] == head:
                            break
                    except TimeoutError:
                        if attempt == 2:
                            raise
                else:
                    raise RuntimeError("wrong answer at 0x%04X" % addr)
                out += block[4:] if start == 0xF000 else unmask(block[4:])
                done += 128
                print("\r%s: %3d%%" % (label, 100 * done // total), end="", flush=True)
        print()
        return bytes(out)


async def back_up(session, args):
    await session.open(args.timeout)
    try:
        first = await session.read(args.timeout, "reading")
        second = first if args.once else await session.read(args.timeout, "checking")
    finally:
        await session.send(b"E")              # leave programming mode
        await asyncio.sleep(0.3)
    if first != second:
        bad = sum(a != b for a, b in zip(first, second))
        raise RuntimeError("two readings differ in %d bytes; nothing saved, move closer and try again" % bad)
    cut = len(first) - CALIBRATION[2]
    for path, data in ((args.out, first[:cut]), (args.out + ".cal", first[cut:])):
        with open(path, "xb") as f:
            f.write(data)
        print("saved %s: %d bytes, sha256 %s" % (path, len(data), hashlib.sha256(data).hexdigest()))


async def over_tcp(args):
    reader, writer = await asyncio.open_connection("127.0.0.1", args.tcp)

    async def send(data):
        writer.write(data)
        await writer.drain()

    session = Session(send, args.verbose)

    async def pump():
        while data := await reader.read(4096):
            session.feed(data)

    task = asyncio.create_task(pump())
    try:
        await back_up(session, args)
    finally:
        task.cancel()
        writer.close()


async def over_ble(args):
    try:
        from bleak import BleakClient, BleakScanner
    except ImportError:
        sys.exit("needs the bleak package: pip install bleak")
    print("looking for the radio...")
    seen = await BleakScanner.discover(timeout=10, return_adv=True)
    radios = [(d, a) for d, a in seen.values()
              if any((a.local_name or d.name or "").lower().startswith(n) for n in NAMES)]
    for d, a in radios:
        print("  %s  %s  %d dBm" % (d.address, a.local_name or d.name, a.rssi))
    if args.address:
        radios = [r for r in radios if r[0].address.lower() == args.address.lower()]
    if not radios:
        sys.exit("no radio found (%d other devices). Is Bluetooth ON in its menu, and is the phone app closed?" % len(seen))
    if args.scan:
        return
    if len(radios) > 1:
        sys.exit("several radios: pick one with --address")
    async with BleakClient(radios[0][0], timeout=20) as client:

        async def send(data):
            for i in range(0, len(data), 20):
                await client.write_gatt_char(DATA_CHAR, data[i:i + 20], response=False)
                await asyncio.sleep(0.01)

        session = Session(send, args.verbose)
        await client.start_notify(DATA_CHAR, lambda _, data: session.feed(data))
        # unlocks the module's data channel; byte 4 picks its UART rate (2: 115200, what stock listens at)
        await client.write_gatt_char(INIT_CHAR, b"????\x02" + bytes(random.randrange(99) for _ in range(15)), response=True)
        await asyncio.sleep(1.5)
        await back_up(session, args)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scan", action="store_true", help="only list radios nearby")
    ap.add_argument("--address", help="pick one of several radios")
    ap.add_argument("--tcp", type=int, help="talk to the emulator's --bt-port instead of Bluetooth")
    ap.add_argument("--out", help="file to save (must not exist)")
    ap.add_argument("--once", action="store_true", help="don't read a second time to compare")
    ap.add_argument("--timeout", type=float, default=8.0, help="seconds to wait for each answer")
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args(argv)
    if not args.scan:
        if not args.out:
            ap.error("--out FILE or --scan")
        for path in (args.out, args.out + ".cal"):
            if os.path.exists(path):
                ap.error("%s exists already" % path)
    try:
        asyncio.run(over_tcp(args) if args.tcp else over_ble(args))
    except (TimeoutError, RuntimeError) as e:
        sys.exit("\nfailed: %s" % e)


if __name__ == "__main__":
    main()
