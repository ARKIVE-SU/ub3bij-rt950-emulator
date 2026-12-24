#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Walk every menu item of a Ferrite build in the emulator and compare it with the previous version.

    python tools/fw_watch.py --latest                      # download the newest release if it is new, walk, compare
    python tools/fw_watch.py work/ferrite-0.9.18           # walk an unpacked build (tools/fwunpack.py)
    python tools/fw_watch.py work/new --against work/old   # compare two builds

For each MENU 0 <group> <item> it opens the screen, takes a picture, goes back, and checks that the firmware is on its
home screen again, with the receivers set up as before and no CPU fault. Then it turns the knob on every line of
every settings list, restarts the radio and checks that the lists still show the new values. A changed screen is not a bug by itself:
the report (emu/out/watch/<new>-vs-<old>.html) shows old, new and the difference for a person to judge.
Exit code: 0 no problem found, 1 a problem (see "PROBLEM" lines), 2 the walk could not run.
"""
import argparse
import base64
import hashlib
import html
import io
import json
import os
import re
import subprocess
import sys
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from PIL import Image, ImageChops

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "emu", "out", "watch")
REPO = "FerriteFW/ferrite"
PARTS = ("01", "23", "45", "67", "89")         # menu groups, walked at the same time
MODE_REGS = (0x31, 0x43, 0x2A, 0x2B, 0x42)     # BK4829: AM/FM demodulator, bandwidth, and what goes with them


def key(name, wait=0.3):
    return ["--then", '%s|keypad Press "%s" 100' % (wait, name)]


def probe(tag):
    cmds = ["bk%d Peek 0x%02X" % (c, r) for c in (0, 1) for r in MODE_REGS]
    cmds += ["sysbus ReadDoubleWord 0xE000ED28", "sysbus ReadDoubleWord 0xE000ED04"]       # CFSR, ICSR
    out = ["--then", '0.5|echo "@%s"' % tag, "--then", "0|shot"]
    for c in cmds:
        out += ["--then", "0|" + c]
    return out


def walk_part(build, groups, tag):
    """-> {step: {"png": path, "regs": [...], "cfsr": n, "exc": n}}"""
    name = "watch-%s-%s" % (tag, groups)
    d = os.path.join(ROOT, "emu", "out", name)
    spi = os.path.join(build, "spi-cal.img")
    a = [sys.executable, "emu/run.py", os.path.join(build, "mcu.bin"), "--spi", spi, "--seconds", "6", "--name", name]
    a += key("HASH", 1) + key("HASH", 1) + key("MENU", 1.2) + key("EXIT", 1) + ["--then", "1.5|echo \"@-\""] + probe("home")
    steps = ["home"]
    for g in groups:
        for i in " 123456789":
            step = g + i.strip()
            a += key("MENU") + key("0") + key(g) + (key(i) if i != " " else []) + ["--then", "0.3|echo \"@-\""] + probe(step)
            for _ in range(4):
                a += key("EXIT")
            a += probe(step + "-back")
            steps += [step, step + "-back"]
    p = subprocess.run(a, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace")
    with open(os.path.join(d, "state.txt"), encoding="utf-8", errors="replace") as f:
        text = f.read()
    res, cur = {}, None
    for ln in text.splitlines():
        m = re.search(r"@(home|\d{1,2}(?:-back)?)\b", ln)
        if m:
            cur = res.setdefault(m[1], [])
        elif cur is not None and (m := re.match(r"\s*(0x[0-9A-Fa-f]+)\s*$", ln)):
            cur.append(int(m[1], 16))
    if p.returncode or any(len(res.get(s, ())) < 12 for s in steps):
        raise RuntimeError("walk %s stopped early, see %s" % (groups, d))
    return {s: {"png": os.path.join(d, "shot%d.png" % (n + 1)), "regs": res[s][:10], "cfsr": res[s][10],
                "exc": res[s][11] & 0x1FF} for n, s in enumerate(steps)}


def changed(a, b, middle=False):
    """Share of pixels that differ, 0..1; middle: without the status bar and the bottom line"""
    a, b = (Image.open(p).convert("RGB") for p in (a, b))
    if middle:
        box = (0, a.height * 7 // 100, a.width, a.height * 90 // 100)
        a, b = a.crop(box), b.crop(box)
    d = ImageChops.difference(a, b).convert("L")
    return 1 - d.histogram()[0] / (d.width * d.height)


def walk(build):
    """Walk a build once; the result is kept in emu/out/watch/<build>/"""
    build = os.path.relpath(os.path.abspath(build), ROOT)
    tag = os.path.basename(build)
    keep = os.path.join(OUT, tag)
    with open(os.path.join(ROOT, build, "mcu.bin"), "rb") as f:
        digest = hashlib.sha256(f.read()).hexdigest()
    saved = os.path.join(keep, "result.json")
    if os.path.isfile(saved):
        with open(saved, encoding="utf-8") as f:
            old = json.load(f)
        if old["sha256"] == digest:
            return old
    if not os.path.isfile(os.path.join(ROOT, build, "spi-cal.img")):
        subprocess.run([sys.executable, "tools/make_calibration.py", build + "/spi.img", build + "/spi-cal.img"],
                       cwd=ROOT, check=True, capture_output=True)
    os.makedirs(keep, exist_ok=True)
    with ThreadPoolExecutor(len(PARTS)) as ex:
        parts = list(ex.map(lambda g: walk_part(build, g, tag), PARTS))
    screens, problems = [], []
    for part in parts:
        home = part["home"]
        for step, r in part.items():
            if r["cfsr"] or r["exc"] in (3, 4, 5, 6):
                problems.append("MENU 0 %s: CPU fault, CFSR 0x%08X, exception %d" % (" ".join(step), r["cfsr"], r["exc"]))
            if step == "home":
                continue
            item = step.replace("-back", "")
            if step.endswith("-back"):
                if changed(home["png"], r["png"]) > 0.05:
                    problems.append("MENU 0 %s: four times BACK did not lead to the home screen" % " ".join(item))
                    Image.open(r["png"]).save(os.path.join(keep, step + ".png"))
                if r["regs"] != home["regs"]:
                    problems.append("MENU 0 %s: receiver set-up differs after leaving: %s" % (" ".join(item), ", ".join(
                        "bk%d REG_%02X %04X -> %04X" % (n // 5, MODE_REGS[n % 5], x, y)
                        for n, (x, y) in enumerate(zip(home["regs"], r["regs"])) if x != y)))
            elif len(step) == 1 or changed(part[step[0]]["png"], r["png"], True) > 0:   # an absent item leaves the group's list
                Image.open(r["png"]).save(os.path.join(keep, step + ".png"))
                screens.append(step)
    res = {"build": tag, "sha256": digest, "screens": screens, "problems": problems}
    with open(saved, "w", encoding="utf-8") as f:
        json.dump(res, f, indent=1)
    return res


def restart_part(build, tag, g, wait=6):
    """Change what the knob can change in one menu group, restart the radio -> a problem's text or None"""
    name = "watch-%s-set%s" % (tag, g)
    d = os.path.join(ROOT, "emu", "out", name)
    show = key("MENU", 0.6) + key("0") + key(g) + ["--then", "0.6|shot"]
    back = 4 * key("EXIT")
    a = [sys.executable, "emu/run.py", os.path.join(build, "mcu.bin"), "--spi", os.path.join(build, "spi-cal.img"),
         "--seconds", "6", "--name", name] + key("HASH", 1) + key("HASH", 1) + ["--then", "1|echo \"@-\""] + show
    for _ in range(9):
        a += ["--then", "0.3|board Knob 1"] + key("DOWN", 0.5)
    a += back + show + back + ["--then", "%s|machine Reset" % wait, "--then", "7|echo \"@-\""] + show
    p = subprocess.run(a, cwd=ROOT, capture_output=True)
    before, after, again = (os.path.join(d, "shot%d.png" % n) for n in (1, 2, 3))
    if p.returncode or not os.path.isfile(again):
        raise RuntimeError("settings check %s stopped early, see %s" % (g, d))
    if g not in "39" and not changed(before, after, True):  # Tools and System: nothing there for the knob
        return "MENU 0 %s: the knob changed nothing" % g
    if changed(after, again, True):
        return "MENU 0 %s: other values after a restart, compare %s and shot3.png" % (g, after)
    return None


