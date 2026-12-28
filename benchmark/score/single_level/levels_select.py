#!/usr/bin/env python3
import json
import math
import re
import subprocess
import sys
from pathlib import Path
from statistics import median

USAGE = """Usage: levels_select.py --select PILOT [--record FILE] [--prefix P] [--one-round-fallback] [--range A-B] [--variant levels2]
       levels_select.py --coverage BATCH LABEL...
       levels_select.py --grid [--variant levels2]
       levels_select.py --verify-frozen SELECTION FROZEN"""

GRID = (36, 38, 40, 41, 42, 43, 43.5, 44, 44.25, 44.5, 44.75, 45, 45.5, 46, 47, 48)
GRID2 = tuple(round(42 + i / 10, 1) for i in range(11))
VARIANTS = {"levels": (GRID, "pc-ldp"), "levels2": (GRID2, "pc-lbp")}
BAND_MIN, BAND_MAX = 200.0, 600.0
RANGE = (2000, 9000)
PILOT_KEEP_FRACTION = 2 / 3
PILOT_CONTROL = "pc-ldp-control"
ROOT = Path(__file__).resolve().parents[3]


def dtxt(d):
    return f"{d:g}"


def pilot_arm(d, variant="levels"):
    return VARIANTS[variant][1] + "-d" + dtxt(d).replace(".", "p")


def pilot_control(variant="levels"):
    return VARIANTS[variant][1] + "-control"


def need(n, fraction):
    return max(1, math.ceil(n * fraction - 1e-9))


def num(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def steal_rate(a):
    if not isinstance(a, dict) or not num(a.get("steal_ticks")) or not num(a.get("frames")) or a["frames"] <= 0:
        return None
    return 1000.0 * a["steal_ticks"] / a["frames"]


def lost(a, rng):
    if (not isinstance(a, dict) or not num(a.get("range_lost")) or a.get("range_frames") != rng[1] - rng[0]
            or a.get("range_covered") != 1):
        return None
    return 1000.0 * a["range_lost"] / (rng[1] - rng[0])


def fmt(x):
    return "-" if x is None else f"{x:.4g}"


def select(d, prefix="", rng=RANGE, variant="levels"):
    grid = VARIANTS[variant][0]
    rounds = [r if isinstance(r, dict) else {} for r in d.get("rounds", [])]
    n = len(rounds)
    k = need(n, PILOT_KEEP_FRACTION)
    ctl = prefix + pilot_control(variant)
    lines = [f"pilot: {n} round(s) attempted; a duty needs results in at least {k}",
             f"rule: the lowest duty in {','.join(map(dtxt, grid))} whose L1 hog median frames lost "
             f"per 1000 of frames {rng[0]}-{rng[1]} is in [{BAND_MIN:g}, {BAND_MAX:g}] (a round's "
             f"result counts only when the window covered the range in its hog run and its "
             f"control), with steal_ticks per 1000 frames above the same round's {PILOT_CONTROL} "
             f"in every round holding both"]
    if variant != "levels":
        lines[1] = lines[1].replace(PILOT_CONTROL, pilot_control(variant))
    chosen, in_band, any_covered = None, [], False
    below, uncovered = [], []
    for dd in grid:
        arm = prefix + pilot_arm(dd, variant)
        vals = []
        for r in rounds:
            h, c = r.get(arm), r.get(ctl)
            v = lost(h, rng)
            if v is not None and isinstance(c, dict) and c.get("range_covered") == 1:
                vals.append(v)
        if len(vals) >= k:
            any_covered = True
        med = median(vals) if vals else None
        pairs = [(r[arm], r[ctl]) for r in rounds if isinstance(r.get(arm), dict) and isinstance(r.get(ctl), dict)]
        conf = sum(1 for a, c in pairs
                   if steal_rate(a) is not None and steal_rate(c) is not None and steal_rate(a) > steal_rate(c))
        reasons = []
        band = len(vals) >= k and BAND_MIN <= med <= BAND_MAX
        if len(vals) < k:
            reasons.append(f"covered results in {len(vals)} round(s), fewer than {k}")
            uncovered.append(dd)
        elif med < BAND_MIN:
            below.append(dd)
            reasons.append(f"median below {BAND_MIN:g}")
        elif med > BAND_MAX:
            reasons.append(f"median above {BAND_MAX:g}")
        if band:
            in_band.append(dd)
        if len(pairs) < k:
            reasons.append(f"{len(pairs)} round(s) with its control, fewer than {k}")
        elif conf < len(pairs):
            reasons.append(f"arrival not shown in {len(pairs) - conf} round(s)")
        ok = not reasons
        if ok and chosen is None:
            chosen = dd
        lines.append(f"duty {dtxt(dd)}: frames lost per 1000 of the range median {fmt(med)} over "
                     f"{len(vals)} covered round(s) [{', '.join(fmt(v) for v in vals)}]; arrival "
                     f"{conf}/{len(pairs)} (steal/1000 frames "
                     f"{', '.join(fmt(steal_rate(a)) for a, _ in pairs)} against control "
                     f"{', '.join(fmt(steal_rate(c)) for _, c in pairs)}) -> "
                     f"{'qualifies' if ok else 'no: ' + '; '.join(reasons)}")
    reason = None
    hidden = [dd for dd in uncovered if dd > max(below, default=float("-inf"))]
    if chosen is None and any_covered and hidden and not in_band:
        reason = (f"not run: the injection window did not cover frames {rng[0]}-{rng[1]} in enough "
                  f"pilot rounds at duty {','.join(map(dtxt, hidden))}, above the highest covered duty "
                  f"below the band")
    elif chosen is None and not any_covered:
        reason = (f"not run: the injection window did not cover frames {rng[0]}-{rng[1]} in "
                  f"enough pilot rounds at any duty")
    elif chosen is None and not in_band:
        reason = (f"not run: no duty in the grid loads L1 into [{BAND_MIN:g}, {BAND_MAX:g}] frames "
                  f"lost per 1000 of the range")
    elif chosen is None:
        reason = (f"not run: duties {','.join(map(dtxt, in_band))} loaded L1 into the band, but "
                  f"steal did not confirm arrival at any of them")
    return lines, chosen, reason


def selection_text(d, prefix="", one_round_fallback=False, rng=RANGE, variant="levels"):
    lines, chosen, reason = select(d, prefix, rng, variant)
    out = list(lines)
    if chosen is None and one_round_fallback and prefix:
        out += [f"ONE-ROUND: the rule selected none ({reason}); the grid's lowest duty is forced",
                "one_round_forced=1"]
        chosen = VARIANTS[variant][0][0]
    elif reason:
        out.append(reason)
    out.append(f"selected_duty={dtxt(chosen) if chosen is not None else 'none'}")
    return "\n".join(out) + "\n", chosen


def record(path, text):
    p = Path(path)
    body = [ln for ln in text.splitlines() if not ln.startswith("selected at ")]
    if p.exists():
        old = [ln for ln in p.read_text().splitlines() if not ln.startswith("selected at ")]
        if old != body:
            print(f"levels_select: refusing -- {p} differs (recorded "
                  f"{next((x for x in old if x.startswith('selected_duty=')), 'nothing')}, now "
                  f"{next((x for x in body if x.startswith('selected_duty=')), 'nothing')})", file=sys.stderr)
            return 3
        print(f"levels_select: {p} matches")
        return 0
    sha = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"],
                         capture_output=True, text=True).stdout.strip() or "-"
    p.write_text(f"selected at {sha}\n" + "\n".join(body) + "\n")
    print(f"levels_select: recorded {p}")
    return 0


