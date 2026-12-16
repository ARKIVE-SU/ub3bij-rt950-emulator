# SPDX-License-Identifier: 0BSD
"""Append a dummy SSB patch bundle to a PocketFox application image, for the emulator only.

The real SSB patch is Silicon Labs code and is never shipped here. This writes a stand-in with the same outer
form, so PocketFox takes its real SSB path in the emulator (POWER_UP with PATCH, then the records):
  bundle = "PFXSSB01", length u32 LE, CRC-32 (zlib) u32 LE, SHA-256 (32 bytes), zeros up to 64 bytes, patch
  patch  = 8-byte records; the first starts with 0x15 (PATCH_ARGS), the rest with 0x16 (PATCH_DATA)
  place  = the first 1 KB boundary after the program; 0xFF fills the gap
Facts on the form: PocketFox src/drivers/ssbpatch.c (GPL-3.0, read for facts only). The record bytes after the
command byte are a counter: they mean nothing to a real chip, so never flash this image to a radio.

    python tools/make_dummy_ssbpatch.py work/pocketfox-rt950pro-0.9.5/mcu.bin work/pocketfox-ssb/mcu.bin
"""
import argparse
import hashlib
import struct
import zlib
from pathlib import Path

MAGIC = b"PFXSSB01"
HEADER = 64
BLOCK = 1024


def dummy_patch(records):
    out = bytearray()
    for i in range(records):
        out.append(0x15 if i == 0 else 0x16)
        out += struct.pack("<I", i) + bytes(3)
    return bytes(out)


def bundle(patch):
    head = MAGIC + struct.pack("<II", len(patch), zlib.crc32(patch)) + hashlib.sha256(patch).digest()
    return head + bytes(HEADER - len(head)) + patch


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("image")
    ap.add_argument("out")
    ap.add_argument("--records", type=int, default=600, help="number of 8-byte records, 500..2048")
    a = ap.parse_args()
    if not 500 <= a.records <= 2048:
        ap.error("records must be 500..2048 (PocketFox accepts 4000..16384 bytes)")
    img = Path(a.image).read_bytes()
    prog = img.rstrip(b"\xFF")
    at = -(-len(prog) // BLOCK) * BLOCK
    out = prog + b"\xFF" * (at - len(prog)) + bundle(dummy_patch(a.records))
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_bytes(out)
    print("%s: %d bytes, dummy SSB bundle at offset 0x%X (%d records)" % (a.out, len(out), at, a.records))


if __name__ == "__main__":
    main()
