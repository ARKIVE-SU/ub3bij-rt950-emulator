#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Apps and skins of the CEC Dock firmware, put into an image of the radio's SPI flash. No radio and no Manager needed.

    python tools/cec_apps.py fonts work/cec/spi.img          # the letters apps write with: needed once
    python tools/cec_apps.py store [WORD]                    # what the App Store has
    python tools/cec_apps.py get work/cec/spi.img hamclock   # download from the App Store and install
    python tools/cec_apps.py add work/cec/spi.img my.cpk     # install your own build, or a CEC release .zip
    python tools/cec_apps.py list work/cec/spi.img           # what is installed, how much room is left
    python tools/cec_apps.py remove work/cec/spi.img HamClock
    python tools/cec_apps.py data [WORD]                     # shared data files: FM lists, repeaters, word lists
    python tools/cec_apps.py get work/cec/spi.img moscow-fm-stations-ru-sample
    python tools/cec_apps.py put work/cec/spi.img novel.ebk books/novel.ebk    # a file of yours to the radio's disk0

The store and the fonts are the author's: https://github.com/phdlee/RT950-AppStore. Apps are compared with the store's
SHA-256 sums. When the emulated radio starts next time it finds the apps; the first main-screen skin and keyboard are
chosen by themselves.

How CEC Dock 1.7-1.9 keeps packages (found by watching the firmware start): five areas of the SPI flash; in an area
packages follow each other, each on a 4 KB boundary, exactly as the .cpk file is, then its data area and one more 4 KB
for its settings. A sector that is neither a package nor empty makes the firmware ignore that whole area.
The standard fonts of apps are one pack ("CFNP") at 0x038000.
disk0, the firmware's file area, is 4 KB sectors in five more places. Each starts with 64 bytes: "FT", the file's number,
the sector's number in the file; in a file's first sector also its size, type, whether it is packed (LZ4) and its name.
"""
import argparse
import gzip
import hashlib
import io
import json
import os
import re
import struct
import sys
import urllib.request
import zipfile
import zlib

AREAS = [(0x0C0000, 0x20000), (0x1E0000, 0x20000), (0x2D0000, 0x20000), (0x070000, 0xF000), (0x303000, 0x98000)]
PATCH = 0x2F0000                                             # the SI4732's SSB patch, as the .cecpatch file is
FONTS, FONTS_ROOM = 0x038000, 0x8000                         # the pack of standard fonts
LETTERS = [(0x0E0000, 0x160000), (0x162000, 0x1C6000)]       # where the factory flash has its fonts
SECTOR = 0x1000
DISK = [(0x39B000, 0x3FF000), (0x017000, 0x021000), (0x1D5000, 0x1E0000), (0x2CB000, 0x2D0000), (0x2F4000, 0x300000)]
HEAD = 64                                                    # of every disk0 sector
TYPES = {"swlist.db": 6, "satinfo.db": 8, "repeaters.db": 9, "places.db": 10, "fmlist.db": 13, ".tle": 5, ".cw": 11, ".fdb": 12}
MOST = 64                                                    # packages the firmware can list
KINDS = {0: "app", 1: "skin", 2: "resident", 3: "keyboard", 4: "popup"}
STORE = "https://raw.githubusercontent.com/phdlee/RT950-AppStore/main/"


def is_cec(image):
    """Is this firmware (mcu.bin) CEC Dock?"""
    return b"CEC RT-950 Manager" in image


def up(n):
    return (n + SECTOR - 1) & ~(SECTOR - 1)


def text(data, at, length):
    return data[at:at + length].split(b"\0")[0].decode("utf-8", "replace").strip()


def parse(data):
    """A .cpk's name, version, kind and the room it takes; ValueError if the radio would refuse it."""
    if len(data) < 256 or data[:4] != b"CPK1":
        raise ValueError("this is not a CEC Dock package (.cpk)")
    version, _api, size, crc = struct.unpack_from("<HHII", data, 4)
    if version != 1 or not 0x101 <= size <= 0x20000:
        raise ValueError("a package of an unknown kind")
    if len(data) < size or zlib.crc32(data[:12] + bytes(4) + data[16:size]) != crc:
        raise ValueError("the package is damaged or cut short: download it again")
    kind, role, settings, data_kb = struct.unpack_from("<HHHH", data, 120)
    return {"name": text(data, 16, 16), "version": text(data, 32, 8), "author": text(data, 40, 16), "about": text(data, 56, 64),
            "kind": KINDS.get(kind, "?"), "role": role, "size": size,
            "room": up(size) + up(data_kb * 1024) + (SECTOR if settings else 0)}


