#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Read the settings and channels of an RT-950 Pro on stock firmware over Bluetooth. No cable. Reads only.

    pip install bleak
    python tools/ble_backup.py --scan                    # list radios nearby (Bluetooth on in the radio's menu)
    python tools/ble_backup.py --out my-radio.bin        # read twice, compare, save
    python tools/ble_backup.py --tcp 9951 --out emu.bin  # the same against the emulator (run.py --bt-port 9951)

Two files come out. OUT is what the vendor app's own "read from radio" gives (45,056 bytes: channels, VFOs, settings,
DTMF, APRS), so it holds your callsign and channels: keep it private. OUT.cal is the flash at 0x00E000-0x00FFFF
(8 KB): the radio's band permissions and its calibration. It is not a full flash dump: fonts and voice are not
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
MODEL = (READ, 0xE000, 0x1000)             # which bands this radio may use, written at the factory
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

    async def read(self, timeout, label, have):
        """Read everything not yet in `have` (address -> block), so a dropped link can go on where it stopped."""
        segments = SEGMENTS + [MODEL, CALIBRATION]
        total = sum(s[2] for s in segments)
        for cmd, start, length in segments:
            for addr in range(start, start + length, 128):
                if (cmd, addr) in have:
                    continue
                head = bytes((cmd, addr >> 8, addr & 0xFF, 128))
                for attempt in range(3):
                    self.buf.clear()
                    await self.send(head)
                    try:
                        block = await self.take(132, timeout)
                        if block[:4] == head:
                            break
                    except TimeoutError as e:
                        if attempt == 2:
                            raise TimeoutError("%s, at 0x%04X" % (e, addr))
                else:
                    raise RuntimeError("wrong answer at 0x%04X" % addr)
                have[cmd, addr] = block[4:] if start == 0xF000 else unmask(block[4:])
                print("\r%s: %3d%%" % (label, 100 * 128 * len(have) // total), end="", flush=True)
        print()
        return b"".join(have[c, a] for c, start, n in segments for a in range(start, start + n, 128))


async def back_up(session, args, done):
    """One connection's worth of work. `done` keeps the blocks of both readings between connections."""
    await session.open(args.timeout)
    try:
        first = await session.read(args.timeout, "reading", done[0])
        second = first if args.once else await session.read(args.timeout, "checking", done[1])
    finally:
        try:
            await session.send(b"E")          # leave programming mode
            await asyncio.sleep(0.3)
        except Exception:                     # the link is gone already
            pass
    if first != second:
        bad = sum(a != b for a, b in zip(first, second))
        sys.exit("two readings differ in %d bytes; nothing saved, move closer and try again" % bad)
    cut = len(first) - MODEL[2] - CALIBRATION[2]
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
        await back_up(session, args, ({}, {}))
    finally:
        task.cancel()
        writer.close()


async def find(args, scanner):
    print("looking for the radio...")
    seen = await scanner.discover(timeout=10, return_adv=True)
    radios = [(d, a) for d, a in seen.values()
              if any((a.local_name or d.name or "").lower().startswith(n) for n in NAMES)]
    for d, a in radios:
        print("  %s  %s  %d dBm%s" % (d.address, a.local_name or d.name, a.rssi,
                                      " (weak: put the radio closer)" if a.rssi < -70 else ""))
    if args.address:
        radios = [r for r in radios if r[0].address.lower() == args.address.lower()]
    if not radios:
        raise RuntimeError("no radio found (%d other devices). Is Bluetooth ON in its menu, and is the phone app closed?" % len(seen))
    if len(radios) > 1 and not args.scan:
        sys.exit("several radios: pick one with --address")
    return radios[0][0]


async def over_ble(args):
    try:
        from bleak import BleakClient, BleakScanner
        from bleak.exc import BleakError
    except ImportError:
        sys.exit("needs the bleak package: pip install bleak")
    if args.scan:
        await find(args, BleakScanner)
        return
    done = ({}, {})
    for attempt in range(1, args.tries + 1):
        try:
            async with BleakClient(await find(args, BleakScanner), timeout=20) as client:

                async def send(data):
                    for i in range(0, len(data), 20):
                        await client.write_gatt_char(DATA_CHAR, data[i:i + 20], response=False)
                        await asyncio.sleep(0.01)

                session = Session(send, args.verbose)
                await client.start_notify(DATA_CHAR, lambda _, data: session.feed(data))
                # unlocks the module's data channel; byte 4 picks its UART rate (2: 115200, what stock listens at)
                token = b"????\x02" + bytes(random.randrange(99) for _ in range(15))
                await client.write_gatt_char(INIT_CHAR, token, response=True)
                await asyncio.sleep(1.5)
                await back_up(session, args, done)
                return
        except (asyncio.TimeoutError, TimeoutError, RuntimeError, BleakError, OSError) as e:
            print("\nconnection %d of %d: %s" % (attempt, args.tries, e or type(e).__name__))
            await asyncio.sleep(5)
    raise RuntimeError("gave up after %d connections; nothing saved" % args.tries)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--scan", action="store_true", help="only list radios nearby")
    ap.add_argument("--address", help="pick one of several radios")
    ap.add_argument("--tcp", type=int, help="talk to the emulator's --bt-port instead of Bluetooth")
    ap.add_argument("--out", help="file to save (must not exist)")
    ap.add_argument("--once", action="store_true", help="don't read a second time to compare")
    ap.add_argument("--tries", type=int, default=8, help="connections to make; each goes on where the last stopped")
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
    except (asyncio.TimeoutError, TimeoutError, RuntimeError) as e:
        sys.exit("\nfailed: %s" % e)


if __name__ == "__main__":
    main()