def coverage_per_arm(d, labels):
    per = {lab: [0, 0] for lab in labels}
    for r in d.get("rounds", []) if isinstance(d, dict) else []:
        for lab in labels:
            a = r.get(lab) if isinstance(r, dict) else None
            if isinstance(a, dict):
                per[lab][1] += 1
                per[lab][0] += a.get("range_covered") == 1
    return {lab: tuple(v) for lab, v in per.items()}


def verify_frozen(sel_path, frozen_path):
    try:
        live = [x for x in Path(sel_path).read_text().splitlines() if not x.startswith("selected at ")]
        fz = json.loads(Path(frozen_path).read_text())
        frozen = [x for x in fz["selection_text"].splitlines() if not x.startswith("selected at ")]
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"levels_select: refusing -- unreadable ({e})", file=sys.stderr)
        return 3
    again = selection_text(fz, "", False, RANGE, "levels")[0].splitlines()
    if live != frozen:
        print(f"levels_select: refusing -- {sel_path} != {frozen_path}", file=sys.stderr)
        return 3
    if again != frozen:
        print(f"levels_select: refusing -- rule != {frozen_path}", file=sys.stderr)
        return 3
    print(f"levels_select: {sel_path} frozen ok")
    return 0


def main(argv):
    if argv[:1] == ["--grid"] and argv[1:] in ([], ["--variant", "levels"], ["--variant", "levels2"]):
        v = argv[2] if len(argv) == 3 else "levels"
        for d in VARIANTS[v][0]:
            print(dtxt(d), pilot_arm(d, v))
        return 0
    if len(argv) == 3 and argv[0] == "--verify-frozen":
        return verify_frozen(argv[1], argv[2])
    if len(argv) >= 3 and argv[0] == "--coverage":
        try:
            d = json.loads(Path(argv[1]).read_text())
        except (OSError, ValueError):
            d = {}
        per = coverage_per_arm(d, argv[2:])
        k, n = sum(a for a, _ in per.values()), sum(b for _, b in per.values())
        print(f"covered in {k}/{n} runs")
        for lab, (a, b) in per.items():
            print(f"  {lab} {a}/{b}")
        return 0
    if len(argv) >= 2 and argv[0] == "--select":
        path, rest = argv[1], argv[2:]
        opts = {"--record": None, "--prefix": "", "--range": None, "--variant": "levels"}
        fallback = False
        while rest:
            a = rest.pop(0)
            if a == "--one-round-fallback":
                fallback = True
            elif a in opts and rest:
                opts[a] = rest.pop(0)
            else:
                print(USAGE, file=sys.stderr)
                return 2
        rng = RANGE
        if opts["--range"]:
            m = re.fullmatch(r"(\d+)-(\d+)", opts["--range"])
            if not opts["--prefix"] or not m or int(m.group(1)) >= int(m.group(2)):
                print("levels_select: refusing -- --range needs --prefix, A < B", file=sys.stderr)
                return 2
            rng = (int(m.group(1)), int(m.group(2)))
        try:
            d = json.loads(Path(path).read_text())
        except (OSError, ValueError) as e:
            print(f"levels_select: {path}: {e}", file=sys.stderr)
            return 1
        if opts["--variant"] not in VARIANTS:
            print(USAGE, file=sys.stderr)
            return 2
        text, _ = selection_text(d, opts["--prefix"], fallback, rng, opts["--variant"])
        print(text, end="")
        if opts["--record"]:
            return record(opts["--record"], text)
        return 0
    print(USAGE, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
