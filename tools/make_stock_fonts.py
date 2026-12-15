#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Make stand-in stock fonts for an SPI image (until a real dump from a radio is available).

    python tools/make_stock_fonts.py IN.img OUT.img [--ttf C:/Windows/Fonts/arialbd.ttf]

Tables written (see docs/ru/06-stock-spi-map.md):
  0x1CCF00  digits 0-9, 19x26 RGB565 little-endian, 988 bytes each (white on black)
"""
import argparse
from PIL import Image, ImageDraw, ImageFont

def rgb565le(img):
    out = bytearray()
    for r, g, b in img.convert("RGB").getdata():
        v = (r >> 3) << 11 | (g >> 2) << 5 | b >> 3
        out += bytes([v & 0xFF, v >> 8])
    return bytes(out)

def glyph(ch, w, h, font):
    im = Image.new("RGB", (w, h), (0, 0, 0))
    d = ImageDraw.Draw(im)
    l, t, r, b = d.textbbox((0, 0), ch, font=font)
    d.text(((w - (r - l)) // 2 - l, (h - (b - t)) // 2 - t), ch, fill=(255, 255, 255), font=font)
    return rgb565le(im)

ap = argparse.ArgumentParser()
ap.add_argument("inp"); ap.add_argument("out")
ap.add_argument("--ttf", default="C:/Windows/Fonts/arialbd.ttf")
a = ap.parse_args()
spi = bytearray(open(a.inp, "rb").read())
big = ImageFont.truetype(a.ttf, 28)
for d in range(10):
    at = 0x1CCF00 + d * 988
    spi[at:at + 988] = glyph(str(d), 19, 26, big)
open(a.out, "wb").write(spi)
print("wrote", a.out)