def installed(flash):
    """[(address, package)], by the firmware's own rules"""
    out = []
    for start, length in AREAS:
        at, end = start, min(start + length, len(flash))
        while at < end:
            word = flash[at:at + 4]
            if word == b"CPK1":
                try:
                    p = parse(flash[at:end])
                except ValueError:
                    at += SECTOR
                    continue
                out.append((at, p))
                at += p["room"]
            elif word == b"FREE":
                n = struct.unpack_from("<I", flash, at + 4)[0]
                at += n if n >= SECTOR and n % SECTOR == 0 and at + n <= end else SECTOR
            else:
                at += SECTOR
    return out


def gaps(flash):
    """[(address, length)] of the room between packages"""
    out = []
    taken = {at: p["room"] for at, p in installed(flash)}
    for start, length in AREAS:
        at = since = start
        while at < start + length:
            if at in taken:
                if at > since:
                    out.append((since, at - since))
                at += taken[at]
                since = at
            else:
                at += SECTOR
        if at > since:
            out.append((since, at - since))
    return out


def remove(flash, name):
    """-> how many packages of that name went"""
    n = 0
    for at, p in installed(flash):
        if p["name"].lower() == name.lower():
            flash[at:at + p["room"]] = b"\xff" * p["room"]
            n += 1
    return n


def add(flash, data):
    """Install a package into the image; an older one of the same name goes first. -> (address, package)"""
    if len(flash) < 4 << 20:
        raise ValueError("the image of the SPI flash must be 4 MB or more")
    p = parse(data)
    before = bytes(flash)
    remove(flash, p["name"])
    if len(installed(flash)) >= MOST:
        flash[:] = before
        raise ValueError("the radio holds %d packages at most" % MOST)
    fit = [(length, at) for at, length in gaps(flash) if length >= p["room"]]
    if not fit:
        flash[:] = before
        raise ValueError("no room for %s: it needs %d KB in one piece" % (p["name"], p["room"] >> 10))
    at = min(fit)[1]
    area = next((s, n) for s, n in AREAS if s <= at < s + n)
    known = {a for a, _ in installed(flash)}
    for s in range(area[0], area[0] + area[1], SECTOR):      # what another firmware left there would hide the whole area
        if not any(a <= s < a + q["room"] for a, q in installed(flash)) and s not in known and flash[s:s + 4] not in (b"FREE", b"\xff" * 4):
            flash[s:s + SECTOR] = b"\xff" * SECTOR
    flash[at:at + p["room"]] = b"\xff" * p["room"]
    flash[at:at + p["size"]] = data[:p["size"]]
    return at, p


def add_patch(flash, data):
    if data[:4] != b"SSBP" or len(data) > 0x4000:
        raise ValueError("this is not a CEC SSB patch")
    flash[PATCH:PATCH + 0x4000] = data.ljust(0x4000, b"\xff")


def files(flash):
    """disk0's files: name -> {id, size, type, packed, sectors in order}"""
    parts, out = {}, {}
    for start, end in DISK:
        for at in range(start, end, SECTOR):
            magic, number, index, alive = struct.unpack_from("<2sHHH", flash, at)
            if magic == b"FT" and alive == 0xFFFF:
                parts.setdefault(number, {})[index] = at
    for number, p in parts.items():
        if 0 in p and sorted(p) == list(range(len(p))):
            size, kind = struct.unpack_from("<IB", flash, p[0] + 8)
            name = bytes(flash[p[0] + 0x18:p[0] + 0x34]).split(b"\0")[0].decode("ascii", "replace")
            out[name] = {"id": number, "size": size, "type": kind, "packed": flash[p[0] + 0x17] == 1, "at": [p[i] for i in range(len(p))]}
    return out


def disk_free(flash):
    """Bytes a new file can have"""
    blank = b"\xff" * SECTOR
    return max(0, sum(flash[at:at + SECTOR] == blank for start, end in DISK for at in range(start, end, SECTOR)) - 1) * (SECTOR - HEAD)


def read_file(flash, name):
    """A file's bytes as they are stored (packed ones stay packed)"""
    f = files(flash)[name]
    return b"".join(bytes(flash[at + HEAD:at + SECTOR]) for at in f["at"])[:f["size"]]


def remove_file(flash, name):
    have = files(flash).get(name)
    for at in have["at"] if have else ():
        flash[at:at + SECTOR] = b"\xff" * SECTOR
    return bool(have)


