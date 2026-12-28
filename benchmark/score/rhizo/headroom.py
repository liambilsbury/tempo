#!/usr/bin/env python3
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from benchmark.run.paired import median, sign_test  # noqa: E402
from benchmark.score.rhizo import score as rhizo_score  # noqa: E402

ARMS = ("noload", "vmload", "pcload")
KEEP_FLOOR = rhizo_score.KEEP_FLOOR
LOAD_POINTS = 30
MIN_ANSWERS = 10
VM_LOW, VM_HIGH, PC_BAR = 0.8, 1.2, 0.75
USAGE = """usage: headroom.py <paired.json>"""


def arm_of(label):
    return next((a for a in ARMS if label == f"headroom-rhizo-{a}" or label.endswith(f"-headroom-rhizo-{a}")), None)


def not_kept(f):
    if not isinstance(f, dict):
        return ["no run"]
    reason = rhizo_score.not_kept(f)
    if f.get("headroom_done") != 1:
        reason.append("sampler unfinished")
    if f.get("headroom_answers", 0) < MIN_ANSWERS:
        reason.append(f"answers < {MIN_ANSWERS}")
    return reason


def rounds_kept(d):
    keep, notes = [], []
    for i, r in enumerate(d["rounds"]):
        arms = {arm_of(l): f for l, f in r.items() if arm_of(l)}
        bad = {a: w for a in ARMS for w in [not_kept(arms.get(a))] if w}
        if bad:
            notes += [f"round {i + 1} {a}: {', '.join(w)}" for a, w in bad.items()]
        else:
            keep.append(arms)
    return keep, notes


def headroom_disagreements(d):
    return [f"run {label} round {i + 1} has headroom={f.get('headroom', 'off') if isinstance(f, dict) else 'none'}, not on"
            for i, r in enumerate(d["rounds"]) for label, f in r.items()
            if not isinstance(f, dict) or f.get("headroom") != "on"]


def drop_ratio(keep, arm):
    drops = [r["noload"]["headroom_median"] - r[arm]["headroom_median"] for r in keep]
    p, up, down = sign_test(drops)
    return median(drops) / LOAD_POINTS, p, up, down


def _r(x):
    return "undefined" if x is None else f"{x:.4f}"


def score(d):
    for off in (rhizo_score.gpu_disagreements(d, "on"), rhizo_score.slot_disagreements(d, rhizo_score.DRIFT_SLOT_US),
                rhizo_score.kernel_disagreements(d, rhizo_score.DRIFT_GUEST_KERNEL), headroom_disagreements(d)):
        if off:
            return [f"VOID: {l}" for l in off], 4
    keep, notes = rounds_kept(d)
    lines = [f"rounds kept {len(keep)} of {len(d['rounds'])} (floor {KEEP_FLOOR})"] + [f"not kept: {n}" for n in notes]
    if len(keep) < KEEP_FLOOR:
        return lines + [f"VOID: kept < {KEEP_FLOOR}"], 4
    vm, pvm, upvm, dnvm = drop_ratio(keep, "vmload")
    ok1 = VM_LOW <= vm <= VM_HIGH
    lines.append(f"H1 {'HIT' if ok1 else 'MISS'}: VM drop/{LOAD_POINTS} {_r(vm)} "
                 f"[{VM_LOW}, {VM_HIGH}] sign p={pvm:.4f} {upvm} down / {dnvm} up")
    pc, ppc, uppc, dnpc = drop_ratio(keep, "pcload")
    ok2 = pc <= PC_BAR
    lines.append(f"H2 {'HIT' if ok2 else 'MISS'}: PC drop/{LOAD_POINTS} {_r(pc)} "
                 f"<= {PC_BAR} sign p={ppc:.4f} {uppc} down / {dnpc} up")
    base = median([r["noload"]["headroom_median"] for r in keep])
    lines.append(f"reported: noload headroom/100 {_r(base / 100)}")
    runs = [r["pcload"] for r in keep if r["pcload"].get("loop_steal_ns", -1) >= 0 and r["pcload"].get("loop_span_ns", 0) > 0]
    span = sum(4 * f["loop_span_ns"] for f in runs)
    steal = sum(f["loop_steal_ns"] for f in runs) / span if span else None
    lines.append(f"reported: PC steal {_r(steal)}, "
                 f"share {_r(steal * 100 / LOAD_POINTS if steal is not None else None)}")
    for a in ARMS:
        answers = sum(r[a]["headroom_answers"] for r in keep)
        asked = answers + sum(r[a]["headroom_nan"] for r in keep)
        lines.append(f"reported: {a}, answers {answers}/{asked}")
    return lines, 0


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print(USAGE, file=sys.stderr)
        return 2
    try:
        d = json.loads(Path(argv[0]).read_text())
        lines, rc = score(d)
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f"{argv[0]}: {e}", file=sys.stderr)
        return 2
    print("\n".join(lines))
    return rc


if __name__ == "__main__":
    sys.exit(main())