def settings(res, build):
    """The restart check of a walked build; kept in the same result.json"""
    if "settings" not in res:
        with ThreadPoolExecutor(len(PARTS)) as ex:
            res["settings"] = [t for t in ex.map(lambda g: restart_part(build, res["build"], g), "123456789") if t]
        with open(os.path.join(OUT, res["build"], "result.json"), "w", encoding="utf-8") as f:
            json.dump(res, f, indent=1)
    res["problems"] = res["problems"] + res["settings"]
    return res


def compare(old, new):
    """-> (path of the report, changed, added, removed)"""
    def pic(img):
        b = io.BytesIO()
        img.save(b, "PNG")
        return '<img src="data:image/png;base64,%s">' % base64.b64encode(b.getvalue()).decode()

    def load(res, s):
        return Image.open(os.path.join(OUT, res["build"], s + ".png")).convert("RGB")

    both = [s for s in new["screens"] if s in old["screens"]]
    added = [s for s in new["screens"] if s not in old["screens"]]
    removed = [s for s in old["screens"] if s not in new["screens"]]
    diff, rows = [], []
    for s in both:
        a, b = load(old, s), load(new, s)
        d = ImageChops.difference(a, b).convert("L").point(lambda v: 255 if v else 0)
        if d.getbbox():
            diff.append(s)
            rows.append("<tr><th>0 %s<br>%.1f%%</th><td>%s</td><td>%s</td><td>%s</td></tr>" % (
                " ".join(s), 100 * d.histogram()[255] / (d.width * d.height), pic(a), pic(b), pic(d)))
    for s in added:
        rows.append("<tr><th>0 %s<br>new</th><td></td><td>%s</td><td></td></tr>" % (" ".join(s), pic(load(new, s))))
    for s in removed:
        rows.append("<tr><th>0 %s<br>gone</th><td>%s</td><td></td><td></td></tr>" % (" ".join(s), pic(load(old, s))))
    path = os.path.join(OUT, "%s-vs-%s.html" % (new["build"], old["build"]))
    lines = "".join("<li>%s</li>" % html.escape(p) for p in new["problems"]) or "<li>none</li>"
    with open(path, "w", encoding="utf-8") as f:
        f.write("<!DOCTYPE html><meta charset=utf-8><title>%s</title><style>body{font:16px sans-serif;margin:24px}"
                "img{width:240px}th{padding:8px;vertical-align:top}</style><h1>%s against %s</h1><h2>Problems</h2><ul>%s</ul>"
                "<h2>Changed screens</h2><table><tr><th>MENU<th>old<th>new<th>difference</tr>%s</table>"
                % (new["build"], new["build"], old["build"], lines, "".join(rows)))
    return path, diff, added, removed