def put_file(flash, name, data, kind=None):
    """Write a file to disk0 the way the firmware does, over one with the same name"""
    if not re.fullmatch(r"([a-z0-9_\-]{1,11}/)?[ -.0-~]{1,27}", name) or len(name) > 27:
        raise ValueError("a disk0 name is up to 27 plain letters, with at most one folder: %s" % name)
    if not data:
        raise ValueError("%s is empty" % name)
    if kind is None:
        kind = TYPES.get(name.lower(), TYPES.get(os.path.splitext(name)[1].lower(), 2))
    old = files(flash).get(name)
    need = -(-len(data) // (SECTOR - HEAD))
    blank = b"\xff" * SECTOR
    room = [at for start, end in DISK for at in range(start, end, SECTOR) if flash[at:at + SECTOR] == blank or (old and at in old["at"])]
    if len(room) <= need:                                    # the firmware keeps one sector for itself
        raise ValueError("no room on disk0 for %s: %d KB needed, %d KB free" % (name, len(data) + 1023 >> 10, disk_free(flash) >> 10))
    remove_file(flash, name)
    number = max((f["id"] for f in files(flash).values()), default=0) + 1
    for i, at in enumerate(room[:need]):
        head = bytearray(b"\xff" * HEAD)
        struct.pack_into("<2sHH", head, 0, b"FT", number, i)
        if i == 0:
            struct.pack_into("<IBBH", head, 8, len(data), kind, 0, 0)
            head[0x16:0x18] = b"\1\0"
            head[0x18:0x19 + len(name)] = name.encode("ascii") + b"\0"
        part = data[i * (SECTOR - HEAD):(i + 1) * (SECTOR - HEAD)]
        flash[at:at + SECTOR] = head + part + b"\xff" * (SECTOR - HEAD - len(part))
    return name


def has_fonts(flash):
    return flash[FONTS:FONTS + 4] == b"CFNP"


def add_fonts(flash, base):
    """The fonts out of `base`, the flash image of the author's web emulator (made of free fonts, says its page).
    The pack for apps replaces an older one; the factory places are filled only where this image has nothing."""
    size, crc = struct.unpack_from("<II", base, FONTS + 8)
    if not has_fonts(base) or not 0 < size <= FONTS_ROOM - 64:
        raise ValueError("no fonts where they were expected in the author's image")
    pack = base[FONTS:FONTS + 64 + size]
    if zlib.crc32(pack[64:]) != crc:
        raise ValueError("the fonts are damaged: download them again")
    flash[FONTS:FONTS + FONTS_ROOM] = pack.ljust(FONTS_ROOM, b"\xff")
    for start, end in LETTERS:
        for at in range(start, end, SECTOR):
            if flash[at:at + SECTOR] == b"\xff" * SECTOR:
                flash[at:at + SECTOR] = base[at:at + SECTOR]


def from_zip(data):
    """A CEC release or a zipped app: ({name: bytes} of .btf, of .cpk, of .cecpatch)"""
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        files = {os.path.basename(i.filename): z.read(i) for i in z.infolist()
                 if i.file_size < 4 << 20 and i.filename.lower().endswith((".btf", ".cpk", ".cecpatch"))}
    return [{n: d for n, d in files.items() if n.lower().endswith(e)} for e in (".btf", ".cpk", ".cecpatch")]


def add_file(flash, name, data):
    """A .cpk, a .cecpatch or a .zip with them -> what was done, in words"""
    if data[:2] == b"PK":
        _, apps, patches = from_zip(data)
    else:
        apps, patches = ({}, {name: data}) if data[:4] == b"SSBP" else ({name: data}, {})
    if not apps and not patches:
        raise ValueError("%s: nothing to install in it" % name)
    done = []
    # a skin first: the radio takes the first one it finds
    for d in sorted(apps.values(), key=lambda d: d[120:121] != b"\1"):
        at, p = add(flash, d)
        done.append("%s %s (%s) at 0x%06X" % (p["name"], p["version"], p["kind"], at))
    for d in patches.values():
        add_patch(flash, d)
        done.append("the SSB patch")
    return done


def fetch(url, timeout=60):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "rt950-emulator"}), timeout=timeout) as r:
        return r.read()


def fonts_image(timeout=60):
    data = gzip.decompress(fetch(STORE + "emulator/base.bin.gz", timeout))
    if len(data) != 4 << 20:
        raise ValueError("the author's flash image has another size than expected")
    return data


def catalog():
    return json.loads(fetch(STORE + "catalog.json"))["apps"]


