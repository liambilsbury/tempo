#!/usr/bin/env python3
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from benchmark.run.paired import median, sign_test, wilcoxon   # noqa: E402
from benchmark.analysis.recall import in_loop as in_loop_recall                             # noqa: E402
from benchmark.analysis.recall import gap_detector as gap_detector_recall                             # noqa: E402

PAIRED = "results/earlier_phase/paired/paired-guarantee.json"
DETECTORS_FROZEN = "results/earlier_phase/frozen/guarantee-detectors-frozen.json"

CONTROL = "guarantee-control"
CLASSES = ["guarantee-violate-tlbq", "guarantee-violate-wake"]
GAPCPU = 4
ALPHA = 0.05
USER_HZ_NS = 10_000_000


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


def raw_diffs(rounds, label, key):
    return [r[label][key] - r[CONTROL][key]
            for r in rounds if label in r and CONTROL in r
            and key in r[label] and key in r[CONTROL]]


def hit_deltas(rounds, label):
    return [r[label]["hit"] - r[CONTROL]["hit"]
            for r in rounds if label in r and CONTROL in r
            and "hit" in r[label] and "hit" in r[CONTROL]]


def arm_scores(rows_by_label, paired_recall_fn, denom_key="outside_frac"):
    ctl = rows_by_label.get(CONTROL, [])
    by_round = {r["round"]: r for r in ctl}
    out = {}
    for label in CLASSES:
        rows = rows_by_label.get(label, [])
        recall = paired_recall_fn(rows, ctl)
        diffs = [r["detector_frac"] - by_round[r["round"]]["detector_frac"]
                 for r in rows if r["round"] in by_round]
        w, _ = wilcoxon(diffs) if diffs else (1.0, 0)
        s, pos, neg = sign_test(diffs) if diffs else (1.0, 0, 0)
        out[label] = {
            "recall": median(recall) if recall else None, "n_recall": len(recall),
            "diffs": diffs, "wilcoxon_p": w, "sign_p": s, "pos": pos, "neg": neg,
            "median_diff": median(diffs) if diffs else None,
        }
    return out


def detector_data(paired_path=PAIRED, frozen=DETECTORS_FROZEN, live=False):
    p = Path(frozen)
    if not p.is_absolute():
        p = ROOT / p
    if not live and p.exists():
        d = json.loads(p.read_text())
        return d["inloop"], d["gapdet"]
    return in_loop_recall.gather(paired_path, vcpu=1), gap_detector_recall.gather(paired_path, GAPCPU)


def freeze_detectors(paired_path=PAIRED, out=DETECTORS_FROZEN):
    from benchmark import lib
    lib.refuse_unpublishable_experiments()
    in_loop_rows = in_loop_recall.gather(paired_path, vcpu=1)
    gap_detector_rows = gap_detector_recall.gather(paired_path, GAPCPU)
    p = ROOT / out
    p.write_text(json.dumps({"inloop": in_loop_rows, "gapdet": gap_detector_rows}, indent=1,
                             sort_keys=True) + "\n")
    n = sum(len(v) for v in in_loop_rows.values()) + sum(len(v) for v in gap_detector_rows.values())
    print(f"froze {n} -> {out}")
    return p


