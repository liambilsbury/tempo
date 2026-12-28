#!/usr/bin/env python3
import sys
import time
from pathlib import Path

COMM = "pipeline"
USAGE = """usage: level0.py snap <stages.pid> [--proc DIR]
       level0.py window <before> <after>"""


def snap(pidfile, proc="/proc"):
    proc = Path(proc)
    try:
        pids = [p for p in Path(pidfile).read_text().split() if p.isdigit()]
    except OSError:
        pids = []
    total, threads, ours, foreign = 0, 0, [], 0
    for pid in pids:
        try:
            comm = (proc / pid / "comm").read_text().strip()
        except OSError:
            comm = ""
        if comm != COMM:
            foreign += 1
            continue
        ours.append(pid)
        for st in sorted((proc / pid / "task").glob("*/schedstat")):
            try:
                f = st.read_text().split()
                total += int(f[1])
                threads += 1
            except (OSError, IndexError, ValueError):
                continue
    return {"t_ns": time.monotonic_ns(), "rundelay_ns": total, "threads": threads,
            "pids": ",".join(ours) or "-", "foreign": foreign}


def fmt(d):
    return " ".join(f"{k}={d[k]}" for k in ("t_ns", "rundelay_ns", "threads", "pids", "foreign"))


def parse(text):
    out = {}
    for tok in text.split():
        k, sep, v = tok.partition("=")
        if sep:
            out[k] = v
    return out


def window(before, after):
    lines = []
    reason = ""
    try:
        t0, t1 = int(before["t_ns"]), int(after["t_ns"])
        r0, r1 = int(before["rundelay_ns"]), int(after["rundelay_ns"])
    except (KeyError, ValueError):
        return ["loop_rundelay_frac=-", "loop_rundelay_why=unreadable"]
    pb, pa = before.get("pids", "-"), after.get("pids", "-")
    if pb == "-":
        reason = "no_pipeline_pid"
    elif pb != pa:
        reason = "pids_differ"
    elif t1 <= t0:
        reason = "bad_window"
    elif r1 < r0:
        reason = "run_delay_backwards"
    lines += [f"loop_rundelay_window_ns={max(r1 - r0, 0)}", f"loop_wall_ns={max(t1 - t0, 0)}",
              f"loop_threads={after.get('threads', '-')}", f"loop_pids={pa}",
              f"loop_foreign_pids={after.get('foreign', '-')}"]
    if reason:
        lines += ["loop_rundelay_frac=-", f"loop_rundelay_why={reason}"]
    else:
        lines += [f"loop_rundelay_frac={(r1 - r0) / (t1 - t0):.6f}"]
    return lines


def main(argv):
    if len(argv) in (2, 4) and argv[0] == "snap":
        proc = "/proc"
        if len(argv) == 4:
            if argv[2] != "--proc":
                print(USAGE, file=sys.stderr)
                return 2
            proc = argv[3]
        print(fmt(snap(argv[1], proc)))
        return 0
    if len(argv) == 3 and argv[0] == "window":
        try:
            b, a = parse(Path(argv[1]).read_text()), parse(Path(argv[2]).read_text())
        except OSError:
            b, a = {}, {}
        print("\n".join(window(b, a)))
        return 0
    print(USAGE, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
