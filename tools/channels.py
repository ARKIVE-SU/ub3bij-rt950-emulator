#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Channels of an RT-950 Pro on stock firmware as a table: CHIRP's CSV, which most ham programs can read and write.

    python tools/ble_backup.py --out my-radio.bin                    # the radio's settings, read over Bluetooth
    python tools/channels.py read my-radio.bin channels.csv          # its channels as a table
    python tools/channels.py write my-radio.bin channels.csv new.bin # the table back into a copy; my-radio.bin stays
    python tools/channels.py send my-radio.bin new.bin --tcp 9951    # into the EMULATOR (emu/run.py --bt-port 9951)

`write` makes the channel list equal to the table: a channel that is not in the table is empty in the new file.
Everything else (settings, callsign, and what a CSV can't hold, such as the scrambler) stays as it was.
`send` writes the parts (128 channels each) that differ and reads them back. It first checks that the radio still holds
my-radio.bin's channels. If the link drops, run it again at once: until then up to 128 channels may be missing. `send new.bin my-radio.bin` undoes it. Nothing here writes to a real radio: `send` only connects
to this computer.

Our own code; the record's layout comes from bartasx/Radtel-RT-950-PRO-bluetooth-reverse-engineering (MIT), checked on
stock firmware in the emulator.
"""
import argparse
import asyncio
import csv
import io
import json
import os
import sys
from decimal import Decimal, InvalidOperation

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ble_backup

SIZE = sum(s[2] for s in ble_backup.SEGMENTS)
SLOTS = 960
SECTOR = 4096
HOLE = range(281, 285)                     # the vendor's program and ours skip 0x2300-0x237F
EMPTY = b"\xff" * 32
COLUMNS = ("Location Name Frequency Duplex Offset Tone rToneFreq cToneFreq DtcsCode DtcsPolarity RxDtcsCode CrossMode "
           "Mode TStep Skip Power Comment").split()
DCS = [int(c) for c in (
    "023 025 026 031 032 036 043 047 051 053 054 065 071 072 073 074 114 115 116 122 125 131 132 134 143 145 152 155 156 "
    "162 165 172 174 205 212 223 225 226 243 244 245 246 251 252 255 261 263 265 266 271 274 306 311 315 325 331 332 343 "
    "346 351 356 364 365 371 411 412 413 423 431 432 445 446 452 454 455 462 464 465 466 503 506 516 523 526 532 546 565 "
    "606 612 624 627 631 632 645 654 662 664 703 712 723 731 732 734 743 754").split()]
POWERS = ["High", "Medium", "Low"]
SCAN, TX_ON, NARROW, AM = 0x04, 0x02, 0x40, 0x01


def offset(n):
    """Where channel n (from 1) sits in a backup file."""
    addr = (n - 1) * 32
    return addr if addr < 0x2300 else addr - 0x80


def get_freq(b):
    digits = b[::-1].hex()
    return Decimal(int(digits)) / 100000 if digits.isdigit() else None


def put_freq(mhz):
    if not Decimal(1) <= mhz < 1000 or mhz * 100000 % 1:
        raise ValueError("frequency %s MHz" % mhz)
    return bytes.fromhex("%08d" % int(mhz * 100000))[::-1]


def get_tone(b):
    """None, ("Tone", Hz) or ("DTCS", code, polarity)."""
    v = b[0] | b[1] << 8
    if v in (0, 0xFFFF):
        return None
    if v <= 2 * len(DCS):
        return "DTCS", DCS[(v - 1) % len(DCS)], "NR"[(v - 1) // len(DCS)]
    return "Tone", Decimal(v) / 10


def put_tone(t):
    if t is None:
        return b"\0\0"
    if t[0] == "Tone":
        if not 60 <= t[1] <= 260:
            raise ValueError("tone %s Hz" % t[1])
        v = int(t[1] * 10)
    else:
        if t[1] not in DCS or t[2] not in ("N", "R"):
            raise ValueError("DCS code %s%s" % (t[1], t[2]))
        v = 1 + DCS.index(t[1]) + (len(DCS) if t[2] == "R" else 0)
    return bytes((v & 255, v >> 8))


def to_row(n, r):
    rx, tx = get_freq(r[:4]), get_freq(r[4:8])
    if not rx:
        return None
    flags = r[15]
    row = dict.fromkeys(COLUMNS, "")
    row.update(Location=n, Name=r[20:32].replace(b"\xff", b"").replace(b"\0", b"").decode("gb2312", "replace").strip(),
               Frequency="%.6f" % rx, Offset="0.000000", rToneFreq="88.5", cToneFreq="88.5", DtcsCode="023",
               DtcsPolarity="NN", RxDtcsCode="023", CrossMode="Tone->Tone", TStep="5.00",
               Mode="AM" if flags & AM else "NFM" if flags & NARROW else "FM",
               Skip="" if flags & SCAN else "S", Power=POWERS[min(r[14] & 15, 2)])
    if not flags & TX_ON:
        row["Duplex"] = "off"
        if tx and tx != rx:                    # the unused transmit frequency, as Ferrite Console keeps it too
            row["Offset"] = "%.6f" % tx
    elif tx and tx != rx:
        shift = tx - rx
        row["Duplex"], row["Offset"] = (("+" if shift > 0 else "-"), "%.6f" % abs(shift)) if abs(shift) <= 70 else \
                                       ("split", "%.6f" % tx)
    receive, send = get_tone(r[8:10]), get_tone(r[10:12])
    if send and send[0] == "Tone":
        row["rToneFreq"] = str(send[1])
    if receive and receive[0] == "Tone":
        row["cToneFreq"] = str(receive[1])
    if send and send[0] == "DTCS":
        row["DtcsCode"] = "%03d" % send[1]
    if receive and receive[0] == "DTCS":
        row["RxDtcsCode"] = "%03d" % receive[1]
    row["DtcsPolarity"] = "".join(t[2] if t and t[0] == "DTCS" else "N" for t in (send, receive))
    if send and not receive and send[0] == "Tone":
        row["Tone"] = "Tone"
    elif send and send == receive and send[0] == "Tone":
        row["Tone"] = "TSQL"
    elif send and receive and send[0] == receive[0] == "DTCS" and send[1] == receive[1]:
        row["Tone"] = "DTCS"
    elif send or receive:
        row["Tone"], row["CrossMode"] = "Cross", "%s->%s" % (send[0] if send else "", receive[0] if receive else "")
    return row


def number(text, default=None):
    try:
        return Decimal((text or "").strip().replace(",", ".") or default)
    except (InvalidOperation, TypeError):
        raise ValueError("not a number: %r" % text)


def tones(row):
    """(sent, received) by CHIRP's rules."""
    kind = row.get("Tone") or ""
    pol = (row.get("DtcsPolarity") or "NN").upper()
    if len(pol) != 2:
        raise ValueError("DtcsPolarity %r" % pol)
    code = int(number(row.get("DtcsCode"), "23"))
    rtone, ctone = number(row.get("rToneFreq"), "88.5"), number(row.get("cToneFreq"), "88.5")
    if kind == "":
        return None, None
    if kind == "Tone":
        return ("Tone", rtone), None
    if kind == "TSQL":
        return ("Tone", ctone), ("Tone", ctone)
    if kind == "DTCS":
        return ("DTCS", code, pol[0]), ("DTCS", code, pol[1])
    if kind == "Cross":
        send, arrow, receive = (row.get("CrossMode") or "").partition("->")
        if arrow and send in ("", "Tone", "DTCS") and receive in ("", "Tone", "DTCS"):
            rcode = int(number(row.get("RxDtcsCode"), str(code)))
            return ({"": None, "Tone": ("Tone", rtone), "DTCS": ("DTCS", code, pol[0])}[send],
                    {"": None, "Tone": ("Tone", ctone), "DTCS": ("DTCS", rcode, pol[1])}[receive])
        raise ValueError("CrossMode %r" % row.get("CrossMode"))
    raise ValueError("Tone %r" % kind)


def power(text):
    text = (text or "").strip()
    if not text:
        return 0
    for i, name in enumerate(POWERS):
        if text.lower() in (name.lower(), name[:3].lower(), name[0].lower()):
            return i
    watts = number(text.lower().rstrip("w").strip())
    return 0 if watts > 5 else 1 if watts >= 2 else 2


def to_record(row, old):
    """A row as 32 bytes. `old` is what the slot held: fields that a CSV doesn't have are kept from it."""
    r = bytearray(old if get_freq(old[:4]) else bytes(20) + b"\xff" * 12)
    rx = number(row["Frequency"])
    duplex, shift = (row.get("Duplex") or "").strip(), number(row.get("Offset"), "0")
    if duplex not in ("", "+", "-", "split", "off"):
        raise ValueError("Duplex %r" % duplex)
    if duplex == "" and (row.get("Offset") or "").strip()[:1] in ("+", "-") and shift:
        duplex = "-" if shift < 0 else "+"     # some programs put the direction into the number
    if duplex in ("+", "-"):
        shift = abs(shift)
    elif duplex == "off" and shift:            # a transmit frequency, or a shift left there
        shift = shift if shift > 70 or 0 < shift and abs(shift - rx) <= 70 else rx + shift
    tx = {"+": rx + shift, "-": rx - shift, "split": shift, "off": shift or rx}.get(duplex, rx)
    send, receive = tones(row)
    mode = (row.get("Mode") or "FM").strip().upper()
    if mode not in ("FM", "NFM", "AM"):
        raise ValueError("Mode %r: a stock channel is FM, NFM or AM" % mode)
    r[0:4], r[4:8], r[8:10], r[10:12] = put_freq(rx), put_freq(tx), put_tone(receive), put_tone(send)
    r[14] = r[14] & 0xF0 | power(row.get("Power"))
    keep = r[15] & (0xB8 | (NARROW if mode == "AM" else 0))
    r[15] = keep | (AM if mode == "AM" else NARROW if mode == "NFM" else 0) | \
        (0 if duplex == "off" else TX_ON) | (0 if (row.get("Skip") or "").strip() == "S" else SCAN)
    name = b""
    for ch in (row.get("Name") or "").strip():         # whole characters only: Cyrillic and Chinese take two bytes
        code = ch.encode("gb2312")
        if len(name) + len(code) > 12:
            break
        name += code
    r[20:32] = name.ljust(12, b"\xff")
    return bytes(r)


def load_backup(path):
    with open(path, "rb") as f:
        data = f.read()
    if len(data) != SIZE:
        sys.exit("%s: %d bytes, a backup made by ble_backup.py has %d" % (path, len(data), SIZE))
    return data


def rows_of(data):
    """The channels of a backup's bytes, as CSV rows."""
    if len(data) != SIZE:
        raise ValueError("%d bytes: a backup made by ble_backup.py has %d" % (len(data), SIZE))
    rows = [to_row(n, data[offset(n):offset(n) + 32]) for n in range(1, SLOTS + 1) if n not in HOLE]
    return [r for r in rows if r]


def csv_text(rows):
    f = io.StringIO()
    out = csv.DictWriter(f, COLUMNS, extrasaction="ignore", restval="")
    out.writeheader()
    out.writerows(rows)
    return f.getvalue()


def parse_csv(data):
    """CSV bytes -> rows. Also as Excel saves it where commas are decimal: semicolons and the Windows code page."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1251", "replace")
    head = text.split("\n", 1)[0]
    delimiter = max(",;\t", key=head.count)
    rows = [r for r in csv.DictReader(io.StringIO(text, newline=""), delimiter=delimiter) if any((v or "") for v in r.values() if isinstance(v, str))]
    if not rows or not {"Location", "Frequency"} <= set(rows[0]):
        raise ValueError("no channels, or not a CHIRP CSV (Location and Frequency are needed)")
    rows = [{k: v or "" for k, v in r.items() if isinstance(k, str)} for r in rows]
    if any(r["Location"].strip() == "0" for r in rows):      # CHIRP's own CSV files count from 0, the radio from 1
        for r in rows:
            if r["Location"].strip().isdigit():
                r["Location"] = str(int(r["Location"]) + 1)
    return rows


def apply(old_data, rows):
    """A backup's bytes with these channels -> (bytes, counts). ValueError tells everything that is wrong."""
    rows_of(old_data)
    data, new, wrong = bytearray(old_data), {}, []
    for line, row in enumerate(rows, 1):
        where = "row %d (channel %s)" % (line, row.get("Location"))
        try:
            n = int(row["Location"])
            if not 1 <= n <= SLOTS:
                raise ValueError("the radio has channels 1 to %d" % SLOTS)
            if n in HOLE:
                raise ValueError("channels 281 to 284 are skipped by the vendor's own program and by this one")
            if n in new:
                raise ValueError("this channel is there twice")
            new[n] = to_record(row, bytes(data[offset(n):offset(n) + 32]))
        except UnicodeEncodeError as e:
            wrong.append("%s: the radio has no letter %s" % (where, e.object))
        except (ValueError, TypeError, KeyError, ArithmeticError) as e:
            wrong.append("%s: %s" % (where, e))
    if wrong:
        raise ValueError("\n".join(wrong[:20]))
    count = {"total": len(new), "added": 0, "changed": 0, "removed": 0}
    for n in range(1, SLOTS + 1):
        if n in HOLE:
            continue
        old = bytes(data[offset(n):offset(n) + 32])
        used = bool(get_freq(old[:4]))
        if n not in new and not used:
            continue
        rec = new.get(n, EMPTY)
        count["added"] += n in new and not used
        count["removed"] += n not in new
        count["changed"] += n in new and used and rec != old
        data[offset(n):offset(n) + 32] = rec
    return bytes(data), count


def read(args):
    rows = rows_of(load_backup(args.backup))
    with open(args.csv, "x", encoding="utf-8-sig", newline="") as f:
        f.write(csv_text(rows))
    print("%d channels -> %s" % (len(rows), args.csv))


def write(args):
    with open(args.csv, "rb") as f:
        text = f.read()
    try:
        rows = parse_csv(text)
        data, count = apply(load_backup(args.backup), rows)
    except ValueError as e:
        sys.exit("nothing written: %s" % e)
    with open(args.out, "xb") as f:
        f.write(data)
    if any(not (row.get("Name") or "").isascii() for row in rows):
        print("note: names in letters other than English have not been checked on a real radio")
    print("%s: %d channels (%d new, %d changed, %d removed)" % ((args.out,) + tuple(count.values())))


async def ask(session, addr):
    """One 128-byte block of the channel memory, asked for again if the answer is late or garbled."""
    head = bytes((ble_backup.READ, addr >> 8, addr & 255, 128))
    for _ in range(3):
        session.buf.clear()
        await session.send(head)
        try:
            block = await session.take(132, 8)
        except TimeoutError:
            continue
        if block[:4] == head:
            return ble_backup.unmask(block[4:])
    raise TimeoutError("no answer at 0x%04X" % addr)


async def put(session, before, new, plan_path):
    """Write the 4 KB sectors whose channels differ, whole, and read them back.

    Stock erases a sector when its first block is written and writes the other blocks over what is there, so single
    blocks can't be changed. What the sectors must hold is saved in `plan_path` before the first write: after a dropped
    link the radio may have an erased sector, and the plan is then the only copy of what this program's files lack."""
    for attempt in range(5):                    # after a dropped link the radio still waits for the rest of a block
        try:
            await session.open(8)
            break
        except (TimeoutError, asyncio.TimeoutError, RuntimeError):
            if attempt == 4:
                raise
    try:
        if os.path.exists(plan_path):
            with open(plan_path, encoding="ascii") as f:
                plan = {int(k, 16): bytes.fromhex(v) for k, v in json.load(f).items()}
            print("going on with the unfinished writing of %s" % plan_path)
        else:
            plan = {}
            for sector in range(0, SLOTS * 32, SECTOR):
                blocks = [a for a in range(sector, min(sector + SECTOR, SLOTS * 32), 128) if a != 0x2300]
                where = {a: a if a < 0x2300 else a - 0x80 for a in blocks}
                if all(before[f:f + 128] == new[f:f + 128] for f in where.values()):
                    continue
                want = b""
                for a in range(sector, sector + SECTOR, 128):
                    now = await ask(session, a)
                    if a in where:
                        f = where[a]
                        if now not in (before[f:f + 128], new[f:f + 128]):
                            raise ValueError("the radio's channels are not those of the first file (at 0x%04X): "
                                             "read it again and make the new file from that" % a)
                        now = new[f:f + 128]
                    want += now
                plan[sector] = want
            with open(plan_path, "x", encoding="ascii") as f:
                json.dump({"%04X" % k: v.hex() for k, v in plan.items()}, f)
        for n, (sector, want) in enumerate(plan.items(), 1):
            blocks = [(a, want[a - sector:a - sector + 128]) for a in range(sector, sector + SECTOR, 128)]
            for _ in range(3):
                if [await ask(session, a) for a, _ in blocks] == [b for _, b in blocks]:
                    break
                for a, b in blocks:
                    await session.ack(bytes((0x57, a >> 8, a & 255, 128)) + ble_backup.unmask(b), 8)
            else:
                if [await ask(session, a) for a, _ in blocks] != [b for _, b in blocks]:
                    raise RuntimeError("the radio doesn't keep what was written at 0x%04X" % sector)
            print("part %d of %d is written and checked" % (n, len(plan)))
        os.remove(plan_path)
        print("the radio holds the new channels. Switch it off and on: until then it may show the old one.")
    finally:
        try:
            await session.send(b"E")
            await asyncio.sleep(0.5)
        except OSError:
            pass


def send(args):
    before, new = load_backup(args.before), load_backup(args.new)
    end = offset(SLOTS) + 32
    if before[end:] != new[end:]:
        sys.exit("the files differ outside the channels: make the new one with `write` from the first")
    if before == new:
        sys.exit("nothing to write: the files are the same")

    async def main():
        reader, writer = await asyncio.open_connection("127.0.0.1", args.tcp)

        async def out(x):
            writer.write(x)
            await writer.drain()

        session = ble_backup.Session(out)

        async def pump():
            while x := await reader.read(4096):
                session.feed(x)

        task = asyncio.create_task(pump())
        try:
            await put(session, before, new, args.new + ".plan")
        finally:
            task.cancel()
            writer.close()
    try:
        asyncio.run(main())
    except (TimeoutError, asyncio.TimeoutError, RuntimeError, OSError) as e:
        sys.exit("\nstopped: %s. Run the same command again: it goes on where it stopped." % e)
    except ValueError as e:
        sys.exit("nothing written: %s" % e)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="what", required=True)
    for name, files in (("read", ("backup", "csv")), ("write", ("backup", "csv", "out")), ("send", ("before", "new"))):
        p = sub.add_parser(name)
        for f in files:
            p.add_argument(f)
        if name == "send":
            p.add_argument("--tcp", type=int, default=9951)
    args = ap.parse_args()
    try:
        {"read": read, "write": write, "send": send}[args.what](args)
    except FileExistsError as e:
        sys.exit("%s is there already; give another name" % e.filename)


if __name__ == "__main__":
    main()
