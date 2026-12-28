#!/usr/bin/env python3
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from benchmark.run.paired import median   # noqa: E402

PAIRED = "results/earlier_phase/paired/paired-classes-sweep.json"
HOG = "results/earlier_phase/paired/paired-feedback.json"

CLASSES = ["wake20k", "tlb"]
ARMS = ["fixed-hi-probe", "adaptive", "feedback", "fixed-lo"]
ROUNDS_REQUIRED = 16

HOG20_RATIO_PUBLISHED = 0.224
HOG20_ADAPTIVE_RELERR = 0.007103

P13_RATIO_MIN = 0.5
P13_VACUOUS_BELOW = 0.05
P14_RATIO_MIN = 0.4
P16_VACUOUS_WITHIN = 0.10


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


def arm_median(rounds, label, key):
    v = [r[label][key] for r in rounds if label in r and key in r[label]]
    return median(v) if v else None


def ratio(rounds, cls, num, den, key="over_deadline_frac"):
    a = arm_median(rounds, f"{cls}-{num}" if cls else num, key)
    b = arm_median(rounds, f"{cls}-{den}" if cls else den, key)
    if a is None or b is None or b == 0:
        return None
    return a / b


def run(paired_path=PAIRED, hog_path=HOG):
    rounds = rounds_of(paired_path)
    if rounds is None:
        print(f"{paired_path}: no data yet")
        return {}

    labels = [f"{c}-{a}" for c in CLASSES for a in ARMS]
    kept, void = [], []
    for i, r in enumerate(rounds):
        missing = [l for l in labels if l not in r]
        unconfirmed = [l for l in labels if l in r and not r[l].get("hit")]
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
    r_wake = ratio(rounds, "wake20k", "adaptive", "fixed-hi-probe")
    r_tlb = ratio(rounds, "tlb", "adaptive", "fixed-hi-probe")

    print("P13 wake20k adaptive/probe")
    probe_wake = arm_median(rounds, "wake20k-fixed-hi-probe", "over_deadline_frac")
    if probe_wake is not None and probe_wake < P13_VACUOUS_BELOW:
        out["P13"] = None
        verdict("wake20k ratio", None, f"VACUOUS: probe od {probe_wake} < {P13_VACUOUS_BELOW}")
    else:
        ok = r_wake is not None and r_wake > P13_RATIO_MIN
        out["P13"] = verdict("wake20k ratio", bool(ok),
                             f"ratio {r_wake} > {P13_RATIO_MIN}; hog20 {HOG20_RATIO_PUBLISHED}")

    print("\nP14 tlb adaptive/probe")
    err_tlb = arm_median(rounds, "tlb-adaptive", "mean_relerr")
    a = verdict("tlb ratio",
                bool(r_tlb is not None and r_tlb > P14_RATIO_MIN),
                f"ratio {r_tlb} > {P14_RATIO_MIN}; hog20 {HOG20_RATIO_PUBLISHED}")
    b = verdict("relerr > hog20",
                bool(err_tlb is not None and err_tlb > HOG20_ADAPTIVE_RELERR),
                f"relerr {err_tlb} vs {HOG20_ADAPTIVE_RELERR}")
    out["P14"] = bool(a and b)

    print("\nP15 ratio order")
    hog_rounds = rounds_of(hog_path)
    r_hog = ratio(hog_rounds, None, "adaptive", "fixed-hi-probe") if hog_rounds else None
    if r_hog is None:
        r_hog = HOG20_RATIO_PUBLISHED
        hog_src = f"published {HOG20_RATIO_PUBLISHED}"
    else:
        hog_src = f"{r_hog} five-arm"
    ok = (r_wake is not None and r_tlb is not None
          and r_wake > r_tlb > r_hog)
    out["P15"] = verdict("ratio(wake20k) > ratio(tlb) > ratio(hog20)", bool(ok),
                         f"wake20k {r_wake} > tlb {r_tlb} > hog20 {hog_src}")

    print("\nP16 adaptive/feedback tlb vs hog20")
    fb_tlb = ratio(rounds, "tlb", "adaptive", "feedback")
    fb_hog = ratio(hog_rounds, None, "adaptive", "feedback") if hog_rounds else None
    ad_tlb = arm_median(rounds, "tlb-adaptive", "over_deadline_frac")
    fbm_tlb = arm_median(rounds, "tlb-feedback", "over_deadline_frac")
    probe_tlb = arm_median(rounds, "tlb-fixed-hi-probe", "over_deadline_frac")
    idle = (probe_tlb and ad_tlb and fbm_tlb
            and abs(ad_tlb - probe_tlb) / probe_tlb < P16_VACUOUS_WITHIN
            and abs(fbm_tlb - probe_tlb) / probe_tlb < P16_VACUOUS_WITHIN)
    if idle:
        out["P16"] = None
        verdict("closer to 1", None, f"VACUOUS: arms within {P16_VACUOUS_WITHIN} of probe {ad_tlb} {fbm_tlb} {probe_tlb}")
    elif fb_hog is None:
        out["P16"] = None
        verdict("closer to 1", None, "VACUOUS: no hog20 feedback")
    else:
        ok = fb_tlb is not None and abs(fb_tlb - 1.0) < abs(fb_hog - 1.0)
        out["P16"] = verdict("closer to 1", bool(ok), f"tlb {fb_tlb} vs hog20 {fb_hog}")

    print("\nverdicts  " + "  ".join(
        f"{k}={'HIT' if v else 'VACUOUS' if v is None else 'MISS'}"
        for k, v in sorted(out.items())))
    return out


def _arm(od, err=0.0, full=1.0):
    return {"over_deadline_frac": od, "over_deadline": int(od * 1000), "mean_relerr": err,
            "full_quality_frac": full, "p999_ns": 2_000_000, "max_ns": 9_000_000,
            "compute_p50_ns": 700_000, "dropped": 0, "hit": 40000}


