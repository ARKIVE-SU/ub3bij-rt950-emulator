#!/usr/bin/env python3
# SPDX-License-Identifier: 0BSD
"""Clean-room hygiene and public-repo privacy auditor.

    python tools/audit_clean.py [REPO_DIR] [--strict]

Base mode (used by tools/check_smoke.py):
  - Checks that every .cs and .py source file under emu/ and tools/ has an
    SPDX-License-Identifier header within its first 5 lines.

--strict mode (used before publishing the public repo and in CI):
  - Also forbids firmware/archive binaries (.bin, .btf, .ffw, .img, .tar.gz)
    anywhere outside skipped directories.
  - Also scans text files for local user paths (C:\\Users, F:\\) and private strings.
"""
import argparse
import os
import re
import sys

SKIP_DIRS = {".git", "work", "out", "tools-bin", "dl", "__pycache__"}
FORBIDDEN_EXTS = (".bin", ".btf", ".ffw", ".img", ".tar.gz")
PRIVATE_PATTERNS = [
    (r"1FM3DXNPlidVlaRlJZ5wiml5bXrQurtQv", "private Google Drive folder ID"),
    (r"gdrive", "private Google Drive reference"),
    (r"F:\\", "local Windows F: drive path"),
    (r"C:\\Users", "local Windows user path"),
    (r"sitty", "local username"),
    (r"pengfei", "private contact"),
    (r"bekencorp", "private contact"),
    (r"jay\.mart", "private email"),
]


def should_skip_dir(rel_dir: str, name: str) -> bool:
    if name in SKIP_DIRS:
        return True
    norm = rel_dir.replace("\\", "/")
    if norm == "emu" and name == "out":
        return True
    if norm == "ref" and name == "dl":
        return True
    return False


def audit(root: str, strict: bool = False) -> list:
    issues = []
    root = os.path.abspath(root)

    # 1. SPDX headers on emu/ and tools/ source files
    for sub in ("emu", "tools"):
        base = os.path.join(root, sub)
        if not os.path.isdir(base):
            continue
        for dp, dns, fns in os.walk(base):
            rel_dp = os.path.relpath(dp, root)
            dns[:] = [d for d in dns if not should_skip_dir(rel_dp, d)]
            for fn in fns:
                if not (fn.endswith(".py") or fn.endswith(".cs")):
                    continue
                fp = os.path.join(dp, fn)
                rel = os.path.relpath(fp, root)
                with open(fp, "r", encoding="utf-8", errors="replace") as f:
                    head = "".join(f.readline() for _ in range(5))
                if "SPDX-License-Identifier:" not in head:
                    issues.append("MISSING SPDX: %s" % rel)

    if not strict:
        return issues

    # 2. Strict checks: forbidden binary files & private strings
    for dp, dns, fns in os.walk(root):
        rel_dp = os.path.relpath(dp, root)
        dns[:] = [d for d in dns if not should_skip_dir(rel_dp, d)]
        for fn in fns:
            fp = os.path.join(dp, fn)
            rel = os.path.relpath(fp, root)
            low = fn.lower()
            if any(low.endswith(ext) for ext in FORBIDDEN_EXTS):
                issues.append("FORBIDDEN BINARY: %s" % rel)
                continue
            if rel.replace("\\", "/") == "tools/audit_clean.py":
                continue
            try:
                data = open(fp, "r", encoding="utf-8").read()
            except (UnicodeDecodeError, OSError):
                continue
            for pat, label in PRIVATE_PATTERNS:
                if re.search(pat, data, re.IGNORECASE):
                    issues.append("PRIVACY HIT (%s): %s" % (label, rel))
    return issues


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("root", nargs="?", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    ap.add_argument("--strict", action="store_true", help="also check for forbidden binaries and private paths/strings")
    a = ap.parse_args()

    issues = audit(a.root, strict=a.strict)
    if issues:
        for item in issues:
            print(item)
        print("AUDIT FAILED (%d issue(s))" % len(issues))
        sys.exit(1)
    print("AUDIT OK (0 issues)")


if __name__ == "__main__":
    main()
