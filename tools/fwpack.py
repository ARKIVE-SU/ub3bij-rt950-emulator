#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Pack a raw RT-950 Pro application image (linked at 0x08003000) into a .btf file.

    python tools/fwpack.py build/mcu.bin build/firmware.btf [--key 32_HEX_CHARS] [--stamp-tag]

Inverse of tools/fwunpack.py (format facts: 0x000-0x3FF plain, 0x400-0x7FF key block,
0x800..last_plain XORed with rotated 16-byte key, final 1 KB block plain).
"""
import argparse
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import fwunpack  # noqa: E402

BLOCK = fwunpack.BLOCK
MODEL_TAG = b"RT-950      "


def image_to_btf(img: bytes, key: bytes = b"\x00" * 16, stamp_tag: bool = False) -> bytes:
    if len(key) != 16:
        raise ValueError("key must be exactly 16 bytes (got %d)" % len(key))
    if not img:
        raise ValueError("image is empty")
    padded = bytearray(img)
    rem = len(padded) % BLOCK
    if rem:
        padded.extend(b"\xFF" * (BLOCK - rem))
    if stamp_tag:
        if len(padded) < 2 * BLOCK:
            padded.extend(b"\xFF" * (2 * BLOCK - len(padded)))
        padded[0x3E0:0x3E0 + len(MODEL_TAG)] = MODEL_TAG
        padded[0x7E0:0x7E0 + len(MODEL_TAG)] = MODEL_TAG

    buf = bytearray(padded[:BLOCK] + key + b"\xFF" * (BLOCK - 16) + padded[BLOCK:])
    ks = fwunpack.expand_key(key)
    last_plain = (-(-len(buf) // BLOCK) - 1) * BLOCK
    for i in range(2 * BLOCK, last_plain):
        k = ks[i % 128]
        p = buf[i]
        if p not in (0x00, 0xFF, k, k ^ 0xFF):
            buf[i] = p ^ k
    return bytes(buf)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("input", help="raw application binary (linked at 0x08003000)")
    ap.add_argument("output", help="output .btf path")
    ap.add_argument("--key", default="00" * 16, help="16-byte encryption key as 32 hex chars (default: all zeros)")
    ap.add_argument("--stamp-tag", action="store_true", help="write 'RT-950      ' model tags at offsets 0x3E0 and 0x7E0")
    ap.add_argument("--no-check", action="store_true", help="skip image header validation and round-trip check")
    a = ap.parse_args()

    key = bytes.fromhex(a.key)
    img = open(a.input, "rb").read()
    btf = image_to_btf(img, key=key, stamp_tag=a.stamp_tag)
    unpacked, out_key = fwunpack.btf_to_image(btf)

    if not a.no_check:
        if out_key != key:
            raise SystemExit("internal error: key round-trip mismatch")
        expected = bytearray(img)
        if a.stamp_tag:
            if len(expected) < 2 * BLOCK:
                expected.extend(b"\xFF" * (2 * BLOCK - len(expected)))
            expected[0x3E0:0x3E0 + len(MODEL_TAG)] = MODEL_TAG
            expected[0x7E0:0x7E0 + len(MODEL_TAG)] = MODEL_TAG
        if unpacked[:len(expected)] != bytes(expected):
            raise SystemExit("internal error: BTF round-trip payload mismatch")
        desc = fwunpack.describe(unpacked)
        if desc["problems"]:
            for p in desc["problems"]:
                print("PROBLEM:", p)
            raise SystemExit("image validation failed (use --no-check to write anyway)")

    os.makedirs(os.path.dirname(os.path.abspath(a.output)), exist_ok=True)
    with open(a.output, "wb") as f:
        f.write(btf)
    print("Wrote %s (%d bytes, key=%s)" % (a.output, len(btf), key.hex()))


if __name__ == "__main__":
    main()
