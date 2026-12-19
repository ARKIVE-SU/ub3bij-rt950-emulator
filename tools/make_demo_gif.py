#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Build a crisp animated demo GIF from emulator LCD screenshots (Pillow).

    python tools/make_demo_gif.py docs/media/demo.gif shot1.png shot2.png \\
        --duration 1800 --labels "Main screen,Menu screen"
"""
import argparse
import os
from PIL import Image, ImageDraw, ImageFont


def _load_caption_font(size: int = 16):
    for path in (
        "C:/Windows/Fonts/arialbd.ttf",
        "C:/Windows/Fonts/arial.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf",
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ):
        if os.path.isfile(path):
            return ImageFont.truetype(path, size)
    return ImageFont.load_default()


def build_gif(frames: list, out_path: str, duration_ms: int = 1400, labels=None, scale: int = 1) -> str:
    """Save a list of PIL Images as an optimized looping palette GIF."""
    if not frames:
        raise ValueError("no input frames")
    font = _load_caption_font(16) if labels else None
    processed = []
    for idx, img in enumerate(frames):
        rgb = img.convert("RGB")
        if scale > 1:
            rgb = rgb.resize((rgb.width * scale, rgb.height * scale), Image.NEAREST)
        label = labels[idx].strip() if (labels and idx < len(labels)) else ""
        if label:
            bar_h = 28
            canvas = Image.new("RGB", (rgb.width, rgb.height + bar_h), (20, 24, 30))
            canvas.paste(rgb, (0, 0))
            d = ImageDraw.Draw(canvas)
            bbox = d.textbbox((0, 0), label, font=font)
            tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
            tx = max(4, (canvas.width - tw) // 2 - bbox[0])
            ty = rgb.height + max(2, (bar_h - th) // 2 - bbox[1])
            d.text((tx, ty), label, fill=(230, 237, 243), font=font)
            rgb = canvas
        processed.append(rgb.convert("P", palette=Image.ADAPTIVE, colors=128))

    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    processed[0].save(
        out_path,
        save_all=True,
        append_images=processed[1:],
        duration=int(duration_ms),
        loop=0,
        optimize=True,
    )
    return os.path.abspath(out_path)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out", help="output .gif path")
    ap.add_argument("images", nargs="+", help="input PNG screenshot paths")
    ap.add_argument("--duration", type=int, default=1400, help="frame duration in ms (default 1400)")
    ap.add_argument("--scale", type=int, default=1, help="integer nearest-neighbor scale factor")
    ap.add_argument("--labels", default="", help="comma-separated caption labels (one per frame)")
    a = ap.parse_args()

    imgs = [Image.open(p) for p in a.images]
    labels = [s for s in a.labels.split(",")] if a.labels else None
    out = build_gif(imgs, a.out, duration_ms=a.duration, labels=labels, scale=max(1, a.scale))
    print("Wrote %s (%d frames, %d bytes)" % (out, len(imgs), os.path.getsize(out)))


if __name__ == "__main__":
    main()