def run(paired_path=PAIRED, live=False):
    rounds = rounds_of(paired_path)
    if rounds is None:
        print(f"{paired_path}: no data yet")
        return {}
    print(f"{len(rounds)} rounds\n")

    in_loop_rows, gap_detector_rows = detector_data(paired_path, live=live)
    in_loop_scored = arm_scores(in_loop_rows, in_loop_recall.paired_recall)
    gap_detector_scored = arm_scores(gap_detector_rows, lambda rows, ctl: gap_detector_recall.paired_recalls(rows, ctl)[0])

    out = {}

    ctl_od = [r[CONTROL]["over_deadline_frac"] for r in rounds if CONTROL in r]
    ctl_hit = [r[CONTROL]["hit"] for r in rounds if CONTROL in r]
    print("guarantee-control")
    print(f"  od median {median(ctl_od):.4f}  [{min(ctl_od):.4f}-"
          f"{max(ctl_od):.4f}]  n={len(ctl_od)}")
    print(f"  hit median {median(ctl_hit):.0f}  [{min(ctl_hit)}-{max(ctl_hit)}]  n={len(ctl_hit)}")
    out["control_over_deadline_frac"] = median(ctl_od)
    out["control_hit"] = median(ctl_hit)

    print("\nP22 in-loop tlbq")
    p22 = in_loop_scored["guarantee-violate-tlbq"]
    out["P22"] = verdict("separates", bool(p22["wilcoxon_p"] < ALPHA),
                          f"w p={p22['wilcoxon_p']} {p22['pos']}+/{p22['neg']}- "
                          f"recall={p22['recall']} n={p22['n_recall']}")

    print("\nP23 in-loop wake")
    p23 = in_loop_scored["guarantee-violate-wake"]
    out["P23"] = verdict("no separation", bool(p23["wilcoxon_p"] >= ALPHA),
                          f"w p={p23['wilcoxon_p']} {p23['pos']}+/{p23['neg']}- "
                          f"recall={p23['recall']} n={p23['n_recall']}")

    print("\nP24 gap_detector/in-loop recall")
    gd_wake, il_wake = gap_detector_scored["guarantee-violate-wake"]["recall"], p23["recall"]
    gd_tlbq, il_tlbq = gap_detector_scored["guarantee-violate-tlbq"]["recall"], p22["recall"]
    if gd_wake is None or il_wake is None or gd_tlbq is None or il_tlbq is None:
        out["P24"] = verdict("recall", None,
                              "VOID: "
                              f"gap_detector_wake={gd_wake} in_loop_wake={il_wake} "
                              f"gap_detector_tlbq={gd_tlbq} in_loop_tlbq={il_tlbq}")
    else:
        wake_ok = gd_wake <= il_wake
        ratio_tlbq = (gd_tlbq / il_tlbq) if il_tlbq not in (0, None) else float("inf")
        tlbq_ok = 0.5 <= ratio_tlbq <= 2.0
        out["P24"] = verdict(
            "recall", bool(wake_ok and tlbq_ok),
            f"wake {gd_wake:.3f}/{il_wake:.3f} {wake_ok}; "
            f"tlbq {gd_tlbq:.3f}/{il_tlbq:.3f} ratio={ratio_tlbq:.3f} {tlbq_ok}")

    print("\nP25 steal")
    steal_detail = []
    steal_hit = True
    for label in CLASSES:
        diffs = raw_diffs(rounds, label, "steal_ticks")
        w, _ = wilcoxon(diffs) if diffs else (1.0, 0)
        s, pos, neg = sign_test(diffs) if diffs else (1.0, 0, 0)
        sep = w < ALPHA
        steal_hit = steal_hit and not sep
        steal_detail.append(f"{label}: w p={w} {pos}+/{neg}- "
                             f"median {median(diffs) if diffs else None:+} ticks n={len(diffs)}")
    out["P25"] = verdict("no separation", steal_hit,
                          "; ".join(steal_detail))

    print("\nhit delta")
    for label in CLASSES:
        hd = hit_deltas(rounds, label)
        print(f"  {label}: median {median(hd) if hd else None} "
              f"[{min(hd) if hd else '-'}-{max(hd) if hd else '-'}] "
              f"<=0 {sum(1 for d in hd if d <= 0)}/{len(hd)}")

    tags = {True: "HIT", False: "MISS", None: "VOID"}
    print("\nverdicts  " + "  ".join(f"{k}={tags.get(out.get(k))}" for k in
                                      ("P22", "P23", "P24", "P25")))
    return out


MD_BEGIN = "<!-- GUARANTEE-VERDICTS:BEGIN -->"
MD_END = "<!-- GUARANTEE-VERDICTS:END -->"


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
           f"| **P22** | in-loop tlbq separates | "
           f"**{tag[got.get('P22')]}** |",
           f"| **P23** | in-loop wake no separation | **{tag[got.get('P23')]}** |",
           f"| **P24** | recall gap_detector <= in-loop wake, within 2x tlbq | "
           f"**{tag[got.get('P24')]}** |",
           f"| **P25** | steal no separation | **{tag[got.get('P25')]}** |"]
    out += ["", "*`benchmark/score/nested/violation.py`*",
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
    ap.add_argument("--freeze", action="store_true",
                    help=f"results/experiments/ -> {DETECTORS_FROZEN}")
    ap.add_argument("--live", action="store_true",
                    help="results/experiments/")
    args = ap.parse_args()
    from benchmark import lib
    lib.need_input(args.paired, "--paired", "guarantee")
    if args.freeze:
        freeze_detectors(args.paired)
        return 0
    if args.markdown:
        write_markdown(args.markdown, args.paired, check=args.check)
        print(f"{args.markdown}: {'ok' if args.check else 'written'}")
        return 0
    run(args.paired, live=args.live)
    return 0


if __name__ == "__main__":
    sys.exit(main())
