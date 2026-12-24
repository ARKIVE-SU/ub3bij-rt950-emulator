#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Build a clean-room portable ZIP bundle of the UB3BIJ RT-950 Pro Emulator.

    python tools/make_bundle.py [--out rt950-emulator-portable.zip] [--renode-dir PATH] [--dry-run]

Stages only the public clean-room files into a temporary directory, strips local
paths from docs/ru/05-zhurnal.md, runs tools/audit_clean.py --strict on the staged
source tree, and optionally bundles portable Renode afterwards.
"""
import argparse
import hashlib
import os
import re
import shutil
import sys
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import audit_clean  # noqa: E402

ROOT_FILES = [
    "README.md",
    "README.ru.md",
    "rt950.py",
    "LICENSE",
    "PROVENANCE.md",
    "start.bat",
    "start.sh",
    "start-webui.bat",
    "start-webui.sh",
    "start-preflight.bat",
    "start-preflight.sh",
    "Dockerfile",
    ".dockerignore",
    ".gitignore",
]

SKIP_NAMES = {"__pycache__", ".git", ".DS_Store"}


def _is_excluded_doc(rel: str) -> bool:
    norm = rel.replace("\\", "/")
    return (
        norm.startswith("docs/02")
        or norm.startswith("docs/03")
        or norm.startswith("docs/04")
        or norm.startswith("docs/ru/07")
    )


def _copy_tree(src_root: str, dst_root: str, sub: str, skip_out: bool = False, filter_docs: bool = False) -> None:
    base = os.path.join(src_root, sub)
    if not os.path.isdir(base):
        return
    for dp, dns, fns in os.walk(base):
        rel_dp = os.path.relpath(dp, src_root).replace("\\", "/")
        dns[:] = [
            d for d in dns
            if d not in SKIP_NAMES and not (skip_out and rel_dp == "emu" and d == "out")
        ]
        for fn in fns:
            if fn.endswith(".pyc"):
                continue
            rel = os.path.join(rel_dp, fn).replace("\\", "/")
            if filter_docs and _is_excluded_doc(rel):
                continue
            sp = os.path.join(src_root, rel)
            dp_file = os.path.join(dst_root, rel)
            os.makedirs(os.path.dirname(dp_file), exist_ok=True)
            shutil.copyfile(sp, dp_file)


def stage_clean_tree(src_root: str, stage: str) -> int:
    for fn in ROOT_FILES:
        sp = os.path.join(src_root, fn)
        if os.path.isfile(sp):
            shutil.copyfile(sp, os.path.join(stage, fn))
    _copy_tree(src_root, stage, "emu", skip_out=True)
    _copy_tree(src_root, stage, "tools")
    _copy_tree(src_root, stage, "examples")
    _copy_tree(src_root, stage, "docs", filter_docs=True)
    _copy_tree(src_root, stage, "LICENSES")
    scen_src = os.path.join(src_root, "tests", "scenarios")
    if os.path.isdir(scen_src):
        scen_dst = os.path.join(stage, "tests", "scenarios")
        os.makedirs(scen_dst, exist_ok=True)
        for fn in os.listdir(scen_src):
            if fn.endswith(".json"):
                shutil.copyfile(os.path.join(scen_src, fn), os.path.join(scen_dst, fn))
    svd = os.path.join(src_root, "ref", "at32f403a.svd")
    if os.path.isfile(svd):
        os.makedirs(os.path.join(stage, "ref"), exist_ok=True)
        shutil.copyfile(svd, os.path.join(stage, "ref", "at32f403a.svd"))

    zh = os.path.join(stage, "docs", "ru", "05-zhurnal.md")
    if os.path.isfile(zh):
        txt = open(zh, "r", encoding="utf-8").read()
        txt = re.sub(r"`?[A-Z]:\\[^`\s]+`?", "локальный архив", txt)
        open(zh, "w", encoding="utf-8", newline="\n").write(txt)

    for sh_name in ("start.sh", "start-webui.sh", "start-preflight.sh"):
        sh = os.path.join(stage, sh_name)
        if os.path.isfile(sh):
            with open(sh, "rb") as f:          # read first: opening for writing empties it
                text = f.read().replace(b"\r\n", b"\n")
            with open(sh, "wb") as f:
                f.write(text)

    count = 0
    for _, _, fns in os.walk(stage):
        count += len(fns)
    return count


PY_FILES = re.compile(r"(python\.exe|python3\d*\.dll|vcruntime\d+(_1)?\.dll|LICENSE\.txt)$", re.I)
# Pillow, and bleak with what it needs on Windows (Bluetooth, for tools/ble_backup.py)
PY_PACKAGES = re.compile(r"(PIL|pillow-.*|bleak|bleak-.*|winrt|winrt_.*|async_timeout|async_timeout-.*|typing_extensions-.*)$", re.I)
PY_SKIP = {"__pycache__", "test", "tests", "idlelib", "tkinter", "turtledemo", "lib2to3", "ensurepip", "distutils"}


def python_files(python_dir: str):
    """(path, path in the archive) of a Windows CPython reduced to what the emulator needs: standard library, Pillow, bleak."""
    for fn in sorted(os.listdir(python_dir)):
        if PY_FILES.match(fn):
            yield os.path.join(python_dir, fn), fn
    for top in ("DLLs", "Lib"):
        for dp, dns, fns in os.walk(os.path.join(python_dir, top)):
            rel = os.path.relpath(dp, python_dir).replace("\\", "/")
            if rel == "Lib/site-packages":
                dns[:] = [d for d in dns if PY_PACKAGES.match(d)]
                if "typing_extensions.py" in fns:
                    yield os.path.join(dp, "typing_extensions.py"), rel + "/typing_extensions.py"
                continue
            dns[:] = [d for d in dns if d not in PY_SKIP]
            for fn in sorted(fns):
                if not re.search(r"\.pyc$|^_test|^(_tkinter|tcl|tk)|^direct_url\.json$|\.pyi$", fn, re.I):
                    yield os.path.join(dp, fn), rel + "/" + fn


def write_zip(stage: str, out_zip: str, renode_dir: str = "", python_dir: str = "", demo: str = "") -> int:
    count = 0
    with zipfile.ZipFile(out_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for dp, _, fns in os.walk(stage):
            for fn in sorted(fns):
                fp = os.path.join(dp, fn)
                arc = os.path.relpath(fp, stage).replace("\\", "/")
                zf.write(fp, arc)
                count += 1
        if renode_dir:
            if not os.path.isdir(renode_dir):
                raise FileNotFoundError("renode directory not found: %s" % renode_dir)
            prefix = "tools-bin/renode_1.17.1-portable"
            for dp, dns, fns in os.walk(renode_dir):
                if dp == renode_dir:
                    dns[:] = [d for d in dns if d != "tests"]
                for fn in sorted(fns):
                    fp = os.path.join(dp, fn)
                    arc = prefix + "/" + os.path.relpath(fp, renode_dir).replace("\\", "/")
                    zf.write(fp, arc)
                    count += 1
        for fp, rel in python_files(python_dir) if python_dir else ():
            zf.write(fp, "python/" + rel)
            count += 1
        if demo:
            zf.write(demo, "examples/hello-rt950/hello.btf")
            count += 1
    return count


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--src", default=ROOT, help="source repository directory")
    ap.add_argument("--out", default="rt950-emulator-portable.zip", help="output ZIP path")
    ap.add_argument("--renode-dir", default="", help="optional portable Renode directory to include")
    ap.add_argument("--python-dir", default="", help="optional Windows CPython (with Pillow) to include, reduced")
    ap.add_argument("--demo", default="", help="optional hello.btf built from examples/hello-rt950, for the start page")
    ap.add_argument("--dry-run", action="store_true", help="stage and audit without writing a ZIP")
    ap.add_argument("--sha256", action="store_true", help="write <out>.sha256 checksum file next to the ZIP")
    a = ap.parse_args()

    with tempfile.TemporaryDirectory() as stage:
        nfiles = stage_clean_tree(a.src, stage)
        issues = audit_clean.audit(stage, strict=True)
        if issues:
            for item in issues:
                print(item)
            raise SystemExit("bundle audit failed (%d issue(s))" % len(issues))
        if a.dry_run:
            print("DRY RUN OK (%d clean files, 0 audit issues)" % nfiles)
            return
        total = write_zip(stage, a.out, renode_dir=a.renode_dir,
                          python_dir=a.python_dir, demo=a.demo)
    print("Wrote %s (%d files, %d bytes, 0 audit issues)" % (a.out, total, os.path.getsize(a.out)))
    if a.sha256:
        h = hashlib.sha256()
        with open(a.out, "rb") as f:
            for chunk in iter(lambda: f.read(65536), b""):
                h.update(chunk)
        digest = h.hexdigest()
        sha_path = a.out + ".sha256"
        with open(sha_path, "w", encoding="utf-8", newline="\n") as f:
            f.write("%s  %s\n" % (digest, os.path.basename(a.out)))
        print("SHA-256 -> %s (%s)" % (sha_path, digest))


if __name__ == "__main__":
    main()