def _batch(n, wake_probe, wake_ad, tlb_probe, tlb_ad, tlb_fb, tlb_err, path_name):
    import tempfile
    rounds = []
    for i in range(n):
        k = 1 + 0.01 * (i % 5)
        rounds.append({
            "wake20k-fixed-hi-probe": _arm(wake_probe * k),
            "wake20k-adaptive": _arm(wake_ad * k, 0.006),
            "wake20k-feedback": _arm(wake_ad * k * 1.2, 0.004),
            "wake20k-fixed-lo": _arm(0.001, 0.0786, 0.0),
            "tlb-fixed-hi-probe": _arm(tlb_probe * k),
            "tlb-adaptive": _arm(tlb_ad * k, tlb_err),
            "tlb-feedback": _arm(tlb_fb * k, tlb_err * 1.1),
            "tlb-fixed-lo": _arm(0.02, 0.0786, 0.0),
        })
    p = Path(tempfile.mkdtemp()) / path_name
    p.write_text(json.dumps({"rounds": rounds}))
    return p


def _hog(n, ad, probe, fb):
    import tempfile
    rounds = [{"adaptive": _arm(ad, 0.0071), "fixed-hi-probe": _arm(probe),
               "feedback": _arm(fb, 0.009)} for _ in range(n)]
    p = Path(tempfile.mkdtemp()) / "hog.json"
    p.write_text(json.dumps({"rounds": rounds}))
    return p


ALL_HIT_BATCH = dict(wake_probe=0.50, wake_ad=0.42, tlb_probe=0.50, tlb_ad=0.30, tlb_fb=0.33,
                     tlb_err=0.030)


def selftest():
    import contextlib
    import io
    failures = []

    def score(hog=(0.11, 0.50, 0.20), **over):
        kw = dict(ALL_HIT_BATCH)
        kw.update(over)
        p = _batch(16, path_name="sweep.json", **kw)
        h = _hog(16, *hog) if hog else Path("/nonexistent/hog.json")
        with contextlib.redirect_stdout(io.StringIO()):
            return run(p, h)

    def expect(name, key, want, **over):
        got = score(**over)
        if got.get(key) is not want:
            failures.append(f"{name}: {key}={got.get(key)} want {want}")
            print(f"  FAIL  {name}")
        else:
            tag = {True: "HIT", False: "MISS", None: "VACUOUS"}[want]
            print(f"  ok  {key}={tag}  {name}")

    for k in ("P13", "P14", "P15", "P16"):
        expect("all HIT", k, True)

    expect("wake20k ratio low", "P13", False, wake_ad=0.20)
    expect("wake20k probe od < 0.05", "P13", None,
           wake_probe=0.02, wake_ad=0.01)

    expect("tlb ratio low", "P14", False, tlb_ad=0.15)
    expect("tlb relerr low", "P14", False, tlb_err=0.005)

    expect("tlb > wake20k", "P15", False, tlb_ad=0.42, wake_ad=0.30)

    expect("tlb feedback far from 1", "P16", False, tlb_fb=0.60)
    expect("tlb arms near probe", "P16", None,
           tlb_ad=0.49, tlb_fb=0.49, tlb_err=0.030)
    expect("no hog20", "P16", None, hog=None)

    if failures:
        print("\nSELFTEST FAILED")
        for f in failures:
            print(f"  {f}")
        return 1
    print("\nselftest: ok")
    return 0


MD_BEGIN = "<!-- CLASSES-VERDICTS:BEGIN -->"
MD_END = "<!-- CLASSES-VERDICTS:END -->"

TITLES = {
    "P13": "wake20k adaptive/probe > 0.5",
    "P14": "tlb adaptive/probe > 0.4, relerr > hog20",
    "P15": "ratio(wake20k) > ratio(tlb) > ratio(hog20)",
    "P16": "adaptive/feedback tlb closer to 1 than hog20",
}


def markdown(paired_path=PAIRED, hog_path=HOG):
    import contextlib
    import io
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        got = run(paired_path, hog_path)
    if not got:
        return f"{MD_BEGIN}\n*unscored*\n{MD_END}"
    tag = {True: "HIT", False: "MISS", None: "VACUOUS"}
    out = [MD_BEGIN, "", "| prediction | claim | verdict |", "|---|---|---|"]
    for k in ("P13", "P14", "P15", "P16"):
        out.append(f"| **{k}** | {TITLES[k]} | **{tag[got.get(k)]}** |")
    out += ["", "*`benchmark/score/nested/classes.py`*",
            "", "```", buf.getvalue().rstrip(), "```", "", MD_END]
    return "\n".join(out)


def write_markdown(doc, paired_path=PAIRED, hog_path=HOG, check=False):
    from benchmark import lib
    lib.refuse_unpublishable_json(paired_path)
    lib.refuse_unpublishable_json(hog_path)
    p = Path(doc)
    if not p.is_absolute():
        p = ROOT / p
    text = p.read_text()
    block = markdown(paired_path, hog_path)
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
    ap.add_argument("--hog", default=str(HOG))
    ap.add_argument("--selftest", action="store_true")
    ap.add_argument("--markdown", metavar="DOC", default=None)
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    if args.selftest:
        return selftest()
    from benchmark import lib
    lib.need_input(args.paired, "--paired", "classes")
    lib.need_input(args.hog, "--hog", "classes")
    if args.markdown:
        write_markdown(args.markdown, args.paired, args.hog, check=args.check)
        print(f"{args.markdown}: {'ok' if args.check else 'written'}")
        return 0
    run(args.paired, args.hog)
    return 0


if __name__ == "__main__":
    sys.exit(main())