def fetch(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "fw-watch"}), timeout=60) as r:
        return r.read()


def latest():
    """Download and unpack the newest release -> its folder, or None if it has been walked already"""
    rel = json.loads(fetch("https://api.github.com/repos/%s/releases/latest" % REPO))
    urls = {a["name"]: a["browser_download_url"] for a in rel["assets"]}
    ver = rel["tag_name"].lstrip("v")
    name = "ferrite-%s.ffw" % ver
    if not re.fullmatch(r"[0-9][0-9A-Za-z.\-]*", ver) or name not in urls or "SHA256SUMS" not in urls:
        raise RuntimeError("release %s has no %s or no SHA256SUMS" % (rel["tag_name"], name))
    build = "work/ferrite-" + ver
    if os.path.isfile(os.path.join(OUT, "ferrite-" + ver, "result.json")):
        return None
    if not os.path.isfile(os.path.join(ROOT, build, "mcu.bin")):
        data = fetch(urls[name])
        want = re.search(r"^([0-9a-f]{64})\s+\*?%s\s*$" % re.escape(name), fetch(urls["SHA256SUMS"]).decode(), re.M)
        if not want or hashlib.sha256(data).hexdigest() != want[1]:
            raise RuntimeError("%s does not match SHA256SUMS" % name)
        os.makedirs(os.path.join(ROOT, "work"), exist_ok=True)
        with open(os.path.join(ROOT, "work", name), "wb") as f:
            f.write(data)
        subprocess.run([sys.executable, "tools/fwunpack.py", "work/" + name], cwd=ROOT, check=True, capture_output=True)
    return build


def previous(tag):
    """The walked release just below `tag`"""
    def ver(t):
        m = re.fullmatch(r"ferrite-(\d+)\.(\d+)\.(\d+)", t)
        return tuple(map(int, m.groups())) if m else None
    done = [t for t in os.listdir(OUT) if ver(t) and os.path.isfile(os.path.join(OUT, t, "result.json"))]
    return max((t for t in done if ver(tag) and ver(t) < ver(tag)), key=ver, default=None)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("build", nargs="?", help="folder with mcu.bin and spi.img")
    ap.add_argument("--latest", action="store_true", help="the newest Ferrite release, if not walked yet")
    ap.add_argument("--against", help="the build to compare with (default: the walked release before it)")
    a = ap.parse_args()
    if bool(a.build) == a.latest:
        ap.error("give a build folder or --latest")
    os.makedirs(OUT, exist_ok=True)
    try:
        build = latest() if a.latest else a.build
        if build is None:
            print("NOTHING NEW: the latest release has been walked already")
            return 0
        new = settings(walk(build), build)
        against = a.against or previous(new["build"])
        old = walk(against if a.against else os.path.join("work", against)) if against else None
    except (RuntimeError, OSError, subprocess.CalledProcessError) as e:
        print("COULD NOT RUN: %s" % e)
        return 2
    print("%s: %d screens" % (new["build"], len(new["screens"])))
    for p in new["problems"]:
        print("%s: %s" % ("PROBLEM" if not old or p not in old["problems"] else "PROBLEM (also in %s)" % old["build"], p))
    if old:
        path, diff, added, removed = compare(old, new)
        print("against %s: %d changed %s, %d new %s, %d gone %s" % (
            old["build"], len(diff), diff, len(added), added, len(removed), removed))
        print("report: %s" % path)
    return 1 if new["problems"] else 0


if __name__ == "__main__":
    sys.exit(main())
