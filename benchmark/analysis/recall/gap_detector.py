#!/usr/bin/env python3
import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from benchmark.run.paired import median, sign_test, wilcoxon   # noqa: E402
from benchmark.analysis.exits.exits import parse, per_vcpu_outside_ns    # noqa: E402

EXP = ROOT / "results" / "experiments"
GAP = re.compile(r"(?:GAP_DETECTOR|GAPDET)\s+(.*)$")
KV = re.compile(r"(\w+)=(\S+)")


def gap_detector_of(outdir):
    con = Path(outdir) / "l2" / "console.log"
    if not con.exists():
        return {}
    d = {}
    for line in con.read_text(errors="replace").splitlines():
        m = GAP.search(line)
        if not m:
            continue
        for k, v in KV.findall(m.group(1)):
            d[k] = int(v) if v.isdigit() else v
    return d


BUCKET_NS = 100_000_000


def detector_buckets(ex, gapcpu):
    hlt, seen = {}, set()
    for (b, v, r), n in ex["exits"].items():
        if v != gapcpu:
            continue
        seen.add(b)
        if r == 12:
            hlt[b] = hlt.get(b, 0) + n
    if not seen:
        return None, None
    best = cur = None
    best_lo = best_hi = cur_lo = None
    for b in sorted(seen):
        if hlt.get(b, 0) == 0:
            if cur_lo is None:
                cur_lo = b
            cur = b
        else:
            if cur_lo is not None and (best is None or cur - cur_lo > best_hi - best_lo):
                best_lo, best_hi, best = cur_lo, cur, cur
            cur_lo = None
    if cur_lo is not None and (best is None or cur - cur_lo > best_hi - best_lo):
        best_lo, best_hi = cur_lo, cur
    if best_lo is None:
        return None, None
    if best_hi - best_lo < 10:
        return None, None
    return best_lo, best_hi


def inject_meta(outdir):
    d = {}
    f = Path(outdir) / "inject.meta"
    if not f.exists():
        return d
    for line in f.read_text(errors="replace").splitlines():
        for tok in line.replace("INJECT ", "").split():
            k, _, v = tok.partition("=")
            if v.isdigit():
                d[k] = int(v)
            elif v:
                d[k] = v
    return d


def one(outdir, gapcpu):
    g, m = gap_detector_of(outdir), inject_meta(outdir)
    if not g or not m or "gap_sum_ns" not in g:
        return None
    wall = m.get("watched_wall_ns", 0)
    rt = m.get(f"watched_vcpu{gapcpu}_runtime_window_ns", 0)
    rd = m.get(f"watched_vcpu{gapcpu}_rundelay_window_ns", 0)
    gw = g.get("wall_ns", 0)
    if not wall or not rt or not gw:
        return None

    outside, window_ns = 0, 0
    ex = parse(Path(outdir) / "exits.txt")
    if ex.get("exit_ns"):
        lo, hi = detector_buckets(ex, gapcpu)
        if lo is not None:
            window_ns = (hi - lo + 1) * BUCKET_NS
            for (b, v, r), ns in ex["exit_ns"].items():
                if v == gapcpu and lo <= b <= hi:
                    outside += ns
        else:
            t0, t1 = m.get("watched_window_start_ns", 0), m.get("watched_window_end_ns", 0)
            outside = per_vcpu_outside_ns(ex, t0, t1).get(gapcpu, 0)
            window_ns = wall

    return {
        "offcore_frac": max(0.0, (wall - rt) / wall),
        "outside_frac": (outside / window_ns) if (outside and window_ns) else 0.0,
        "outside_window_ns": window_ns,
        "detector_frac": g["gap_sum_ns"] / gw,
        "steal_frac": rd / wall,
        "gap_count": g.get("gap_count", 0),
        "gap_max_ns": g.get("gap_max_ns", 0),
        "ns_steal_ns": g.get("ns_steal_window_ns", 0),
        "detector_wall_ns": gw,
        "window_ns": wall,
    }


def gather(paired_path, gapcpu):
    rounds = json.loads((ROOT / paired_path).read_text())["rounds"]
    labels = sorted({k for r in rounds for k in r})
    out = {}
    for label in labels:
        rows = []
        for i in range(len(rounds)):
            r = one(EXP / f"{label}-r{i}", gapcpu)
            if r:
                r["round"] = i
                rows.append(r)
        if rows:
            out[label] = rows
    return out


def recalls(rows, denom="outside_frac"):
    det = [r["detector_frac"] / r[denom] for r in rows if r.get(denom, 0) > 0]
    ste = [r["steal_frac"] / r[denom] for r in rows if r.get(denom, 0) > 0]
    return det, ste


