#!/usr/bin/env python3
import json
import re
import sys
from pathlib import Path

USAGE = """Usage: benchmark/score/single_level/r7.py --duty a|b
       benchmark/score/single_level/r7.py --split BATCH a|b adaptive-rs|adaptive OUT [--prefix P]
       benchmark/score/single_level/r7.py --ratio a|b adaptive-rs|adaptive ARRIVED
       benchmark/score/single_level/r7.py --vs-fixed-hi a|b adaptive-rs|adaptive ARRIVED
       benchmark/score/single_level/r7.py --verdict a|b SCORE"""

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from benchmark.score.single_level import r4 as r4_select     # noqa: E402
from benchmark.score.single_level import r5 as r5_select     # noqa: E402
from benchmark.score.single_level import r6 as r6_select     # noqa: E402
from benchmark import lib  # noqa: E402

PILOT = "pcn-r5-pilot.json"
LEVELS = {
    "a": {"prefix": "pcn-r7a-", "control": "pcn-r7a-control", "name": "R7 a"},
    "b": {"prefix": "pcn-r7b-", "control": "pcn-r7b-control", "name": "R7 b"},
}
r6_select.LEVELS.update(LEVELS)
BAND_B = (0.40, 0.80)
DROP_PRIMARY = 50
DROP_FALLBACK = 100
P7_ERR_FALSIFY = 0.039


def _pilot(frozen=None):
    try:
        return json.loads((Path(frozen) / PILOT if frozen else lib.single_level_file(PILOT)).read_text())
    except (OSError, ValueError):
        return None


def duty_a(frozen=None):
    d = _pilot(frozen)
    t = (d or {}).get("selection_text", "")
    m = re.findall(r"^selected_duty=([0-9.]+)$", t, re.M)
    if len(m) != 1 or r6_select.FORCED_RE.search(t):
        return None
    return m[0]


def duty_b(frozen=None):
    d = _pilot(frozen)
    a = duty_a(frozen)
    if d is None or a is None:
        return None, None, ["no R5 pilot"]
    grid = r5_select.GRID
    n = len(d.get("rounds", []))
    k = r4_select.need(n, r5_select.KEEP)
    stats = {g: r5_select.duty_stats(d, g) for g in grid}
    lines = []

    def pick(cap):
        for i, g in enumerate(grid):
            if g <= float(a):
                continue
            s = stats[g]
            ok = (len(s["vals"]) >= k and s["pairs"] >= k and s["conf"] == s["pairs"]
                  and BAND_B[0] <= s["med"] <= BAND_B[1] and s["drops"] is not None and s["drops"] <= cap)
            nb = stats[grid[i + 1]] if i + 1 < len(grid) else None
            ok = ok and nb is not None and len(nb["vals"]) >= k and nb["med"] >= BAND_B[0]
            if ok:
                return g
        return None

    b = pick(DROP_PRIMARY)
    if b is not None:
        return r5_select.dtxt(b), "primary", lines
    lines.append(f"primary drops <= {DROP_PRIMARY}: none")
    b = pick(DROP_FALLBACK)
    if b is not None:
        return r5_select.dtxt(b), "fallback", lines + [f"fallback (drops <= {DROP_FALLBACK}): {r5_select.dtxt(b)}"]
    return None, None, lines + [f"fallback (drops <= {DROP_FALLBACK}): none"]


def verdict(level, text):
    tag = LEVELS[level]["name"]
    p6 = re.search(r"^verdicts .*P6=(\w+)", text or "", re.M)
    p8 = re.search(r"^verdicts .*P8=(\w+)", text or "", re.M)
    err = re.search(r"mean relative error under the bound\n\s+([0-9.eE+-]+)", text or "")
    rt = re.search(rf"^{tag} adaptive-rs ratio .*= ([0-9.eE+-]+) over", text or "", re.M)
    want = f"adaptive-rs P6 HIT, ratio <= {r4_select.RATIO_MAX}"
    if not p6 or not rt:
        return [f"{tag}: no P6/ratio", f"{tag} verdict: NOT APPLICABLE",
                f"{tag} interpretation: not applicable"]
    r = float(rt.group(1))
    hit = p6.group(1) == "HIT" and r <= r4_select.RATIO_MAX
    out = [f"{tag}: {want}? P6={p6.group(1)}, ratio {r:.6g}", f"{tag} verdict: {'HIT' if hit else 'MISS'}"]
    if not hit:
        out.append(f"{tag} interpretation: no HIT to interpret")
    else:
        e = float(err.group(1)) if err else None
        shed = (p8 and p8.group(1) == "MISS") or (e is not None and e > P7_ERR_FALSIFY)
        out.append(f"{tag} interpretation: " + (
            f"P6 met by shedding, as fixed-lo does (P8={p8.group(1) if p8 else '-'}, mean relative error {e}), not restored"
            if shed else f"restored: P8={p8.group(1) if p8 else '-'}, mean relative error {e} (not above {P7_ERR_FALSIFY})"))
    return out


def main(argv):
    if len(argv) == 2 and argv[0] == "--duty" and argv[1] in LEVELS:
        d = duty_a() if argv[1] == "a" else duty_b()[0]
        if d is None:
            print(f"r7_select: no {argv[1]} duty", file=sys.stderr)
            return 1
        print(d)
        return 0
    if len(argv) == 3 and argv[0] == "--verdict" and argv[1] in LEVELS:
        try:
            t = Path(argv[2]).read_text()
        except OSError:
            t = ""
        print("\n".join(verdict(argv[1], t)))
        return 0
    if argv and argv[0] in ("--split", "--ratio", "--vs-fixed-hi") and len(argv) > 2 \
            and (argv[2] if argv[0] == "--split" else argv[1]) in LEVELS:
        return r6_select.main(argv)
    print(USAGE, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
