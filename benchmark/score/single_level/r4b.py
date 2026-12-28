#!/usr/bin/env python3
import sys
from pathlib import Path
from statistics import median

USAGE = """Usage: benchmark/score/single_level/r4b.py --select PILOT [--record FILE] [--prefix P] [--one-round-fallback]
       benchmark/score/single_level/r4b.py --grid
       benchmark/score/single_level/r4b.py --split BATCH a|b OUT [--prefix P]
       benchmark/score/single_level/r4b.py --ratio a|b ARRIVED
       benchmark/score/single_level/r4b.py --cross SCORE_A SCORE_B"""

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from benchmark.score.single_level.r4 import need, num, steal_rate, above, fmt   # noqa: E402
from benchmark.score.single_level import r4 as r4_select   # noqa: E402

GRID = (42, 42.5, 42.75, 43, 43.25, 43.5, 43.75, 44, 44.25, 44.5, 44.75, 45, 45.5)
BAND_A = (0.20, 0.80)
BAND_B = (0.40, 0.80)
DROP_MAX_B = 50
PILOT_CONTROL = "pc-r4bp-control"
KEEP = 2 / 3
PILOT_ROUNDS = 5
LOADS = ("a", "b")
CONTROL = "pc-r4b-control"


def dtxt(d):
    return f"{d:g}"


def pilot_arm(d):
    return "pc-r4bp-d" + dtxt(d).replace(".", "p")


def duty_stats(d, dd, prefix=""):
    rounds = [r if isinstance(r, dict) else {} for r in d.get("rounds", [])]
    arm, ctl = prefix + pilot_arm(dd), prefix + PILOT_CONTROL
    vals = [r[arm]["over_deadline_frac"] for r in rounds
            if isinstance(r.get(arm), dict) and num(r[arm].get("over_deadline_frac"))]
    drops = [r[arm]["dropped"] for r in rounds if isinstance(r.get(arm), dict) and num(r[arm].get("dropped"))]
    pairs = [(r[arm], r[ctl]) for r in rounds if isinstance(r.get(arm), dict) and isinstance(r.get(ctl), dict)]
    conf = sum(1 for a, c in pairs if above(a, c))
    return {"vals": vals, "med": median(vals) if vals else None, "drops": median(drops) if drops else None,
            "pairs": len(pairs), "conf": conf, "rates": [steal_rate(a) for a, _ in pairs],
            "crates": [steal_rate(c) for _, c in pairs]}