def paired_recalls(rows, ctl, denom="outside_frac"):
    det, ste = [], []
    by_round = {r["round"]: r for r in ctl}
    for r in rows:
        c = by_round.get(r["round"])
        if not c:
            continue
        d_true = r.get(denom, 0) - c.get(denom, 0)
        if d_true <= 0:
            continue
        det.append((r["detector_frac"] - c["detector_frac"]) / d_true)
        ste.append((r["steal_frac"] - c["steal_frac"]) / d_true)
    return det, ste


def report(data):
    hdr = (f"{'class':9} {'n':>3} {'outside %':>10} {'offcore %':>10} {'detector %':>11} "
           f"{'steal %':>8} {'detector recall':>18} {'steal recall':>18}")
    print(hdr)
    print("-" * len(hdr))
    for label, rows in data.items():
        det, ste = recalls(rows)
        fmt = lambda xs: (f"{median(xs):.2f} [{min(xs):.2f}-{max(xs):.2f}]" if xs else "-")
        print(f"{label:9} {len(rows):>3} "
              f"{100*median([r['outside_frac'] for r in rows]):>10.1f} "
              f"{100*median([r['offcore_frac'] for r in rows]):>10.1f} "
              f"{100*median([r['detector_frac'] for r in rows]):>11.1f} "
              f"{100*median([r['steal_frac'] for r in rows]):>8.1f} "
              f"{fmt(det):>18} {fmt(ste):>18}")

    ctl = data.get("control", [])
    inj = {k: v for k, v in data.items() if k != "control"}
    if ctl:
        cd = median([r["detector_frac"] for r in ctl])
        print(f"\nfloor: detector {100*cd:.1f}% "
              f"hypervisor {100*median([r['outside_frac'] for r in ctl]):.1f}%")

    print(f"\n{'class':9} {'n':>3} {'detector recall':>20} {'steal recall':>20}   "
          f"-control")
    print("-" * 76)
    alld, alls, pairs = [], [], []
    for label, rows in inj.items():
        d, s = paired_recalls(rows, ctl)
        if not d:
            continue
        alld += d
        alls += s
        pairs += [a - b for a, b in zip(d, s)]
        fmt = lambda xs: f"{median(xs):.2f} [{min(xs):.2f}-{max(xs):.2f}]"
        print(f"{label:9} {len(d):>3} {fmt(d):>20} {fmt(s):>20}")

    if alld and alls:
        print(f"\nall: detector {median(alld):.2f} steal {median(alls):.2f}")
        p, pos, neg = sign_test(pairs)
        w, _ = wilcoxon(pairs)
        print(f"detector-steal: median {median(pairs):+.2f} up={pos} down={neg} "
              f"sign p={p:.4f} wilcoxon p={w:.4f}")
    return {"detector": median(alld) if alld else None,
            "steal": median(alls) if alls else None}


def freeze(data, out_path):
    from benchmark import lib
    lib.refuse_unpublishable_experiments()
    p = ROOT / out_path
    p.write_text(json.dumps({"classes": data}, indent=1, sort_keys=True) + "\n")
    print(f"froze {sum(len(v) for v in data.values())} -> {out_path}")


def thawed(frozen):
    return json.loads((ROOT / frozen).read_text())["classes"]


def verdict(frozen="results/earlier_phase/frozen/gapdet-frozen.json"):
    data = thawed(frozen)
    ctl = data.get("control", [])
    inj = {k: v for k, v in data.items() if k != "control"}
    alld, alls = [], []
    for rows in inj.values():
        d, s = paired_recalls(rows, ctl)
        alld += d
        alls += s
    return {"detector": median(alld) if alld else None,
            "steal": median(alls) if alls else None,
            "floor": median([r["detector_frac"] for r in ctl]) if ctl else None}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--paired", default="results/earlier_phase/paired/paired-gapdet.json")
    ap.add_argument("--frozen", default="results/earlier_phase/frozen/gapdet-frozen.json")
    ap.add_argument("--gapcpu", type=int, default=4)
    ap.add_argument("--live", action="store_true")
    ap.add_argument("--freeze")
    a = ap.parse_args()
    if a.live or a.freeze or not (ROOT / a.frozen).exists():
        from benchmark import lib
        lib.need_input(a.paired, "--paired", "gap_detector")
    if a.freeze:
        freeze(gather(a.paired, a.gapcpu), a.freeze)
        return 0
    data = (thawed(a.frozen) if (not a.live and (ROOT / a.frozen).exists())
            else gather(a.paired, a.gapcpu))
    if not data:
        print("no detector reports", file=sys.stderr)
        return 1
    report(data)
    return 0


if __name__ == "__main__":
    sys.exit(main())
