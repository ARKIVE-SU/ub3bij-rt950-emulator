#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Fill stock font regions of an SPI image with numbered probe glyphs, to learn which slot holds which character.

    python tools/spiprobe.py IN.img OUT.img

RGB565 tables (2 bytes/pixel, little-endian): each slot shows its own index.
1-bpp tables: each slot gets a pattern of its index bits.
"""
import sys
from PIL import Image, ImageDraw, ImageFont

def rgb565(img):
    out = bytearray()
    for r, g, b in img.convert("RGB").getdata():
        v = (r >> 3) << 11 | (g >> 2) << 5 | b >> 3
        out += bytes([v & 0xFF, v >> 8])   # little-endian (probe 15.12: BE swapped the colours)
    return bytes(out)

def label(n, w, h, colour):
    im = Image.new("RGB", (w, h), (0, 0, 40))
    d = ImageDraw.Draw(im)
    d.rectangle([0, 0, w - 1, h - 1], outline=colour)
    d.text((2, h // 2 - 5), str(n), fill=(255, 255, 0), font=ImageFont.load_default())
    return rgb565(im)

if len(sys.argv) != 3:
    sys.exit(__doc__)
src, dst = sys.argv[1], sys.argv[2]
spi = bytearray(open(src, "rb").read())
# (base, slot bytes, width, height, slots) -- base guessed from the slots seen (0x1CCF00 stride 988)
TABLES = [(0x1CCF00 - 988 * 40, 988, 19, 26, 120, (255, 0, 0))]
for base, size, w, h, n, col in TABLES:
    for i in range(n):
        a = base + i * size
        spi[a:a + size] = label(i - 40, w, h, col)
open(dst, "wb").write(spi)
print("wrote", dst)
