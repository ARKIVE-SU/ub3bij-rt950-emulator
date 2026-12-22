#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Draw a set of main-menu tiles for the stock firmware: our own simple pictures, not Radtel's.

    python tools/make_menu_tiles.py work/RT_950Pro_V0.27_260203      # writes icons.bin there

Stock draws its main menu from the MCU's own flash at 0x08080000: 12 tiles of 58 x 58 RGB565, then the same 12
highlighted. The factory writes them; no .BTF carries them, so without this file the menu shows white squares.
If you have a backup of your own radio's tiles (Ferrite Console saves them), name it icons.bin instead.
emu/run.py loads icons.bin from the image's folder.
"""
import os
import struct
import sys

from PIL import Image, ImageDraw

N = 58
W = "white"


def vox(d):
    d.rounded_rectangle((24, 12, 34, 32), 5, fill=W)
    d.arc((18, 18, 40, 40), 0, 180, W, 3)
    d.line((29, 40, 29, 46), W, 3)


def zone(d):
    for x, y in ((14, 14), (31, 14), (14, 31), (31, 31)):
        d.rectangle((x, y, x + 13, y + 13), outline=W, width=3)


def vfo(d):
    d.ellipse((13, 13, 45, 45), outline=W, width=3)
    d.line((29, 29, 38, 19), W, 3)


def tone(d):
    d.line([(10 + i, 29 - (14 if (i // 10) % 2 else -14) * (1 - ((i % 10) - 5) ** 2 / 25)) for i in range(40)], W, 3)


def radio(d):
    d.rounded_rectangle((18, 20, 40, 48), 3, outline=W, width=3)
    d.line((22, 20, 22, 8), W, 3)
    d.rectangle((23, 25, 35, 31), fill=W)


def aprs(d):
    d.ellipse((19, 10, 39, 30), outline=W, width=4)
    d.polygon([(20, 25), (38, 25), (29, 47)], fill=W)


def user(d):
    d.rounded_rectangle((12, 18, 46, 42), 4, outline=W, width=3)
    for x in (18, 26, 34):
        d.rectangle((x, 24, x + 4, 28), fill=W)
    d.rectangle((20, 33, 38, 36), fill=W)


def bluetooth(d):
    d.line([(20, 20), (38, 38), (29, 47), (29, 11), (38, 20), (20, 38)], W, 3)


def signal(d):
    for i in range(4):
        d.rectangle((13 + 9 * i, 38 - 8 * i, 18 + 9 * i, 45), fill=W)


def setting(d):
    for y, x in ((17, 34), (29, 20), (41, 30)):
        d.line((12, y, 46, y), W, 3)
        d.ellipse((x - 4, y - 4, x + 4, y + 4), fill=W)


def reset(d):
    d.arc((14, 14, 44, 44), -50, 250, W, 4)
    d.polygon([(17, 9), (17, 25), (30, 17)], fill=W)


def about(d):
    d.ellipse((12, 12, 46, 46), outline=W, width=3)
    d.rectangle((27, 26, 31, 39), fill=W)
    d.rectangle((27, 18, 31, 22), fill=W)


# the order stock keeps them in
TILES = [vox, zone, vfo, tone, radio, aprs, user, bluetooth, signal, setting, reset, about]


def tile(draw, back):
    im = Image.new("RGB", (N, N), "black")
    d = ImageDraw.Draw(im)
    d.rounded_rectangle((1, 1, N - 2, N - 2), 9, fill=back)
    draw(d)
    return b"".join(struct.pack("<H", (r >> 3) << 11 | (g >> 2) << 5 | b >> 3)
                    for r, g, b in (im.getpixel((i % N, i // N)) for i in range(N * N)))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1 or not os.path.isdir(argv[0]):
        sys.exit(__doc__)
    path = os.path.join(argv[0], "icons.bin")
    if os.path.exists(path):
        sys.exit("%s exists already; not overwriting it" % path)
    data = b"".join(tile(t, back) for back in ((24, 160, 184), (216, 48, 48)) for t in TILES)
    with open(path, "wb") as f:
        f.write(data)
    print("%s: %d tiles, %d bytes" % (path, 2 * len(TILES), len(data)))


if __name__ == "__main__":
    main()
