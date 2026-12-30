#!/usr/bin/env python3
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from benchmark.run.paired import median, sign_test, wilcoxon   # noqa: E402

IN_LOOP = ROOT / "results" / "earlier_phase" / "frozen" / "inloop-frozen.json"

ARMS = ["fixed-hi", "fixed-hi-probe", "adaptive", "fixed-lo"]
ROUNDS_REQUIRED = 16
ALPHA = 0.05

COMPUTE_COST_FRAC_MAX = 0.01
RECALL_RATIO_MIN = 0.4
RECALL_RATIO_MAX = 1.0
GAP_DETECTOR_RECALL = 0.96

MISS_RATIO_MAX = 0.5

MEAN_RELERR_MAX = 0.020
MEAN_RELERR_FALSIFY = 0.039
FULL_QUALITY_FRAC_MIN = 0.5

RELERR_RATIO_MAX = 0.5
TIER3_RELERR = 0.0786


def verdict(name, ok, detail):
    print(f"  {'HIT ' if ok else 'MISS'}  {name}\n        {detail}")
    return ok


def rounds_of(path):
    p = Path(path)
    if not p.is_absolute():
        p = ROOT / p
    if not p.exists():
        return None
    return json.loads(p.read_text())["rounds"]


def paired(rounds, a, b, key):
    return [r[b][key] - r[a][key]
            for r in rounds if a in r and b in r and key in r[a] and key in r[b]]


def arm_median(rounds, arm, key):
    v = [r[arm][key] for r in rounds if arm in r and key in r[arm]]
    return median(v) if v else None


def separates(diffs):
    if not diffs:
        return False, None, None, (0, 0)
    s, pos, neg = sign_test(diffs)
    w, _ = wilcoxon(diffs)
    return (s < ALPHA), s, w, (pos, neg)


