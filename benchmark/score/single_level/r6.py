#!/usr/bin/env python3
import json
import re
import sys
from pathlib import Path
from statistics import median

USAGE = """Usage: benchmark/score/single_level/r6.py --duty nested|single
       benchmark/score/single_level/r6.py --split BATCH nested|single adaptive-rs|adaptive OUT [--prefix P]
       benchmark/score/single_level/r6.py --ratio nested|single adaptive-rs|adaptive ARRIVED
       benchmark/score/single_level/r6.py --vs-fixed-hi nested|single adaptive-rs|adaptive ARRIVED
       benchmark/score/single_level/r6.py --verdict nested|single SCORE"""

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from benchmark.score.single_level import r4 as r4_select   # noqa: E402
from benchmark import lib         # noqa: E402
FORCED_RE = re.compile(r"^(" + "|".join(re.escape(m) for m in ["one_round_forced"] + lib.old_names("one_round_forced"))
                       + r")=1$", re.M)

LEVELS = {
    "nested": {"prefix": "pcn-r6-", "control": "pcn-r6-control", "source": "pcn-r5-pilot.json",
               "key": "selected_duty", "name": "R6 nested"},
    "single": {"prefix": "pc-r6-", "control": "pc-r6-control", "source": "pc-r4b-pilot.json",
               "key": "selected_duty_a", "name": "R6 single-level"},
}
ARMS = ("adaptive-rs", "adaptive")


def duty(level, frozen=None):
    L = LEVELS[level]
    try:
        t = json.loads((Path(frozen) / L["source"] if frozen else lib.single_level_file(L["source"])).read_text())["selection_text"]
    except (OSError, ValueError, KeyError):
        return None
    m = re.findall(rf"^{L['key']}=([0-9.]+)$", t, re.M)
    if len(m) != 1 or FORCED_RE.search(t):
        return None
    return m[0]


def split(d, level, arm, prefix=""):
    L = LEVELS[level]
    rounds = []
    for r in d.get("rounds", []):
        r = r if isinstance(r, dict) else {}
        x = {}
        for a in r4_select.ARMS:
            src = arm if a == "adaptive" else a
            v = r.get(f"{prefix}{L['prefix']}{src}")
            if isinstance(v, dict):
                x[a] = v
        if isinstance(r.get(prefix + L["control"]), dict):
            x[r4_select.R4_CONTROL] = r[prefix + L["control"]]
        rounds.append(x)
    lines, kept, void = r4_select.arrival({"rounds": rounds})
    tag = f"{L['name']} {arm}"
    lines = [f"{tag}: " + ln.replace("R4: VOID", f"{tag}: VOID") for ln in lines]
    return lines, kept, void


def ratio_lines(level, arm, rounds):
    from benchmark.score.nested.quality_shedding import arm_median
    tag = f"{LEVELS[level]['name']} {arm}"
    kept = [r for r in rounds if isinstance(r, dict) and r4_select.hit_ok(r)]
    out = [g.replace("guard ", f"{tag} guard ", 1) for g in r4_select.guards(kept)]
    ad = arm_median(kept, "adaptive", "over_deadline_frac") if kept else None
    pr = arm_median(kept, "fixed-hi-probe", "over_deadline_frac") if kept else None
    what = "pre-registered <= %s" % r4_select.RATIO_MAX if arm == "adaptive-rs" else "not a prediction"
    if ad is None or pr is None or not pr:
        out.append(f"{tag} ratio / fixed-hi-probe over_deadline_frac: - ({len(kept)} kept round(s); "
                   f"medians {ad} / {pr})")
    else:
        out.append(f"{tag} ratio / fixed-hi-probe over_deadline_frac: {ad} / {pr} = {ad / pr:.6g} over "
                   f"{len(kept)} kept round(s) ({what})")
    return out


def vs_fixed_hi(level, arm, rounds):
    from benchmark.run.paired import sign_test
    tag = f"{LEVELS[level]['name']} {arm}"
    pairs = [(r["adaptive"]["over_deadline_frac"], r["fixed-hi"]["over_deadline_frac"]) for r in rounds
             if isinstance(r, dict) and r4_select.num((r.get("adaptive") or {}).get("over_deadline_frac"))
             and r4_select.num((r.get("fixed-hi") or {}).get("over_deadline_frac"))]
    if not pairs:
        return [f"reported, not scored: {tag} vs fixed-hi: no pairs"]
    diffs = [a - b for a, b in pairs]
    p, _, _ = sign_test(diffs)
    rat = [a / b for a, b in pairs if b]
    return [f"reported, not scored: {tag} vs fixed-hi: ratio "
            f"{median(rat):.4g} n={len(rat)}, {sum(x > 0 for x in diffs)} up / "
            f"{sum(x < 0 for x in diffs)} down, sign p={p:.4g}" if rat else
            f"reported, not scored: {tag} vs fixed-hi: fixed-hi 0"]


def verdict(level, text):
    tag = LEVELS[level]["name"]
    p6 = re.search(r"^verdicts .*P6=(\w+)", text or "", re.M)
    rt = re.search(rf"^{tag} adaptive-rs ratio .*= ([0-9.eE+-]+) over", text or "", re.M)
    want = "adaptive-rs P6 HIT, ratio <= %s" % r4_select.RATIO_MAX
    if not p6 or not rt:
        return [f"{tag}: no P6/ratio", f"{tag} verdict: NOT APPLICABLE"]
    r = float(rt.group(1))
    hit = p6.group(1) == "HIT" and r <= r4_select.RATIO_MAX
    return [f"{tag}: {want}? P6={p6.group(1)}, ratio {r:.6g}", f"{tag} verdict: {'HIT' if hit else 'MISS'}"]


def main(argv):
    prefix = ""
    if "--prefix" in argv:
        i = argv.index("--prefix")
        prefix = argv[i + 1]
        argv = argv[:i] + argv[i + 2:]
    if len(argv) == 2 and argv[0] == "--duty" and argv[1] in LEVELS:
        d = duty(argv[1])
        if d is None:
            print(f"r6_select: no {argv[1]} duty", file=sys.stderr)
            return 1
        print(d)
        return 0
    if len(argv) == 5 and argv[0] == "--split" and argv[2] in LEVELS and argv[3] in ARMS:
        try:
            d = json.loads(Path(argv[1]).read_text())
        except (OSError, ValueError) as e:
            print(f"r6_select: {argv[1]}: {e}", file=sys.stderr)
            return 1
        lines, kept, void = split(d, argv[2], argv[3], prefix)
        print("\n".join(lines))
        Path(argv[4]).write_text(json.dumps({"metric": d.get("metric", "over_deadline_frac"),
                                             "topology": d.get("topology"), "rounds": kept}, indent=1))
        return 4 if void else 0
    if len(argv) == 4 and argv[0] in ("--ratio", "--vs-fixed-hi") and argv[1] in LEVELS and argv[2] in ARMS:
        try:
            d = json.loads(Path(argv[3]).read_text())
        except (OSError, ValueError):
            d = {"rounds": []}
        f = ratio_lines if argv[0] == "--ratio" else vs_fixed_hi
        print("\n".join(f(argv[1], argv[2], d.get("rounds", []))))
        return 0
    if len(argv) == 3 and argv[0] == "--verdict" and argv[1] in LEVELS:
        try:
            t = Path(argv[2]).read_text()
        except OSError:
            t = ""
        print("\n".join(verdict(argv[1], t)))
        return 0
    print(USAGE, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
