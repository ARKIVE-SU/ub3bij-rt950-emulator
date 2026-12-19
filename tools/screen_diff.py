#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Visual LCD screenshot comparison tool for RT-950 Pro emulator runs.

    python tools/screen_diff.py before.png after.png [--out diff.png] [--json] [--fail-on-diff]

Reports exact changed pixel count, percentage, bounding box, and a ready-to-use
`lcd WatchRect` monitor command. With --out, writes a 3-panel PNG (Before | Diff | After)
highlighting changed pixels in magenta/red with a yellow bounding box.
"""
import argparse
import json
import os
import sys

from PIL import Image, ImageChops, ImageDraw


def compare_images(before: Image.Image, after: Image.Image) -> dict:
    ia = before.convert("RGB")
    ib = after.convert("RGB")
    if ia.size != ib.size:
        wa, ha = ia.size
        wb, hb = ib.size
        total = max(wa * ha, wb * hb)
        return {
            "identical": False,
            "size_match": False,
            "size_before": [wa, ha],
            "size_after": [wb, hb],
            "total_pixels": total,
            "changed_pixels": total,
            "changed_pct": 100.0,
            "bbox": None,
            "watch_rect": "",
        }

    w, h = ia.size
    total = w * h
    diff = ImageChops.difference(ia, ib)
    bbox = diff.getbbox()
    if bbox is None:
        return {
            "identical": True,
            "size_match": True,
            "size_before": [w, h],
            "size_after": [w, h],
            "total_pixels": total,
            "changed_pixels": 0,
            "changed_pct": 0.0,
            "bbox": None,
            "watch_rect": "",
        }

    r, g, b = diff.split()
    mask = ImageChops.lighter(ImageChops.lighter(r, g), b).point(lambda v: 255 if v else 0)
    changed = mask.histogram()[255]
    x0, y0, x1, y1 = bbox
    return {
        "identical": False,
        "size_match": True,
        "size_before": [w, h],
        "size_after": [w, h],
        "total_pixels": total,
        "changed_pixels": changed,
        "changed_pct": round(100.0 * changed / total, 4) if total else 0.0,
        "bbox": [x0, y0, x1, y1],
        "watch_rect": "lcd WatchRect %d %d %d %d @who.txt" % (x0, y0, x1 - 1, y1 - 1),
    }


def render_diff(before: Image.Image, after: Image.Image, out_path: str) -> dict:
    ia = before.convert("RGB")
    ib = after.convert("RGB")
    info = compare_images(ia, ib)

    w = max(ia.width, ib.width)
    h = max(ia.height, ib.height)
    pad = 8
    header = 24
    canvas = Image.new("RGB", (w * 3 + pad * 2, h + header), (20, 24, 32))
    draw = ImageDraw.Draw(canvas)

    draw.text((6, 6), "BEFORE", fill=(180, 195, 215))
    draw.text((w + pad + 6, 6), "DIFF", fill=(255, 110, 140))
    draw.text((w * 2 + pad * 2 + 6, 6), "AFTER", fill=(180, 195, 215))

    canvas.paste(ia, (0, header))
    canvas.paste(ib, (w * 2 + pad * 2, header))

    if ia.size == ib.size:
        diff = ImageChops.difference(ia, ib)
        r, g, b = diff.split()
        mask = ImageChops.lighter(ImageChops.lighter(r, g), b).point(lambda v: 255 if v else 0)
        dim = ib.point(lambda v: int(v * 0.4))
        hi = Image.new("RGB", ia.size, (255, 48, 96))
        mid = Image.composite(hi, dim, mask)
        canvas.paste(mid, (w + pad, header))
        if info["bbox"] is not None:
            x0, y0, x1, y1 = info["bbox"]
            ox = w + pad
            draw.rectangle([ox + x0, header + y0, ox + x1 - 1, header + y1 - 1], outline=(255, 220, 60), width=1)
    else:
        draw.rectangle([w + pad, header, w * 2 + pad - 1, header + h - 1], outline=(255, 48, 96), width=2)
        draw.text((w + pad + 8, header + 8), "SIZE MISMATCH", fill=(255, 220, 60))

    out_dir = os.path.dirname(os.path.abspath(out_path))
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)
    canvas.save(out_path)
    info["out"] = os.path.abspath(out_path)
    return info


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("before", help="reference PNG screenshot")
    ap.add_argument("after", help="observed PNG screenshot")
    ap.add_argument("--out", default="", help="optional path to save 3-panel Before | Diff | After PNG")
    ap.add_argument("--json", action="store_true")
    ap.add_argument("--fail-on-diff", action="store_true", help="exit 1 when images differ")
    a = ap.parse_args()

    ib = Image.open(a.before)
    ia = Image.open(a.after)
    res = render_diff(ib, ia, a.out) if a.out else compare_images(ib, ia)

    if a.json:
        print(json.dumps(res, indent=2))
    else:
        if res["identical"]:
            print("IDENTICAL (%dx%d)" % (res["size_before"][0], res["size_before"][1]))
        elif not res["size_match"]:
            print("DIFF: size mismatch %dx%d vs %dx%d" % (
                res["size_before"][0], res["size_before"][1], res["size_after"][0], res["size_after"][1]))
        else:
            print("DIFF: %d/%d px (%.4f%%) bbox=%s" % (
                res["changed_pixels"], res["total_pixels"], res["changed_pct"], tuple(res["bbox"])))
            if res["watch_rect"]:
                print("Watch: %s" % res["watch_rect"])
        if res.get("out"):
            print("Saved -> %s" % res["out"])

    if a.fail_on_diff and not res["identical"]:
        sys.exit(1)


if __name__ == "__main__":
    main()