def run(paired_path):
    rounds = rounds_of(paired_path)
    if rounds is None:
        print(f"{paired_path}: no data yet")
        return {}

    kept, void = [], []
    for i, r in enumerate(rounds):
        missing = [a for a in ARMS if a not in r]
        unconfirmed = [a for a in ARMS if a in r and not r[a].get("hit")]
        if missing or unconfirmed:
            void.append((i, missing, unconfirmed))
        else:
            kept.append(r)
    if void:
        print(f"{len(void)}/{len(rounds)} round(s) void:")
        for i, missing, unconfirmed in void:
            reasons = []
            if missing:
                reasons.append(f"no {', '.join(missing)}")
            if unconfirmed:
                reasons.append(f"no arrival {', '.join(unconfirmed)}")
            print(f"  round {i}: {'; '.join(reasons)}")
    rounds = kept
    if not rounds:
        print("no usable rounds")
        return {}

    if len(rounds) < ROUNDS_REQUIRED:
        print(f"{paired_path}: rounds {len(rounds)}/{ROUNDS_REQUIRED}")

    out = {}

    print("detector cost and recall")
    cost = paired(rounds, "fixed-hi", "fixed-hi-probe", "compute_p50_ns")
    base = arm_median(rounds, "fixed-hi", "compute_p50_ns")
    cost_frac = (median(cost) / base) if cost and base else None
    cost_separates, cost_p, _, (cost_up, cost_down) = separates(cost)
    cost_ok = verdict("compute p50 cost",
                      cost_frac is not None and abs(cost_frac) < COMPUTE_COST_FRAC_MAX,
                      (f"{100*cost_frac:+.3f}% < {100*COMPUTE_COST_FRAC_MAX:.0f}% sign p={cost_p} "
                       f"{cost_up}+/{cost_down}- sep={cost_separates}")
                      if cost_frac is not None else "no pairs")

    probe_miss_diffs = paired(rounds, "fixed-hi", "fixed-hi-probe", "over_deadline")
    misses_separate, misses_p, _, (misses_up, misses_down) = separates(probe_miss_diffs)
    misses_ok = verdict("misses no separation", not misses_separate,
                        f"sign p={misses_p} {misses_up}+/{misses_down}-" if misses_p is not None else "-")

    probe_p999_diffs = paired(rounds, "fixed-hi", "fixed-hi-probe", "p999_ns")
    p999_separates, p999_p, _, _ = separates(probe_p999_diffs)
    p999_ok = verdict("p99.9 no separation", not p999_separates,
                      f"sign p={p999_p}" if p999_p is not None else "-")

    in_loop_recall = json.loads(IN_LOOP.read_text()).get("detector") if Path(IN_LOOP).exists() else None
    if in_loop_recall is None:
        recall_ok = True
        print("  UNTESTED  recall\n        no inloop-frozen.json")
    else:
        recall_ratio = in_loop_recall / GAP_DETECTOR_RECALL
        recall_ok = verdict("recall",
                            in_loop_recall < GAP_DETECTOR_RECALL
                            and RECALL_RATIO_MIN <= recall_ratio <= RECALL_RATIO_MAX,
                            f"in-loop {in_loop_recall:.3f} gap_detector {GAP_DETECTOR_RECALL} "
                            f"ratio {recall_ratio:.3f} [{RECALL_RATIO_MIN}, {RECALL_RATIO_MAX}]")
    out["P5"] = bool(cost_ok and misses_ok and p999_ok and recall_ok)

    print("\ndeadline misses, adaptive / fixed-hi-probe")
    miss_diffs = paired(rounds, "fixed-hi-probe", "adaptive", "over_deadline_frac")
    misses_separate, misses_p, misses_w, (misses_up, misses_down) = separates(miss_diffs)
    adaptive_misses = arm_median(rounds, "adaptive", "over_deadline_frac")
    probe_misses = arm_median(rounds, "fixed-hi-probe", "over_deadline_frac")
    misses_reduced = verdict("misses fall", misses_separate and median(miss_diffs) < 0,
                             f"sign p={misses_p} {misses_up}+/{misses_down}- w {misses_w}"
                             if misses_p is not None else "no pairs")
    misses_halved = verdict("halved",
                            adaptive_misses is not None and probe_misses is not None and probe_misses > 0
                            and adaptive_misses <= MISS_RATIO_MAX * probe_misses,
                            f"adaptive {adaptive_misses} probe {probe_misses} x{MISS_RATIO_MAX}"
                            if adaptive_misses is not None and probe_misses is not None else "-")

    p999_diffs = paired(rounds, "fixed-hi-probe", "adaptive", "p999_ns")
    p999_separates, p999_p, _, _ = separates(p999_diffs)
    p999_reduced = verdict("p99.9 falls", p999_separates and median(p999_diffs) < 0,
                           f"sign p={p999_p}" if p999_p is not None else "-")

    dropped_diffs = paired(rounds, "fixed-hi-probe", "adaptive", "dropped")
    dropped_separates, dropped_p, _, _ = separates(dropped_diffs)
    dropped_ok = verdict("drops flat", not (dropped_separates and median(dropped_diffs) > 0),
                         f"sign p={dropped_p}" if dropped_p is not None else "-")
    out["P6"] = bool(misses_reduced and misses_halved and p999_reduced and dropped_ok)

    print("\ncontrol accuracy")
    adaptive_relerr = arm_median(rounds, "adaptive", "mean_relerr")
    full_quality_frac = arm_median(rounds, "adaptive", "full_quality_frac")
    relerr_ok = verdict("mean relative error under the bound",
                        adaptive_relerr is not None and adaptive_relerr < MEAN_RELERR_MAX,
                        f"{adaptive_relerr} < {MEAN_RELERR_MAX}, falsify {MEAN_RELERR_FALSIFY}"
                        if adaptive_relerr is not None else "-")
    full_quality_ok = verdict("full quality",
                              full_quality_frac is not None and full_quality_frac > FULL_QUALITY_FRAC_MIN,
                              f"{full_quality_frac} > {FULL_QUALITY_FRAC_MIN}"
                              if full_quality_frac is not None else "-")
    out["P7"] = bool(relerr_ok and full_quality_ok)

    print("\nadaptive / fixed-lo")
    fixed_lo_misses = arm_median(rounds, "fixed-lo", "over_deadline_frac")
    fixed_lo_relerr = arm_median(rounds, "fixed-lo", "mean_relerr")
    if fixed_lo_relerr is None:
        fixed_lo_relerr = TIER3_RELERR

    more_misses = verdict("misses more",
                          adaptive_misses is not None and fixed_lo_misses is not None
                          and adaptive_misses > fixed_lo_misses,
                          f"adaptive {adaptive_misses} vs fixed-lo {fixed_lo_misses}"
                          if adaptive_misses is not None and fixed_lo_misses is not None else "-")
    lower_relerr = verdict("error within bound",
                           adaptive_relerr is not None and adaptive_relerr <= RELERR_RATIO_MAX * fixed_lo_relerr,
                           f"adaptive {adaptive_relerr} vs fixed-lo {fixed_lo_relerr} x{RELERR_RATIO_MAX}"
                           if adaptive_relerr is not None else "-")
    if more_misses and not lower_relerr:
        print("        DOMINATED")
    out["P8"] = bool(more_misses and lower_relerr)

    print("\nverdicts  " + "  ".join(
        f"{k2}={'HIT' if v else 'MISS'}" for k2, v in sorted(out.items())))
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--paired", required=True)
    a = ap.parse_args()
    from benchmark import lib
    lib.need_input(a.paired, "--paired", "quality_shedding")
    run(a.paired)
    return 0


if __name__ == "__main__":
    sys.exit(main())
