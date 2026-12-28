#!/usr/bin/env python3
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from benchmark.run.paired import median   # noqa: E402

EXP = ROOT / "results" / "experiments"
USER_HZ_NS = 10_000_000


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


def thawed(frozen_path):
    return json.loads((ROOT / frozen_path).read_text())["classes"]


def gather(paired_path):
    rounds = json.loads((ROOT / paired_path).read_text())["rounds"]
    labels = [k for k in rounds[0] if k != "control"] if rounds else []
    out = {}
    for label in labels:
        rows = []
        for i, r in enumerate(rounds):
            if label not in r or "control" not in r:
                continue
            cm = inject_meta(EXP / f"control-r{i}")
            hm = inject_meta(EXP / f"{label}-r{i}")
            if not cm or not hm:
                continue
            told = (hm.get("watched_vcpu_rundelay_window_ns", 0)
                    - cm.get("watched_vcpu_rundelay_window_ns", 0))
            read = (r[label]["steal_ticks"] - r["control"]["steal_ticks"]) * USER_HZ_NS
            lost = (cm.get("watched_runtime_window_ns", 0)
                    - hm.get("watched_runtime_window_ns", 0))
            rows.append({"round": i, "told_ns": told, "read_ns": read, "lost_ns": lost})
        if rows:
            out[label] = rows
    return out


def ratios(rows):
    pres = [r["read_ns"] / r["told_ns"] for r in rows if r["told_ns"] > 0]
    defi = [r["told_ns"] / r["lost_ns"] for r in rows if r["lost_ns"] > 0]
    tot = [r["read_ns"] / r["lost_ns"] for r in rows if r["lost_ns"] > 0]
    return pres, defi, tot


def report(paired_path, frozen="results/earlier_phase/frozen/stealgap-frozen.json", live=False):
    data = (thawed(frozen) if (not live and (ROOT / frozen).exists())
            else gather(paired_path))
    if not data:
        print("no paired rounds", file=sys.stderr)
        return 1
    print("T=run_delay G=steal L=runtime deficit\n")
    hdr = (f"{'class':9} {'n':>3} {'T ms':>9} {'G ms':>9} {'L ms':>9} "
           f"{'G/T presentation':>19} {'T/L definitional':>19} {'G/L overall':>13}")
    print(hdr)
    print("-" * len(hdr))
    summary = {}
    for label, rows in data.items():
        pres, defi, tot = ratios(rows)
        fmt = lambda xs: (f"{median(xs):.2f} [{min(xs):.2f}-{max(xs):.2f}]" if xs else "-")
        summary[label] = {
            "n": len(rows),
            "told_ms": median([r["told_ns"] for r in rows]) / 1e6,
            "read_ms": median([r["read_ns"] for r in rows]) / 1e6,
            "lost_ms": median([r["lost_ns"] for r in rows]) / 1e6,
            "presentation": pres, "definitional": defi, "overall": tot,
        }
        s = summary[label]
        print(f"{label:9} {s['n']:>3} {s['told_ms']:>9.0f} {s['read_ms']:>9.0f} "
              f"{s['lost_ms']:>9.0f} {fmt(pres):>19} {fmt(defi):>19} {fmt(tot):>13}")


    allp = [x for s in summary.values() for x in s["presentation"]]
    alld = [x for s in summary.values() for x in s["definitional"]]
    if allp and alld:
        mp, md = median(allp), median(alld)
        print(f"\nall: presentation {mp:.2f} definitional {md:.2f}")
    return summary


def verdict(paired="results/earlier_phase/paired/paired-stealgap.json", frozen="results/earlier_phase/frozen/stealgap-frozen.json"):
    data = thawed(frozen) if (ROOT / frozen).exists() else gather(paired)
    allp, alld, allo = [], [], []
    for rows in data.values():
        p, d, o = ratios(rows)
        allp += p
        alld += d
        allo += o
    return {"presentation": median(allp) if allp else None,
            "definitional": median(alld) if alld else None,
            "overall": median(allo) if allo else None}


def freeze(paired_path, out_path):
    from benchmark import lib
    lib.refuse_unpublishable_experiments()
    data = gather(paired_path)
    p = ROOT / out_path
    p.write_text(json.dumps({"source": str(paired_path), "classes": data},
                            indent=1, sort_keys=True) + "\n")
    print(f"froze {sum(len(v) for v in data.values())} -> {out_path}")
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--paired", default="results/earlier_phase/paired/paired-stealgap.json")
    ap.add_argument("--frozen", default="results/earlier_phase/frozen/stealgap-frozen.json")
    ap.add_argument("--live", action="store_true",
                    help="results/experiments/")
    ap.add_argument("--freeze")
    a = ap.parse_args()
    if a.live or a.freeze or not (ROOT / a.frozen).exists():
        from benchmark import lib
        lib.need_input(a.paired, "--paired", "steal_gap")
    if a.freeze:
        return freeze(a.paired, a.freeze)
    report(a.paired, a.frozen, a.live)
    return 0


if __name__ == "__main__":
    sys.exit(main())