def shared():
    """The store's data files for disk0, newest version of each"""
    return json.loads(fetch(STORE + "data.json"))["data"]


def add_shared(flash, entry):
    """Download a data entry of the store (it may be several files) and put it on disk0 -> names"""
    got = []
    for f in [entry] + entry.get("extra", []):
        data = fetch(STORE + f["file"])
        if hashlib.sha256(data).hexdigest() != f["sha256"]:
            raise ValueError("%s does not match the store's SHA-256 sum: try later" % f["target"])
        got.append((f["target"], data, f["type"]))
    return [put_file(flash, *g) for g in got]


def from_store(slug, apps=None):
    """The package of an App Store entry, checked against the store's own sum"""
    entry = next((a for a in apps or catalog() if a["slug"] == slug), None)
    if entry is None:
        raise ValueError("the App Store has no %s" % slug)
    if not re.fullmatch(r"apps/[\w.\-]+/[\w.\-]+/[\w.\-]+\.cpk", entry["cpk"]) or ".." in entry["cpk"]:
        raise ValueError("the App Store gives a strange address for %s" % slug)
    data = fetch(STORE + entry["cpk"])
    if hashlib.sha256(data).hexdigest() != entry["sha256"]:
        raise ValueError("%s does not match the App Store's SHA-256 sum" % slug)
    return data


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("what", choices=["fonts", "store", "data", "get", "add", "put", "list", "remove"])
    ap.add_argument("args", nargs="*", help="SPI image, then files or names")
    a = ap.parse_args()
    if a.what == "store":
        word = " ".join(a.args).lower()
        for e in catalog():
            if word in (e["slug"] + e["name"] + e["desc"] + " ".join(e["categories"])).lower():
                print("%-20s %-18s %-7s %3d KB  %s" % (e["slug"], e["name"], e["version"], (e["size"] + 1023) // 1024, e["desc"]))
        return 0
    if a.what == "data":
        word = " ".join(a.args).lower()
        for e in shared():
            if word in (e["slug"] + e["title"] + e["category"] + e["target"]).lower():
                print("%-50s %-14s %4d KB  %s" % (e["slug"], e["target"], (e["size"] + 1023) // 1024, e["title"]))
        return 0
    alone = a.what in ("list", "fonts")
    if not a.args or (not alone and len(a.args) < 2):
        ap.error("give the SPI image%s" % ("" if alone else " and what to %s" % a.what))
    path = a.args[0]
    with open(path, "rb") as f:
        flash = bytearray(f.read())
    said = []
    try:
        if a.what == "fonts":
            add_fonts(flash, fonts_image())
            said.append("the fonts are in place")
        elif a.what == "get":
            apps = catalog()
            for slug in a.args[1:]:
                entry = None if any(e["slug"] == slug for e in apps) else next((e for e in shared() if e["slug"] == slug), None)
                if entry:
                    said.append("on disk0: " + ", ".join(add_shared(flash, entry)))
                    continue
                said.append("installed " + ", ".join(add_file(flash, slug, from_store(slug, apps))))
        elif a.what == "add":
            for n in a.args[1:]:
                with open(n, "rb") as f:
                    said.append("installed " + ", ".join(add_file(flash, n, f.read())))
        elif a.what == "put":
            with open(a.args[1], "rb") as f:
                said.append("on disk0: " + put_file(flash, a.args[2] if len(a.args) > 2 else os.path.basename(a.args[1]), f.read()))
        elif a.what == "remove":
            for n in a.args[1:]:
                if not remove(flash, n) and not remove_file(flash, n):
                    raise ValueError("no package and no file named %s" % n)
                said.append("removed " + n)
    except (OSError, ValueError, zipfile.BadZipFile, EOFError) as e:
        sys.exit(str(e))
    if a.what == "list":
        for at, p in installed(flash):
            print("0x%06X  %-16s %-7s %-8s %3d KB  %s" % (at, p["name"], p["version"], p["kind"], p["room"] >> 10, p["about"]))
        g = gaps(flash)
        print("free: %d KB, the largest piece %d KB" % (sum(n for _, n in g) >> 10, max((n for _, n in g), default=0) >> 10))
        for name, f in sorted(files(flash).items()):
            print("disk0:    %-27s %6d bytes%s" % (name, f["size"], " (packed)" if f["packed"] else ""))
        print("disk0: %d KB free" % (disk_free(flash) >> 10))
    else:
        with open(path, "wb") as f:
            f.write(flash)
        print("\n".join(said))
        if not has_fonts(flash):
            print("apps will show no text until: python tools/cec_apps.py fonts " + path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