def select(d, prefix=""):
    n = len(d.get("rounds", []))
    k = need(n, KEEP)
    lines = [f"pilot: {n} round(s) attempted; a duty needs results in at least {k}",
             f"rule A (R4's, unchanged): the lowest duty in {','.join(map(dtxt, GRID))} whose "
             f"fixed-hi-probe median over_deadline_frac is in [{BAND_A[0]:.2f}, {BAND_A[1]:.2f}], with "
             f"steal_ticks per 1000 frames above the same round's {PILOT_CONTROL} in every round holding both",
             f"rule B: the lowest duty strictly above A whose median is in [{BAND_B[0]:.2f}, "
             f"{BAND_B[1]:.2f}], with median dropped frames at most {DROP_MAX_B}, arrival as for A"]
    a = b = None
    in_a = []
    stats = {dd: duty_stats(d, dd, prefix) for dd in GRID}

    def neighbour_ok(dd, edge):
        i = GRID.index(dd)
        if i + 1 >= len(GRID):
            return False
        nb = stats[GRID[i + 1]]
        return len(nb["vals"]) >= k and nb["med"] >= edge

    for dd in GRID:
        s = stats[dd]
        reasons = []
        if len(s["vals"]) < k:
            reasons.append(f"results in {len(s['vals'])} round(s), fewer than {k}")
        if s["pairs"] < k:
            reasons.append(f"{s['pairs']} round(s) with its control, fewer than {k}")
        elif s["conf"] < s["pairs"]:
            reasons.append(f"arrival not shown in {s['pairs'] - s['conf']} round(s)")
        base_ok = not reasons
        in_band_a = len(s["vals"]) >= k and BAND_A[0] <= s["med"] <= BAND_A[1]
        if in_band_a:
            in_a.append(dd)
        ok_a = base_ok and in_band_a and neighbour_ok(dd, BAND_A[0])
        if base_ok and in_band_a and not ok_a:
            reasons.append(f"its neighbour above is not at or above {BAND_A[0]:.2f}" if dd != GRID[-1]
                       else "the top of the grid has no neighbour above")
        ok_b = (base_ok and a is not None and dd > a and len(s["vals"]) >= k
                and BAND_B[0] <= s["med"] <= BAND_B[1] and s["drops"] is not None and s["drops"] <= DROP_MAX_B
                and neighbour_ok(dd, BAND_B[0]))
        if ok_a and a is None:
            a = dd
            ok_b = False
        if ok_b and b is None:
            b = dd
        tags = [t for t, ok in (("A", dd == a), ("B", dd == b)) if ok]
        lines.append(f"duty {dtxt(dd)}: over_deadline_frac median {fmt(s['med'])} over {len(s['vals'])} "
                     f"round(s) [{', '.join(fmt(v) for v in s['vals'])}]; median dropped {fmt(s['drops'])}; "
                     f"arrival {s['conf']}/{s['pairs']} (steal/1000 frames "
                     f"{', '.join(fmt(x) for x in s['rates'])} against control "
                     f"{', '.join(fmt(x) for x in s['crates'])}) -> "
                     + (f"selected for load {' and '.join(tags)}" if tags else
                        ("; ".join(reasons) if reasons else "not selected")))
    ra = rb = None
    if a is None:
        ra = (f"not run: no duty in the grid loads the loop into [{BAND_A[0]:.2f}, {BAND_A[1]:.2f}]"
              if not in_a else f"not run: duties {','.join(map(dtxt, in_a))} loaded the loop into "
              f"[{BAND_A[0]:.2f}, {BAND_A[1]:.2f}], but steal did not confirm arrival at any of them, "
              f"or none had its neighbour above at or above {BAND_A[0]:.2f}")
        rb = "not run: load A was not selected"
    elif b is None:
        rb = (f"not run: no duty above A ({dtxt(a)}) in [{BAND_B[0]:.2f}, {BAND_B[1]:.2f}] with at most "
              f"{DROP_MAX_B} dropped frames, arrival shown and its neighbour above at or above "
              f"{BAND_B[0]:.2f}")
    return lines, a, b, ra, rb


def selection_text(d, prefix="", one_round_fallback=False):
    lines, a, b, ra, rb = select(d, prefix)
    out = list(lines)
    if (a is None or b is None) and one_round_fallback and prefix:
        fa = a if a is not None else GRID[0]
        above_a = [g for g in GRID if g > fa]
        fb = b if b is not None else (above_a[0] if above_a else fa)
        out += [f"ONE-ROUND: the rule selected A={dtxt(a) if a is not None else 'none'}, "
                f"B={dtxt(b) if b is not None else 'none'} ({ra or rb}); the missing load(s) are forced",
                "one_round_forced=1"]
        a, b, ra, rb = fa, fb, None, None
    for r in (ra, rb):
        if r:
            out.append(r)
    out.append(f"selected_duty_a={dtxt(a) if a is not None else 'none'}")
    out.append(f"selected_duty_b={dtxt(b) if b is not None else 'none'}")
    return "\n".join(out) + "\n", a, b


def record(path, text):
    import subprocess
    p = Path(path)
    body = [x for x in text.splitlines() if not x.startswith("selected at ")]
    if p.exists():
        old = [x for x in p.read_text().splitlines() if not x.startswith("selected at ")]
        if old != body:
            print(f"r4b_select: refusing -- {p} differs", file=sys.stderr)
            return 3
        print(f"r4b_select: {p} matches")
        return 0
    sha = subprocess.run(["git", "-C", str(ROOT), "rev-parse", "--short", "HEAD"],
                         capture_output=True, text=True).stdout.strip() or "-"
    p.write_text(f"selected at {sha}\n" + "\n".join(body) + "\n")
    print(f"r4b_select: recorded {p}")
    return 0


def split(d, load, prefix=""):
    rounds = []
    for r in d.get("rounds", []):
        r = r if isinstance(r, dict) else {}
        x = {a: r[f"{prefix}{load}-{a}"] for a in r4_select.ARMS if isinstance(r.get(f"{prefix}{load}-{a}"), dict)}
        if isinstance(r.get(prefix + CONTROL), dict):
            x[r4_select.R4_CONTROL] = r[prefix + CONTROL]
        rounds.append(x)
    lines, kept, void = r4_select.arrival({"rounds": rounds})
    lines = [f"load {load.upper()}: " + ln.replace("R4: VOID", f"R4b load {load.upper()}: VOID") for ln in lines]
    return lines, kept, void


