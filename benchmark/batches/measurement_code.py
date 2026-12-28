#!/usr/bin/env python3
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FILES = ("benchmark/", "src/", "tools/build/", "Makefile")


def main(argv):
    if len(argv) != 3 or argv[1] != "--mark":
        print("usage: measurement_code.py <preregistration> --mark <mark>", file=sys.stderr)
        return 2
    doc, _, mark = argv
    try:
        m = re.search(r"<!--\s*" + re.escape(mark) + r"\s*([0-9a-f]{7,40})\s*-->", Path(doc).read_text())
    except OSError:
        m = None
    if not m:
        print(f"measurement_code: refusing -- {doc}: no {mark} sha", file=sys.stderr)
        return 3
    sha = m.group(1)
    r = subprocess.run(["git", "-C", str(ROOT), "diff", "--quiet", sha, "HEAD", "--", *FILES],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print(f"measurement_code: refusing -- measurement code differs from {sha} "
              f"({r.stderr.strip() or 'exit ' + str(r.returncode)})", file=sys.stderr)
        return 3
    print(f"measurement_code: {sha} matches HEAD")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
