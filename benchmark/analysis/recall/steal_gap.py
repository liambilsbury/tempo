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


def gather(paired_path):
    rounds = json.loads((ROOT / paired_path).read_text())["rounds"]
    labels = [k for k in rounds[0] if k != "control"] if rounds else []
    out = {}
    for label in labels:
        rows = []
        for i, r in enumerate(rounds):
            if label not in r or "control" not in r:
                continue
            control_meta = inject_meta(EXP / f"control-r{i}")
            condition_meta = inject_meta(EXP / f"{label}-r{i}")
            if not control_meta or not condition_meta:
                continue
            run_delay_ns = (condition_meta.get("watched_vcpu_rundelay_window_ns", 0)
                            - control_meta.get("watched_vcpu_rundelay_window_ns", 0))
            steal_ns = (r[label]["steal_ticks"] - r["control"]["steal_ticks"]) * USER_HZ_NS
            runtime_lost_ns = (control_meta.get("watched_runtime_window_ns", 0)
                               - condition_meta.get("watched_runtime_window_ns", 0))
            rows.append({"round": i, "run_delay_ns": run_delay_ns, "steal_ns": steal_ns,
                         "runtime_lost_ns": runtime_lost_ns})
        if rows:
            out[label] = rows
    return out


def ratios(rows):
    steal_per_run_delay = [r["steal_ns"] / r["run_delay_ns"] for r in rows if r["run_delay_ns"] > 0]
    run_delay_per_runtime_lost = [r["run_delay_ns"] / r["runtime_lost_ns"] for r in rows if r["runtime_lost_ns"] > 0]
    steal_per_runtime_lost = [r["steal_ns"] / r["runtime_lost_ns"] for r in rows if r["runtime_lost_ns"] > 0]
    return steal_per_run_delay, run_delay_per_runtime_lost, steal_per_runtime_lost


def median_and_range(values):
    return f"{median(values):.2f} [{min(values):.2f}-{max(values):.2f}]" if values else "-"


def report(classes):
    if not classes:
        print("no paired rounds", file=sys.stderr)
        return 1
    header = (f"{'class':9} {'n':>3} {'run_delay ms':>13} {'steal ms':>9} {'runtime lost ms':>16} "
              f"{'steal/run_delay':>19} {'run_delay/lost':>19} {'steal/lost':>19}")
    print(header)
    print("-" * len(header))
    all_steal_per_run_delay, all_run_delay_per_runtime_lost = [], []
    for label, rows in classes.items():
        steal_per_run_delay, run_delay_per_runtime_lost, steal_per_runtime_lost = ratios(rows)
        all_steal_per_run_delay += steal_per_run_delay
        all_run_delay_per_runtime_lost += run_delay_per_runtime_lost
        run_delay_ms, steal_ms, runtime_lost_ms = (median([r[k] for r in rows]) / 1e6
                                                   for k in ("run_delay_ns", "steal_ns", "runtime_lost_ns"))
        print(f"{label:9} {len(rows):>3} {run_delay_ms:>13.0f} {steal_ms:>9.0f} {runtime_lost_ms:>16.0f} "
              f"{median_and_range(steal_per_run_delay):>19} {median_and_range(run_delay_per_runtime_lost):>19} "
              f"{median_and_range(steal_per_runtime_lost):>19}")
    if all_steal_per_run_delay and all_run_delay_per_runtime_lost:
        print(f"\nall: steal/run_delay {median(all_steal_per_run_delay):.2f} "
              f"run_delay/lost {median(all_run_delay_per_runtime_lost):.2f}")
    return 0


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--paired", required=True)
    a = ap.parse_args()
    from benchmark import lib
    lib.need_input(a.paired, "--paired", "steal_gap")
    return report(gather(a.paired))


if __name__ == "__main__":
    sys.exit(main())
