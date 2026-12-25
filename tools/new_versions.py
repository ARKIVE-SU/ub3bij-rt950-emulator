#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Are there new versions of the RT-950 Pro firmwares, and do they run?

    python tools/new_versions.py               # only look: which releases have not been checked yet
    python tools/new_versions.py --check       # download those from their authors' pages and check each in the emulator
    python tools/new_versions.py --check cec   # only the ones whose name contains "cec"

Downloads come from the authors' GitHub releases, are compared with the published SHA-256 sums where there are any, and
stay in work/new/ on this computer. The check is tools/preflight.py with a transmission; its reports are kept next to
the firmware. What has been checked is noted in work/new/checked.json.
Exit code: 0 nothing new or all passed, 1 a check failed, 2 something could not be fetched.
"""
import argparse
import hashlib
import io
import json
import os
import re
import subprocess
import sys
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import fwunpack  # noqa: E402
HOME = os.path.join(ROOT, "work", "new")
# whose releases, and which of their files are firmwares for the radio (the English one where there are several)
WHERE = [
    ("ferrite", "FerriteFW/ferrite", r"ferrite-\d[\w.\-]*\.ffw"),
    ("ferrite-xl", "FerriteFW/ferrite", r"ferrite-xl-\d[\w.\-]*\.ffw"),
    ("bara", "jeypnet/KG5ZZB-BARA-RT-950-Pro", r"rt950-bara-[\d.]+-en\.(btf|ext\.bin)"),
    ("bara-bt9000", "jeypnet/KG5ZZB-BARA-RT-950-Pro", r"BARA-BT9000-[\d.]+-en\.(btf|ext\.bin)"),
    ("pocketfox", "lycanananas/PocketFox-RT950Pro", r"pocketfox-rt950pro-.*\.btf"),
    ("monkey-talkie", "DXJungle-Dev-Monkey/Monkey-Talkie-950-Pro", r"MonkeyTalkie950Pro.*\.ffw"),
    ("dipole", "marianomd/dipole", r"dipole-[\d.]+\.ffw"),
    ("rad950", "RAD950-Mode/rad950", r"ferrite-tx\.ffw"),
    ("rt950-community", "amirhadzi/rt950-community", r"rt950-community-.*\.ffw"),
    ("cec-dock", "phdlee/RT950-AppStore", r"CECRT950Pro.*\.zip"),
    ("nicai950", "nicsure/nicAI950", r"nicai950\.btf"),
    ("radmod", "punk-kaos/Radmod", r".*RadMod.*\.BTF"),
]
FIRMWARE = (".btf", ".ffw", ".ext.bin")


def fetch(url):
    head = {"User-Agent": "rt950-emulator"}
    with urllib.request.urlopen(urllib.request.Request(url, headers=head), timeout=120) as r:
        return r.read()


def newest(repo, pattern, cache):
    """The newest release of `repo` that has a matching file: (tag, date, {name: address}, address of the sums)"""
    if repo not in cache:
        cache[repo] = json.loads(fetch("https://api.github.com/repos/%s/releases?per_page=30" % repo))
    for rel in sorted(cache[repo], key=lambda r: r["published_at"] or "", reverse=True):
        files = {a["name"]: a["browser_download_url"] for a in rel["assets"]}
        ours = {n: u for n, u in files.items() if re.fullmatch(pattern, n, re.I)}
        if ours:
            return rel["tag_name"], rel["published_at"][:10], ours, next((files[n] for n in files if n.upper().startswith("SHA256SUMS")
                                                                          and not n.endswith(".minisig")), None)
    return None


def download(folder, files, sums):
    """The firmware files of a release, checked and taken out of a .zip if they came in one -> [path]"""
    known = dict((n, h) for h, n in re.findall(r"^([0-9a-f]{64})\s+\*?(\S.*?)\s*$", fetch(sums).decode("utf-8", "replace"), re.M | re.I)) if sums else {}
    os.makedirs(folder, exist_ok=True)
    out = []
    for name, url in files.items():
        data = fetch(url)
        if name in known and hashlib.sha256(data).hexdigest() != known[name].lower():
            raise RuntimeError("%s does not match its published SHA-256 sum" % name)
        inside = [(name, data)]
        if name.lower().endswith(".zip"):
            if not fwunpack.is_cec_zip(data):                # CEC Dock's is checked whole, with its skin
                with zipfile.ZipFile(io.BytesIO(data)) as z:
                    inside = [(os.path.basename(i.filename), z.read(i)) for i in z.infolist()
                              if i.filename.lower().endswith(FIRMWARE) and i.file_size < 4 << 20]
        for n, d in inside:
            path = os.path.join(folder, re.sub(r"[^\w.\-]", "_", n))
            with open(path, "wb") as f:
                f.write(d)
            out.append(path)
    return out


def check(path):
    """-> (verdict, lines worth reading, report)"""
    base = os.path.splitext(path)[0]
    p = subprocess.run([sys.executable, "tools/preflight.py", path, "--ptt", "--html", base + ".html", "--json", base + ".json"], cwd=ROOT,
                       capture_output=True, text=True, encoding="utf-8", errors="replace", env=dict(os.environ, PYTHONUTF8="1"))
    m = re.search(r"PREFLIGHT (PASS|WARN|FAIL)", p.stdout)
    lines = [l for l in p.stdout.splitlines() if re.match(r"\[(WARN|FAIL|NOTE)\]", l)]
    return (m[1] if m else "BROKEN"), lines or ([] if m else (p.stdout + p.stderr).strip().splitlines()[-3:]), base + ".html"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("only", nargs="?", default="", help="a part of the firmware's name")
    ap.add_argument("--check", action="store_true", help="download and check the new ones")
    ap.add_argument("--again", action="store_true", help="also those that have been checked before")
    a = ap.parse_args()
    note = os.path.join(HOME, "checked.json")
    done = {}
    if os.path.exists(note):
        with open(note, encoding="utf-8") as f:
            done = json.load(f)
    cache, new, bad = {}, [], 0
    for name, repo, pattern in WHERE:
        if a.only.lower() not in name:
            continue
        try:
            rel = newest(repo, pattern, cache)
        except (OSError, ValueError) as e:
            print("%-16s could not be looked up: %s" % (name, e))
            bad = 2
            continue
        if rel is None:
            print("%-16s no release with a firmware" % name)
            continue
        was = done.get(name, {})
        fresh = was.get("tag") != rel[0] or was["verdict"] == "BROKEN"
        print("%-16s %-22s %s  %s" % (name, rel[0], rel[1], "NEW" if fresh else "checked: " + was["verdict"]))
        if fresh or a.again:
            new.append((name, rel))
    if not a.check:
        return bad

    def one(item):
        name, (tag, date, files, sums) = item
        try:
            got = download(os.path.join(HOME, name, re.sub(r"[^\w.\-]", "_", tag)), files, sums)
            return name, tag, [(p,) + check(p) for p in got if not p.endswith(".ext.bin")]
        except (OSError, RuntimeError, zipfile.BadZipFile) as e:
            return name, tag, e

    with ThreadPoolExecutor(2) as ex:
        for name, tag, res in ex.map(one, new):
            if isinstance(res, Exception):
                print("\n%s %s: %s" % (name, tag, res))
                bad = 2
                continue
            for path, verdict, lines, html in res:
                print("\n%s %s, %s: %s\n  %s" % (name, tag, os.path.basename(path), verdict, "\n  ".join(lines + ["report: " + html])))
            order = ["PASS", "WARN", "FAIL", "BROKEN"]
            worst = max((r[1] for r in res), key=order.index, default="BROKEN")
            done[name] = {"tag": tag, "verdict": worst}
            if worst in ("FAIL", "BROKEN"):
                bad = bad or 1
            with open(note, "w", encoding="utf-8") as f:
                json.dump(done, f, indent=1)
    return bad


if __name__ == "__main__":
    sys.exit(main())
