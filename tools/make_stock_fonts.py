#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Make stand-in stock fonts for an SPI image (until a real dump from a radio is available).

    python tools/make_stock_fonts.py IN.img OUT.img [--ttf PATH]

Tables written (stock V0.27 / RadMod layout, see docs/ru/06-stock-spi-map.md):
  0x1CCF00  large RGB565 LE digits on black 0-9, C, H, - (19x26, 988 B) and '.' (6x26, 312 B)
  0x1D0264  large RGB565 LE the same for the selected band (its background colour)
  0x1D35C8  small VFO RGB565 LE digits on black 0-9, - (8x12, 192 B) and V, F, O (9x12, 216 B)
  0x1D4090  small VFO RGB565 LE the same for the selected band (its background colour)
  0x15C000  1-bpp vertical-page ASCII 0x20..0x7E, 13x24 (39 B/glyph)
  0x1C3C40  1-bpp vertical-page ASCII 0x20..0x7E,  6x12 (12 B/glyph)
  0x1986C0  1-bpp vertical-page ASCII 0x20..0x7E,  8x16 (16 B/glyph, pre-shifted up 1 px)
"""
import argparse
import os
from PIL import Image, ImageDraw, ImageFont

CANDIDATE_TTFS = [
    "C:/Windows/Fonts/arialbd.ttf",
    "C:/Windows/Fonts/arial.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
]


def find_ttf(requested: str = "") -> str:
    if requested and os.path.isfile(requested):
        return requested
    for path in CANDIDATE_TTFS:
        if os.path.isfile(path):
            return path
    raise SystemExit("no TrueType font found; pass --ttf PATH")


def rgb565le(img: Image.Image) -> bytes:
    out = bytearray()
    for r, g, b in img.convert("RGB").getdata():
        v = ((r >> 3) << 11) | ((g >> 2) << 5) | (b >> 3)
        out += bytes([v & 0xFF, v >> 8])
    return bytes(out)


def render_rgb565_glyph(ch: str, w: int, h: int, font: ImageFont.FreeTypeFont, color=(255, 255, 255),
                        bg=(0, 0, 0)) -> bytes:
    im = Image.new("RGB", (w, h), bg)
    d = ImageDraw.Draw(im)
    l, t, r, b = d.textbbox((0, 0), ch, font=font)
    d.text(((w - (r - l)) // 2 - l, (h - (b - t)) // 2 - t), ch, fill=color, font=font)
    return rgb565le(im)


def render_1bpp_glyph(ch: str, w: int, h: int, font: ImageFont.FreeTypeFont, y_shift: int = 0) -> bytes:
    im = Image.new("L", (w, h), 0)
    if ch != " ":
        d = ImageDraw.Draw(im)
        l, t, r, b = d.textbbox((0, 0), ch, font=font)
        x = (w - (r - l)) // 2 - l
        y = (h - (b - t)) // 2 - t + y_shift
        d.text((x, y), ch, fill=255, font=font)
    px = im.load()
    pages = (h + 7) // 8
    out = bytearray(pages * w)
    for y in range(h):
        page = y // 8
        bit = 1 << (y % 8)
        for x in range(w):
            if px[x, y] >= 128:
                out[page * w + x] |= bit
    return bytes(out)


def write_large_table(spi: bytearray, base: int, font: ImageFont.FreeTypeFont, bg) -> None:
    for d in range(10):
        at = base + d * 988
        spi[at:at + 988] = render_rgb565_glyph(str(d), 19, 26, font, bg=bg)
    for ch, off in (("C", 9880), ("H", 10868), ("-", 11856)):
        at = base + off
        spi[at:at + 988] = render_rgb565_glyph(ch, 19, 26, font, bg=bg)
    at = base + 12844
    spi[at:at + 312] = render_rgb565_glyph(".", 6, 26, font, bg=bg)


def write_small_vfo_table(spi: bytearray, base: int, font: ImageFont.FreeTypeFont, bg) -> None:
    for d in range(10):
        at = base + d * 192
        spi[at:at + 192] = render_rgb565_glyph(str(d), 8, 12, font, bg=bg)
    at = base + 1920
    spi[at:at + 192] = render_rgb565_glyph("-", 8, 12, font, bg=bg)
    for ch, off in (("V", 2112), ("F", 2328), ("O", 2544)):
        at = base + off
        spi[at:at + 216] = render_rgb565_glyph(ch, 9, 12, font, bg=bg)


def write_ascii_1bpp_table(spi: bytearray, base: int, w: int, h: int, stride: int,
                           font: ImageFont.FreeTypeFont, y_shift: int = 0) -> None:
    for code in range(0x20, 0x7F):
        at = base + (code - 0x20) * stride
        spi[at:at + stride] = render_1bpp_glyph(chr(code), w, h, font, y_shift=y_shift)


def add_fonts(spi: bytearray, ttf: str) -> None:
    """Write all tables into the image, which must reach at least to 0x1D4C00."""
    f_large = ImageFont.truetype(ttf, 28)
    f_vfo = ImageFont.truetype(ttf, 12)
    f_24 = ImageFont.truetype(ttf, 20)
    f_16 = ImageFont.truetype(ttf, 14)
    f_12 = ImageFont.truetype(ttf, 10)

    black = (0, 0, 0)
    selected = (0, 32, 41)       # the selected band's background

    write_large_table(spi, 0x1CCF00, f_large, black)
    write_large_table(spi, 0x1D0264, f_large, selected)
    write_small_vfo_table(spi, 0x1D35C8, f_vfo, black)
    write_small_vfo_table(spi, 0x1D4090, f_vfo, selected)
    write_ascii_1bpp_table(spi, 0x15C000, 13, 24, 39, f_24)
    write_ascii_1bpp_table(spi, 0x1C3C40, 6, 12, 12, f_12)
    # V0.27's 0x1986C0 loader shifts each column down by 1 bit; pre-shift up by 1 px so glyphs align cleanly.
    write_ascii_1bpp_table(spi, 0x1986C0, 8, 16, 16, f_16, y_shift=-1)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("inp")
    ap.add_argument("out")
    ap.add_argument("--ttf", default="")
    a = ap.parse_args()

    ttf = find_ttf(a.ttf)
    with open(a.inp, "rb") as f:
        spi = bytearray(f.read())
    add_fonts(spi, ttf)
    with open(a.out, "wb") as f:
        f.write(spi)
    print("wrote %s (7 font tables using %s)" % (a.out, os.path.basename(ttf)))


if __name__ == "__main__":
    main()
