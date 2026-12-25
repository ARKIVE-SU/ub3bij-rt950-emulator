# SPDX-License-Identifier: 0BSD
"""One file for "something is wrong": the web panel's "Report a problem" button (emu/webui.py) saves what this makes.

A .zip with the user's words, the versions, a hash of the firmware, the screen, what was pressed since the start (a scenario
emu/scenario.py can play back) and the emulator's warnings. Never in it: the firmware, the radio's memory, the console,
folder names of this computer. Nothing is sent anywhere: the user looks at the file and attaches it to a message.
"""
import hashlib
import io
import json
import os
import platform
import re
import zipfile

import run

LIMIT = 300          # lines of the log


def scrub(text):
    """Without this computer's folders: they carry the user's name."""
    for p, name in ((run.ROOT, "<emulator>"), (os.path.expanduser("~"), "<home>")):
        for v in (p, p.replace("\\", "/"), p.replace("\\", "\\\\")):
            text = re.sub(re.escape(v), name, text, flags=re.I)
    return re.sub(r"(?i)([a-z]:[\\/]+users[\\/]+|/home/|/Users/)[^\\/\s\"':]+", r"\1<user>", text)


def log_tail(path):
    """Warnings and errors of renode.log, each kind once with its count, the last ones."""
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = [l.rstrip() for l in f if "[WARNING]" in l or "[ERROR]" in l]
    except OSError:
        return "(no log)\n"
    count, order = {}, []
    for l in lines:
        key = re.sub(r"0x[0-9A-Fa-f]+|\d+", "#", l.split("]", 1)[-1])
        if key not in count:
            order.append((key, l))
        count[key] = count.get(key, 0) + 1
    out = ["%s%s" % (l, "   (%d times)" % count[k] if count[k] > 1 else "") for k, l in order[-LIMIT:]]
    return "\n".join(out) + "\n" if out else "(no warnings)\n"


def coarse(steps):
    """The steps without the exact place: whole degrees are enough to repeat what the radio did."""
    return [dict(s, lat=float(round(s["lat"])), lon=float(round(s["lon"]))) if s.get("op") == "gps_fix" else s for s in steps]


def firmware_line(image):
    with open(image, "rb") as f:
        data = f.read()
    return "%s, %d bytes, sha256 %s" % (os.path.basename(os.path.dirname(os.path.abspath(image))), len(data), hashlib.sha256(data).hexdigest())


def make(words, image, spi, screen, steps, facts, crash, log, browser=""):
    """facts: [(name, text)] of the running radio. Returns the bytes of the .zip."""
    L = ["What is wrong:", (words or "").strip() or "(nothing written)", "",
         "Emulator: %s" % run.VERSION, "Computer: %s, Python %s" % (platform.platform(), platform.python_version())]
    if browser:
        L.append("Browser: %s" % browser[:300])
    L.append("Firmware: %s" % firmware_line(image))
    L.append("Radio memory: %s" % ("a file of %d MB was loaded" % (os.path.getsize(spi) >> 20) if spi and os.path.exists(spi) else "empty"))
    L += ["", "The radio now:"] + ["  %s: %s" % (k, v) for k, v in facts if v not in ("", None)]
    if crash:
        L += ["", "Processor fault:", json.dumps(crash, indent=2)]
    L += ["", "Files: screen.png is the display; steps.json is what was pressed since the start",
          "(python emu/scenario.py steps.json --image mcu.bin plays it back); log.txt is the emulator's warnings.",
          "The firmware and the radio's memory are not in this file."]
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("report.txt", scrub("\n".join(L) + "\n"))
        if screen:
            z.writestr("screen.png", screen)
        z.writestr("steps.json", scrub(json.dumps({"name": "report", "steps": coarse(steps)}, indent=1, ensure_ascii=False)) + "\n")
        z.writestr("log.txt", scrub(log_tail(log)))
    return out.getvalue()
