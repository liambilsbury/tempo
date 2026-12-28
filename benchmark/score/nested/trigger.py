#!/usr/bin/env python3
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from benchmark.run.paired import median, sign_test, wilcoxon   # noqa: E402

PAIRED = "results/earlier_phase/paired/paired-trigger.json"

FRAMES_REQUESTED = 300
FRAMES_TOLERANCE = 0.10
P29_BAND = 0.20
ALPHA = 0.05


def verdict(name, state, detail):
    tag = {True: "HIT ", False: "MISS", None: "VOID"}[state]
    print(f"  {tag}  {name}\n        {detail}")
    return state


def rounds_of(path):
    p = Path(path)
    if not p.is_absolute():
        p = ROOT / p
    if not p.exists():
        return None
    return json.loads(p.read_text())["rounds"]


LABELS = ("trigger-timer", "trigger-timer-hog", "trigger-irq", "trigger-irq-hog")


def usable_rounds(rounds):
    kept, dropped = [], []
    lo = FRAMES_REQUESTED * (1 - FRAMES_TOLERANCE)
    for i, r in enumerate(rounds):
        missing = [l for l in LABELS if l not in r]
        short = [l for l in LABELS if l in r and r[l].get("frames", 0) < lo]
        if missing or short:
            dropped.append((i, missing, short))
        else:
            kept.append(r)
    return kept, dropped


def run(paired_path=PAIRED):
    rounds = rounds_of(paired_path)
    if rounds is None:
        print(f"{paired_path}: no data yet")
        return {}
    rounds, dropped = usable_rounds(rounds)
    if dropped:
        print(f"{len(dropped)}/{len(rounds) + len(dropped)} round(s) void:")
        for i, missing, short in dropped:
            reasons = []
            if missing:
                reasons.append(f"missing {', '.join(missing)}")
            if short:
                reasons.append(f"short {', '.join(short)}")
            print(f"  round {i}: {'; '.join(reasons)}")
    print(f"{len(rounds)} rounds\n")
    if not rounds:
        print("no usable rounds")
        return {}

    out = {}

    print(f"P29 irq/timer p999 within {P29_BAND:.0%}")
    diffs = [r["trigger-irq"]["p999_ns"] - r["trigger-timer"]["p999_ns"] for r in rounds]
    ratios = [r["trigger-irq"]["p999_ns"] / r["trigger-timer"]["p999_ns"] for r in rounds
              if r["trigger-timer"]["p999_ns"] > 0]
    w, _ = wilcoxon(diffs)
    s, pos, neg = sign_test(diffs)
    m_ratio = median(ratios) if ratios else None
    within_band = m_ratio is not None and (1 - P29_BAND) <= m_ratio <= (1 + P29_BAND)
    sig_outside = w < ALPHA and not within_band
    out["P29"] = verdict(
        "within band", bool(within_band or not sig_outside),
        f"ratio={m_ratio} w p={w} {pos}+/{neg}- d={median(diffs):+.0f} ns")

    print("\nP30 p999 residual > 0")
    resid = [
        (r["trigger-irq-hog"]["p999_ns"] - r["trigger-irq"]["p999_ns"])
        - (r["trigger-timer-hog"]["p999_ns"] - r["trigger-timer"]["p999_ns"])
        for r in rounds
    ]
    wr, _ = wilcoxon(resid)
    sr, posr, negr = sign_test(resid)
    m_resid = median(resid)
    out["P30"] = verdict(
        "residual", bool(m_resid > 0 and wr < ALPHA),
        f"residual={m_resid:+.0f} ns w p={wr} {posr}+/{negr}-")

    tags = {True: "HIT", False: "MISS", None: "VOID"}
    print("\nverdicts  " + "  ".join(f"{k}={tags.get(out.get(k))}" for k in ("P29", "P30")))
    return out


MD_BEGIN = "<!-- TRIGGER-VERDICTS:BEGIN -->"
MD_END = "<!-- TRIGGER-VERDICTS:END -->"


def markdown(paired_path=PAIRED):
    import contextlib
    import io
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        got = run(paired_path)
    if not got:
        return f"{MD_BEGIN}\n*unscored*\n{MD_END}"
    tag = {True: "HIT", False: "MISS", None: "VOID"}
    out = [MD_BEGIN, "", "| prediction | claim | verdict |", "|---|---|---|",
           f"| **P29** | p999 irq/timer within 20% | "
           f"**{tag[got.get('P29')]}** |",
           f"| **P30** | p999 residual > 0, separates | "
           f"**{tag[got.get('P30')]}** |"]
    out += ["", "*`benchmark/score/nested/trigger.py`*",
            "", "```", buf.getvalue().rstrip(), "```", "", MD_END]
    return "\n".join(out)


def write_markdown(doc, paired_path=PAIRED, check=False):
    from benchmark import lib
    lib.refuse_unpublishable_json(paired_path)
    p = Path(doc)
    if not p.is_absolute():
        p = ROOT / p
    text = p.read_text()
    block = markdown(paired_path)
    if MD_BEGIN not in text or MD_END not in text:
        raise SystemExit(f"{doc}: no markers")
    head, rest = text.split(MD_BEGIN, 1)
    _, tail = rest.split(MD_END, 1)
    if check:
        current = MD_BEGIN + rest.split(MD_END, 1)[0] + MD_END
        if lib.renamed_translator(("path", "env", "flag", "label", "text"))(current).strip() != block.strip():
            raise SystemExit(f"{doc}: block differs")
        return p
    p.write_text(head + block + tail)
    return p


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--paired", default=str(PAIRED))
    ap.add_argument("--markdown", metavar="DOC", default=None)
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    from benchmark import lib
    lib.need_input(args.paired, "--paired", "trigger")
    if args.markdown:
        write_markdown(args.markdown, args.paired, check=args.check)
        print(f"{args.markdown}: {'ok' if args.check else 'written'}")
        return 0
    run(args.paired)
    return 0


if __name__ == "__main__":
    sys.exit(main())