def ratio_lines(load, rounds):
    from benchmark.score.nested.quality_shedding import arm_median
    kept = [r for r in rounds if isinstance(r, dict) and r4_select.hit_ok(r)]
    out = [g.replace("guard ", f"load {load.upper()} guard ", 1) for g in r4_select.guards(kept)]
    ad = arm_median(kept, "adaptive", "over_deadline_frac") if kept else None
    pr = arm_median(kept, "fixed-hi-probe", "over_deadline_frac") if kept else None
    if ad is None or pr is None or not pr:
        out.append(f"R4b load {load.upper()} ratio adaptive / fixed-hi-probe over_deadline_frac: - "
                   f"({len(kept)} kept round(s); medians {ad} / {pr})")
    else:
        out.append(f"R4b load {load.upper()} ratio adaptive / fixed-hi-probe over_deadline_frac: {ad} / {pr} "
                   f"= {ad / pr:.6g} over {len(kept)} kept round(s)")
    return out


def cross(texts):
    import re
    got = {}
    for load in LOADS:
        t = texts.get(load) or ""
        p6 = re.search(r"^verdicts .*P6=(\w+)", t, re.M)
        rt = re.search(r"^R4b load %s ratio .*= ([0-9.eE+-]+) over" % load.upper(), t, re.M)
        got[load] = (p6.group(1) if p6 else None, float(rt.group(1)) if rt else None)
    if any(v[0] is None or v[1] is None for v in got.values()):
        missing = [l.upper() for l, v in got.items() if v[0] is None or v[1] is None]
        return [f"cross-load: no P6/ratio, load {' and '.join(missing)}",
                "cross-load verdict: NOT APPLICABLE"]
    hit = all(p6 == "HIT" and r <= r4_select.RATIO_MAX for p6, r in got.values())
    detail = "; ".join(f"load {l.upper()} P6={v[0]}, ratio {v[1]:.6g}" for l, v in got.items())
    return [f"cross-load: P6 HIT, ratio <= {r4_select.RATIO_MAX}? {detail}",
            f"cross-load verdict: {'HIT' if hit else 'MISS'}"]


def main(argv):
    import json
    if argv == ["--grid"]:
        for d in GRID:
            print(dtxt(d), pilot_arm(d))
        return 0
    if len(argv) >= 2 and argv[0] == "--select":
        rest, opts, fb = argv[2:], {"--record": None, "--prefix": ""}, False
        while rest:
            x = rest.pop(0)
            if x == "--one-round-fallback":
                fb = True
            elif x in opts and rest:
                opts[x] = rest.pop(0)
            else:
                print(USAGE, file=sys.stderr)
                return 2
        try:
            d = json.loads(Path(argv[1]).read_text())
        except (OSError, ValueError) as e:
            print(f"r4b_select: {argv[1]}: {e}", file=sys.stderr)
            return 1
        text, _, _ = selection_text(d, opts["--prefix"], fb)
        print(text, end="")
        if opts["--record"]:
            return record(opts["--record"], text)
        return 0
    if len(argv) in (4, 6) and argv[0] == "--split" and argv[2] in LOADS:
        prefix = ""
        if len(argv) == 6:
            if argv[4] != "--prefix":
                print(USAGE, file=sys.stderr)
                return 2
            prefix = argv[5]
        try:
            d = json.loads(Path(argv[1]).read_text())
        except (OSError, ValueError) as e:
            print(f"r4b_select: {argv[1]}: {e}", file=sys.stderr)
            return 1
        lines, kept, void = split(d, argv[2], prefix)
        print("\n".join(lines))
        Path(argv[3]).write_text(json.dumps({"metric": d.get("metric", "over_deadline_frac"),
                                             "topology": d.get("topology"), "rounds": kept}, indent=1))
        return 4 if void else 0
    if len(argv) == 3 and argv[0] == "--ratio" and argv[1] in LOADS:
        try:
            d = json.loads(Path(argv[2]).read_text())
        except (OSError, ValueError):
            d = {"rounds": []}
        print("\n".join(ratio_lines(argv[1], d.get("rounds", []))))
        return 0
    if len(argv) == 3 and argv[0] == "--cross":
        texts = {}
        for load, f in zip(LOADS, argv[1:]):
            try:
                texts[load] = Path(f).read_text()
            except OSError:
                texts[load] = None
        print("\n".join(cross(texts)))
        return 0
    print(USAGE, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
