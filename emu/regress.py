#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Regression check: run every firmware for a fixed scenario and compare the final screen with a reference.

    python emu/regress.py                 # run all cases, compare with tests/reference/<case>.png
    python emu/regress.py --save          # (re)make the references from this version
    python emu/regress.py stock hiram     # only these cases
    python emu/regress.py --jobs 3        # run up to 3 emulators at once

Firmware images are not part of this repository: put each one in work/<dir>/mcu.bin (tools/fwunpack.py makes it from
a vendor .BTF / release file; spi.img next to it is optional). Cases whose image is missing are skipped.
A case passes when the screen is identical pixel for pixel. Exit code 1 if any case differs.
"""
import argparse
import io
import os
import shutil
import sys
from concurrent.futures import ThreadPoolExecutor

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import run  # noqa: E402

# case: (work/<dir> with mcu.bin, virtual seconds, extra --then steps)
CASES = {
    "stock":     ("RT_950Pro_V0.27_260203", 3, []),
    "radmod":    ("RT950_R5_RadMod_V1.0Alpha2", 3, []),
    "ferrite":   ("ferrite-0.9.14", 5, []),
    "hiram":     ("hiram-tx", 6, ['0|keypad Press "HASH" 150', "1|"]),
    "rad950":    ("rad950-ferrite-0.9.8-1e26f14-tx-FROM-SOURCE-unsigned", 5, []),
    "nicai950":  ("nicai950", 5, []),
    "cec-dock":  ("cec-dock-beta0.6.0", 5, []),
    # CEC Dock with its skin, opening an app from its menu: tools/fwunpack.py CECRT950ProBase_Radio.zip -o work/cec-apps, then
    # tools/cec_apps.py fonts work/cec-apps/spi.img and tools/cec_apps.py get work/cec-apps/spi.img 2048
    "cec-apps":  ("cec-apps", 5, ['0|keypad Press "MENU" 120', '1.5|keypad Press "7" 120', "3|"]),
    "pocketfox": ("pocketfox-rt950pro-0.9.5", 5, []),
    "pocketfox-ssb": ("pocketfox-ssb", 5, []),   # with a dummy SSB patch: FT8 screen instead of "no SSB patch"
    "bara":      ("bara-2.3.2", 3, ['0|keypad Press "MENU" 150', "0.6|"]),   # with its .ext.bin
    # stock with the full flash dump of a real 4 MB radio (yours: work/stock-dump/spi.img): real fonts, voice prompts, PTT
    "stock-dump": ("stock-dump", 3, ['0|board Set "E3" false', "1|"]),
}
EXTRA = {"stock-dump": ["--flash", "zbit4m"]}   # more run.py arguments

# cases whose image is made from another one: dir -> (source dir, tools/ script)
MADE = {"pocketfox-ssb": ("pocketfox-rt950pro-0.9.5", "make_dummy_ssbpatch.py")}


def prepare(d):
    if d not in MADE:
        return
    src, tool = MADE[d]
    out = os.path.join(ROOT, "work", d, "mcu.bin")
    image = os.path.join(ROOT, "work", src, "mcu.bin")
    if os.path.exists(out) or not os.path.exists(image):
        return
    import subprocess
    subprocess.run([sys.executable, os.path.join(ROOT, "tools", tool), image, out], check=True, capture_output=True)
    spi = os.path.join(ROOT, "work", src, "spi.img")
    if os.path.exists(spi):
        shutil.copyfile(spi, os.path.join(ROOT, "work", d, "spi.img"))


def png_equal(a, b):
    from PIL import Image, ImageChops
    ia, ib = Image.open(a).convert("RGB"), Image.open(b).convert("RGB")
    if ia.size != ib.size:
        return False, "size %s vs %s" % (ia.size, ib.size)
    box = ImageChops.difference(ia, ib).getbbox()
    return box is None, ("differs in %s" % (box,)) if box else "identical"


def run_case(name, refdir, save):
    d, secs, then = CASES[name]
    prepare(d)
    image = os.path.join(ROOT, "work", d, "mcu.bin")
    if not os.path.exists(image):
        return name, None, "skipped (no %s)" % os.path.relpath(image, ROOT)
    argv = [image, "--name", "regress-" + name, "--seconds", str(secs)] + EXTRA.get(name, [])
    first = os.path.join(ROOT, "work", d, "spi.first.img")   # the start page has changed spi.img: the one before that
    if os.path.exists(first) and os.path.getsize(first):
        argv += ["--spi", first]
    for t in then:
        argv += ["--then", t]
    run.main(argv)
    shot = os.path.join(HERE, "out", "regress-" + name, "lcd.png")
    ref = os.path.join(refdir, name + ".png")
    if save:
        shutil.copyfile(shot, ref)
        return name, True, "reference saved"
    if not os.path.exists(ref):
        return name, None, "no reference (run with --save first)"
    ok, why = png_equal(shot, ref)
    if not ok and os.path.exists(ref) and os.path.exists(shot):
        try:
            tools_dir = os.path.join(ROOT, "tools")
            if tools_dir not in sys.path:
                sys.path.insert(0, tools_dir)
            from PIL import Image
            import screen_diff  # noqa: E402
            diff_path = os.path.join(HERE, "out", "regress-" + name, "diff.png")
            dres = screen_diff.render_diff(Image.open(ref), Image.open(shot), diff_path)
            why += " (%d px, see %s)" % (dres["changed_pixels"], diff_path)
        except Exception:
            pass
    return name, ok, why


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cases", nargs="*", help="cases to run (default: all): " + ", ".join(CASES))
    ap.add_argument("--save", action="store_true", help="store the screens as the new references")
    ap.add_argument("--jobs", type=int, default=2)
    ap.add_argument("--ref", default=os.path.join(ROOT, "tests", "reference"))
    a = ap.parse_args()
    os.makedirs(a.ref, exist_ok=True)
    names = a.cases or list(CASES)
    # run.py's progress output is dropped. sys.stdout is swapped once around the whole pool: swapping it per thread
    # (contextlib.redirect_stdout) races and could leave the summary below printed into nowhere.
    real, sys.stdout = sys.stdout, io.StringIO()
    try:
        with ThreadPoolExecutor(a.jobs) as ex:
            results = list(ex.map(lambda n: run_case(n, a.ref, a.save), names))
    finally:
        sys.stdout = real
    bad = 0
    for name, ok, why in results:
        mark = "PASS" if ok else ("SKIP" if ok is None else "FAIL")
        bad += ok is False
        print("%-10s %s  %s" % (name, mark, why))
    sys.exit(1 if bad else 0)


if __name__ == "__main__":
    main()
