import json, sys
from math import comb, erf, sqrt
from statistics import median

USAGE = """r1_r3.py r1 PC_KERN16_JSON
r1_r3.py r3 PC_R3_JSON PCN_R3_JSON"""

def sign_p(diffs):
    n = sum(1 for d in diffs if d != 0)
    if n == 0:
        return 1.0
    k = min(sum(d > 0 for d in diffs), sum(d < 0 for d in diffs))
    return min(1.0, 2 * sum(comb(n, i) for i in range(k + 1)) / 2 ** n)

def mann_whitney_p(a, b):
    allv = sorted((v, i) for i, v in enumerate(a + b))
    ranks = [0.0] * len(allv); i = 0
    while i < len(allv):
        j = i
        while j + 1 < len(allv) and allv[j + 1][0] == allv[i][0]:
            j += 1
        for k in range(i, j + 1):
            ranks[allv[k][1]] = (i + j) / 2 + 1
        i = j + 1
    n1, n2 = len(a), len(b)
    n = n1 + n2
    u = sum(ranks[:n1]) - n1 * (n1 + 1) / 2
    ties = sum(t ** 3 - t for t in _run_lengths([v for v, _ in allv]))
    var = n1 * n2 / 12 * ((n + 1) - ties / (n * (n - 1))) if n > 1 else 0.0
    if var <= 0:
        return 1.0
    z = abs(u - n1 * n2 / 2) / sqrt(var)
    return 2 * (1 - 0.5 * (1 + erf(z / sqrt(2))))

def _run_lengths(sorted_vals):
    runs, i = [], 0
    while i < len(sorted_vals):
        j = i
        while j + 1 < len(sorted_vals) and sorted_vals[j + 1] == sorted_vals[i]:
            j += 1
        runs.append(j - i + 1)
        i = j + 1
    return runs

def _num(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool)

def _complete(r, arms, keys):
    return isinstance(r, dict) and all(
        isinstance(r.get(a), dict) and all(_num(r[a].get(k)) for k in keys) for a in arms)

def _confirmed(rounds, arm):
    k = sum(1 for r in rounds if isinstance(r, dict) and isinstance(r.get(arm), dict)
            and _num(r[arm].get("hit")) and r[arm]["hit"] > 0)
    return f"{k}/{len(rounds)}"

MIN_ROUNDS = 12
SINGLE, NESTED = "single-level", "nested"

def score_r1(d):
    if d.get("topology") != SINGLE:
        return {"R1a": "VOID", "R1b": "VOID", "topology": d.get("topology", "-")}
    rounds = d.get("rounds")
    if not isinstance(rounds, list):
        return {"R1a": "VOID", "R1b": "VOID", "why": "no rounds"}
    arms = ("pc-kern16-nonrt", "pc-kern16-rt")
    rs = [r for r in rounds if _complete(r, arms, ("max_ns", "p999_ns"))]
    seen = {"complete": f"{len(rs)}/{len(rounds)}",
            "injection_confirmed": ", ".join(f"{a.rsplit('-', 1)[1]} {_confirmed(rounds, a)}"
                                             for a in arms)}
    if len(rs) < MIN_ROUNDS:
        return {"R1a": "VOID", "R1b": "VOID", **seen}
    dmax = [r["pc-kern16-rt"]["max_ns"] - r["pc-kern16-nonrt"]["max_ns"] for r in rs]
    dp = [r["pc-kern16-rt"]["p999_ns"] - r["pc-kern16-nonrt"]["p999_ns"] for r in rs]
    up = sum(x > 0 for x in dmax)
    r1a = "HIT" if up >= 12 and sign_p(dmax) < 0.05 else "MISS"
    r1b = "HIT" if sign_p(dp) >= 0.05 else "MISS"
    return {"R1a": r1a, "R1b": r1b, "rt_max_higher": f"{up}/{len(rs)}",
            "p_max": round(sign_p(dmax), 4), "p_p999": round(sign_p(dp), 4), **seen}

def score_r3(single, nested):
    if single.get("topology") != SINGLE or nested.get("topology") != NESTED:
        return {"R3a": "VOID", "topology": f"{single.get('topology', '-')}/{nested.get('topology', '-')}"}
    sr, nr = single.get("rounds"), nested.get("rounds")
    if not isinstance(sr, list) or not isinstance(nr, list):
        return {"R3a": "VOID", "why": "no rounds"}
    s = [r["pc-r3-hog"]["max_ns"] for r in sr
         if _complete(r, ("pc-r3-control", "pc-r3-hog"), ("max_ns",))]
    n = [r["pcn-r3-hog"]["max_ns"] for r in nr
         if _complete(r, ("pcn-r3-control", "pcn-r3-hog"), ("max_ns",))]
    seen = {"complete": f"single {len(s)}/{len(sr)}, nested {len(n)}/{len(nr)}",
            "injection_confirmed": f"single {_confirmed(sr, 'pc-r3-hog')}, "
                                   f"nested {_confirmed(nr, 'pcn-r3-hog')}"}
    if len(s) < MIN_ROUNDS or len(n) < MIN_ROUNDS:
        return {"R3a": "VOID", **seen}
    s_med, n_med = median(s), median(n)
    if s_med == 0:
        return {"R3a": "VOID", "why": "single median 0", **seen}
    p = mann_whitney_p(s, n)
    r3a = "HIT" if n_med >= 3 * s_med and p < 0.05 else "MISS"
    return {"R3a": r3a, "nested_over_single_max": round(n_med / s_med, 2), "p": round(p, 4), **seen}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    want = {"r1": 1, "r3": 2}
    if not argv or argv[0] not in want or len(argv) - 1 != want[argv[0]]:
        print("usage:\n" + USAGE, file=sys.stderr)
        return 2
    which, paths = argv[0], argv[1:]
    try:
        data = [json.load(open(p)) for p in paths]
    except (OSError, ValueError) as e:
        print(f"{which.upper()}: VOID -- {e}")
        return 1
    if not all(isinstance(x, dict) for x in data):
        print(f"{which.upper()}: VOID -- not a batch")
        return 1
    res = score_r1(*data) if which == "r1" else score_r3(*data)
    for k, v in res.items():
        print(f"{k}: {v}")
    return 0

if __name__ == "__main__":
    sys.exit(main())
