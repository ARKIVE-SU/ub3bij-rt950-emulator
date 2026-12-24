#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""One-command locator and installer for portable Renode 1.17.1.

    python tools/setup_renode.py --check
    python tools/setup_renode.py --install [--platform windows|linux|linux-arm64] [--force]
    python tools/setup_renode.py --url-only [--platform windows|linux|linux-arm64]

Installs the official portable Renode build into:
    tools-bin/renode_1.17.1-portable/
so emu/run.py, tools/preflight.py, and CI workflows find it automatically.
"""
import argparse
import hashlib
import os
import platform
import shutil
import stat
import sys
import tarfile
import tempfile
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
RENODE_VERSION = "1.17.1"
DEFAULT_DEST = os.path.join(ROOT, "tools-bin", "renode_%s-portable" % RENODE_VERSION)

BASE = "https://github.com/renode/renode/releases/download/v1.17.1/"
# the release's own files and their SHA-256, as GitHub lists them
RELEASES = {
    "windows": ("renode-1.17.1.windows-portable.zip", "226e7f984e9532847733ef3befe11063a225991e6ad7e7c1423d1f59edf2e744"),
    "linux": ("renode-1.17.1.linux-portable.tar.gz", "ac94177678f0ad8f76f0a95bb1b8ad666b448d9a71545b1a06c80b3a847f8d9c"),
    "linux-arm64": ("renode-1.17.1.linux-arm64-portable.tar.gz", "b5f3a084a760d9efb27655bf0e6e030b81a1265801ea1104e0fdf0ca43b5100e"),
}
RELEASE_URLS = {plat: BASE + name for plat, (name, _) in RELEASES.items()}


def detect_platform(override: str = "") -> str:
    if override:
        p = override.strip().lower()
        if p in RELEASE_URLS:
            return p
        raise ValueError("unsupported platform %r (choose: %s)" % (override, ", ".join(RELEASE_URLS)))
    sysname = platform.system().lower()
    if "windows" in sysname:
        return "windows"
    if "linux" in sysname:
        return "linux-arm64" if platform.machine().lower() in ("aarch64", "arm64") else "linux"
    raise RuntimeError("unsupported OS %r; install Renode %s manually and set RENODE=/path/to/renode" % (sysname, RENODE_VERSION))


def release_url(plat: str) -> str:
    return RELEASE_URLS[detect_platform(plat)]


def binary_name(plat: str) -> str:
    return "renode.exe" if plat == "windows" else "renode"


def find_renode(root: str = ROOT) -> str:
    env = os.environ.get("RENODE", "").strip()
    if env and os.path.isfile(env):
        return os.path.abspath(env)
    for plat in ("windows", "linux"):
        cand = os.path.join(root, "tools-bin", "renode_%s-portable" % RENODE_VERSION, binary_name(plat))
        if os.path.isfile(cand):
            return os.path.abspath(cand)
    found = shutil.which("renode")
    return os.path.abspath(found) if found else ""


def _copy_extracted(extract_root: str, dest_dir: str, bname: str) -> None:
    entries = [e for e in os.listdir(extract_root) if e != "__MACOSX"]
    src_root = extract_root
    if len(entries) == 1:
        sub = os.path.join(extract_root, entries[0])
        if os.path.isdir(sub):
            src_root = sub
    if os.path.isdir(dest_dir):
        shutil.rmtree(dest_dir)
    os.makedirs(os.path.dirname(os.path.abspath(dest_dir)), exist_ok=True)
    shutil.move(src_root, dest_dir)
    exe = os.path.join(dest_dir, bname)
    if not os.path.isfile(exe):
        raise RuntimeError("extracted archive did not contain expected binary: %s" % exe)
    if os.name != "nt":
        mode = os.stat(exe).st_mode
        os.chmod(exe, mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def install_renode(dest_dir: str = DEFAULT_DEST, plat: str = "", force: bool = False) -> str:
    plat = detect_platform(plat)
    bname = binary_name(plat)
    target_bin = os.path.join(dest_dir, bname)
    if os.path.isfile(target_bin) and not force:
        return os.path.abspath(target_bin)

    url = release_url(plat)
    suffix = ".zip" if url.endswith(".zip") else ".tar.gz"
    with tempfile.TemporaryDirectory(prefix="renode-setup-") as tmp:
        archive = os.path.join(tmp, "renode" + suffix)
        extract_root = os.path.join(tmp, "extract")
        os.makedirs(extract_root, exist_ok=True)
        print("Downloading %s ..." % url, flush=True)
        urllib.request.urlretrieve(url, archive)
        with open(archive, "rb") as f:
            got = hashlib.sha256(f.read()).hexdigest()
        if got != RELEASES[plat][1]:
            raise RuntimeError("the download is damaged or not the expected file (SHA-256 %s)" % got)
        print("Extracting to %s ..." % dest_dir, flush=True)
        if suffix == ".zip":
            with zipfile.ZipFile(archive, "r") as zf:
                zf.extractall(extract_root)
        else:
            with tarfile.open(archive, "r:gz") as tf:
                tf.extractall(extract_root)
        _copy_extracted(extract_root, dest_dir, bname)
    return os.path.abspath(target_bin)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="check if Renode is already available")
    ap.add_argument("--install", action="store_true", help="download and install portable Renode %s" % RENODE_VERSION)
    ap.add_argument("--force", action="store_true", help="re-download even if already installed")
    ap.add_argument("--platform", choices=sorted(RELEASE_URLS), default="")
    ap.add_argument("--dest", default=DEFAULT_DEST)
    ap.add_argument("--url-only", action="store_true", help="print the official archive URL and exit")
    a = ap.parse_args()

    if a.url_only:
        print(release_url(a.platform))
        return
    if a.install:
        path = install_renode(dest_dir=a.dest, plat=a.platform, force=a.force)
        print("OK  Renode ready: %s" % path)
        return
    found = find_renode()
    if found:
        print("OK  Renode found: %s" % found)
        return
    print("Renode %s not found. Run: python tools/setup_renode.py --install" % RENODE_VERSION)
    sys.exit(1)


if __name__ == "__main__":
    main()
