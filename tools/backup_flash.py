#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Put a backup of a stock RT-950 Pro into an SPI flash image FOR THE EMULATOR, to see that radio's channels and settings.

    python tools/backup_flash.py BACKUP SPI_IN SPI_OUT

BACKUP is what tools/ble_backup.py saves (45,056 bytes). SPI_IN is any flash image stock runs with; SPI_OUT must not exist.

Channels lie in the flash as in the backup. Three groups of settings are logs: a sector opens with a bitmap (one bit
cleared per record used), then come equal records, each ending in a CRC-16/XMODEM; the last one counts. Worked out by
comparing backups with the emulator's flash on stock V0.29. Don't write such an image to a radio.
"""
import argparse
import binascii

PLAIN = [(0x0000, 0x2300), (0x2380, 0x5880), (0xA000, 0x3300)]
# in the backup, sector, first record, bytes of settings, bytes under the CRC, where the CRC is
LOGS = [(0x7B80, 0x8000, 0x8072, 96, 96, 96), (0x7C00, 0x9000, 0x9070, 94, 94, 94),
        (0xAF80, 0x10000, 0x10088, 126, 121, 126)]
PLAIN_AT = [0x0000, 0x2300, 0x7C80]
SIZE = 45056


def put(flash, backup):
    if len(backup) != SIZE:
        raise ValueError("%d bytes: a backup made by ble_backup.py has %d" % (len(backup), SIZE))
    out = bytearray(flash)
    out[0:0xE000] = b"\xff" * 0xE000
    out[0x10000:0x11000] = b"\xff" * 0x1000
    for (addr, n), at in zip(PLAIN, PLAIN_AT):
        out[addr:addr + n] = backup[at:at + n]
    for at, sector, first, n, covered, crc_at in LOGS:
        if not backup[at:at + n].strip(b"\xff"):            # nothing there: stock then takes its defaults
            continue
        out[sector] = 0xFE
        out[first:first + n] = backup[at:at + n]
        crc = binascii.crc_hqx(bytes(out[first:first + covered]), 0)
        out[first + crc_at:first + crc_at + 2] = crc.to_bytes(2, "little")
    return bytes(out)


def first_channels(flash):
    """An empty flash image with three channels in it: BARA makes none itself and shows only "Empty"."""
    import channels
    if flash[:0xB000].strip(b"\xff"):
        return flash
    rows = [{"Location": str(n), "Name": name, "Frequency": mhz, "Mode": "FM"} for n, (name, mhz) in
            enumerate((("EMU 2M", "145.210000"), ("EMU 70CM", "433.500000"), ("CALL 2M", "145.500000")), 1)]
    return put(flash, channels.apply(b"\xff" * SIZE, rows)[0])


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("backup")
    ap.add_argument("spi_in")
    ap.add_argument("spi_out")
    a = ap.parse_args()
    with open(a.backup, "rb") as f, open(a.spi_in, "rb") as g:
        try:
            data = put(g.read(), f.read())
        except ValueError as e:
            raise SystemExit("%s: %s" % (a.backup, e))
    with open(a.spi_out, "xb") as f:
        f.write(data)


if __name__ == "__main__":
    main()
