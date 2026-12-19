#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Unpack RT-950 Pro firmware files for the emulator.

    python tools/fwunpack.py <file.btf|file.ffw> [-o OUTDIR] [--spi-size 16M]

Writes into OUTDIR (default: work/<name>/):
  mcu.bin   plain application image, linked at 0x08003000
  spi.img   SPI flash image (0xFF, with any .ffw spi/*.bin placed at their addresses)
  info.json what was found: size, vectors, model tag, Ferrite build, etc.

BTF format (PROVENANCE: format facts from FerriteFW/ferrite tools/btf.py, PolyForm NC):
  0x000-0x3FF  image 0x000-0x3FF in plain text (vector table, model tag at 0x3E0)
  0x400-0x7FF  key block (first 16 bytes = key); not part of the image
  0x800-       image 0x400 onward, XORed with the expanded key at (file offset % 128),
               skipping bytes equal to 0x00, 0xFF, the key byte or its complement;
               the file's last 1 KB block is plain.
"""
import argparse
import hashlib
import io
import json
import os
import struct
import sys
import zipfile

APP_BASE = 0x08003000
BLOCK = 0x400


def rotl8(v, n):
    n %= 8
    return ((v << n) | (v >> (8 - n))) & 0xFF if n else v


def expand_key(key):
    # row r: bytes 0-7 rotated left r bits, bytes 8-15 rotated right r bits (= left 8-r)
    return bytes(rotl8(key[i], r if i < 8 else 8 - r) for r in range(8) for i in range(16))


def btf_to_image(btf):
    if len(btf) < 2 * BLOCK:
        raise ValueError("file too short to be a BTF")
    key = btf[BLOCK:BLOCK + 16]
    ks = expand_key(key)
    buf = bytearray(btf)
    last_plain = (-(-len(buf) // BLOCK) - 1) * BLOCK
    for i in range(2 * BLOCK, last_plain):
        k = ks[i % 128]
        p = buf[i]
        if p not in (0x00, 0xFF, k, k ^ 0xFF):
            buf[i] = p ^ k
    return bytes(buf[:BLOCK] + buf[2 * BLOCK:]), key


def parse_size(s):
    s = s.upper()
    mul = {"K": 1 << 10, "M": 1 << 20}.get(s[-1], 1)
    return int(s[:-1] if s[-1] in "KM" else s, 0) * mul


def describe(img):
    sp, reset = struct.unpack_from("<II", img, 0)
    info = {
        "size": len(img),
        "sha256": hashlib.sha256(img).hexdigest(),
        "initial_sp": f"0x{sp:08X}",
        "reset": f"0x{reset:08X}",
        "model_tag": img[0x3E0:0x3EC].decode("latin1"),
        "boot_tag": img[0x7E0:0x7EC].decode("latin1") if len(img) >= 0x7EC else "",
        "ferrite": b"Ferrite terminal" in img,
    }
    problems = []
    if sp & 0x2FFE0000 != 0x20000000:
        problems.append("initial SP outside RAM")
    if not reset & 1 or not APP_BASE <= (reset & ~1) < APP_BASE + len(img):
        problems.append("reset vector not a Thumb address inside the image")
    if info["model_tag"] != "RT-950      ":
        problems.append("no RT-950 model tag at 0x3E0 (wrong key or not an RT-950 file)")
    if info["boot_tag"] != "RT-950      ":
        problems.append("no RT-950 boot tag at 0x7E0 (stock bootloader checks 0x080037E0)")
    info["problems"] = problems
    return info


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("file")
    ap.add_argument("-o", "--out")
    ap.add_argument("--spi-size", default="16M", help="SPI flash size (default 16M)")
    ap.add_argument("--inspect", action="store_true", help="inspect .ffw/.btf/.bin without writing files")
    ap.add_argument("--json", action="store_true", help="print JSON metadata (with --inspect)")
    a = ap.parse_args()

    name = os.path.splitext(os.path.basename(a.file))[0]
    out = a.out or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "work", name)
    meta = {"source": os.path.abspath(a.file)}

    data = open(a.file, "rb").read()
    spi = None if a.inspect else bytearray(b"\xFF" * parse_size(a.spi_size))

    if data[:2] == b"PK":
        meta["format"] = "ffw"
        z = zipfile.ZipFile(io.BytesIO(data))
        manifest = json.loads(z.read("manifest.json"))
        meta["manifest"] = {k: v for k, v in manifest.items() if k != "files"}
        btf = None
        for f in manifest["files"]:
            blob = z.read(f["file"])
            if f["target"] == "mcu":
                btf = blob
            elif f["target"] == "spi" and spi is not None:
                spi[f["addr"]:f["addr"] + len(blob)] = blob
        if btf is None:
            sys.exit("no mcu file in the .ffw manifest")
        meta["spi_files"] = [{"file": f["file"], "addr": hex(f["addr"])} for f in manifest["files"] if f["target"] == "spi"]
        img, key = btf_to_image(btf)
        meta["key"] = key.hex()
    elif a.inspect and a.file.lower().endswith(".bin"):
        meta["format"] = "bin"
        img = data
        meta["key"] = ""
    else:
        meta["format"] = "btf"
        img, key = btf_to_image(data)
        meta["key"] = key.hex()

    meta["image"] = describe(img)
    i = meta["image"]
    if a.inspect:
        if a.json:
            print(json.dumps(meta, indent=2))
        else:
            print(f"{name} ({meta['format'].upper()}): {i['size']} bytes, SP {i['initial_sp']}, reset {i['reset']}")
            print(f"  0x3E0 tag: {i['model_tag']!r} | 0x7E0 boot tag: {i['boot_tag']!r} | key: {meta['key'] or '(raw)'}")
            print(f"  SHA-256: {i['sha256']} | ferrite={i['ferrite']}")
            if meta.get("spi_files"):
                print("  SPI blobs:", ", ".join(f"{s['file']}@{s['addr']}" for s in meta["spi_files"]))
            for p in i["problems"]:
                print("  PROBLEM:", p)
        return 1 if i["problems"] else 0

    os.makedirs(out, exist_ok=True)
    open(os.path.join(out, "mcu.bin"), "wb").write(img)
    open(os.path.join(out, "spi.img"), "wb").write(spi)
    json.dump(meta, open(os.path.join(out, "info.json"), "w"), indent=1)
    print(f"{name}: {i['size']} bytes, SP {i['initial_sp']}, reset {i['reset']}, tag {i['model_tag']!r}, "
          f"ferrite={i['ferrite']} -> {out}")
    for p in i["problems"]:
        print("  PROBLEM:", p)
    return 1 if i["problems"] else 0


if __name__ == "__main__":
    sys.exit(main())
