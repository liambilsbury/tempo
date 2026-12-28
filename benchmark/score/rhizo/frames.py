#!/usr/bin/env python3
import collections
import json
import re
import statistics
import struct
import sys
from pathlib import Path

HDR = struct.Struct("<7Q4I")
HELD_NS = 2_000_000
SEQ, J_SENSOR, J_ACTUATOR = 0, 5, 6
CPU_COMPUTE = 8
STEAL_FIELD = 8
HEADROOM_SKIP_NS = 5_000_000_000
USAGE = """usage: frames.py RUN_DIR"""


def read_frames(path):
    raw = Path(path).read_bytes()
    return [HDR.unpack_from(raw, i) for i in range(0, len(raw) - len(raw) % HDR.size, HDR.size)]


def read_windows(text):
    rx = re.compile(r"^WIN cpu=(\d+) start_ns=(\d+) end_ns=(\d+)$")
    out = {}
    for line in text.splitlines():
        m = rx.match(line)
        if m:
            out.setdefault(int(m.group(1)), []).append((int(m.group(2)), int(m.group(3))))
    return out


def load_held(text):
    return sum(int(m.group(1)) for m in re.finditer(r"^CPU_LOAD cpu=\d+ .*held_ns=(\d+)$", text, re.M))


def overlap(a0, a1, b0, b1):
    return max(0, min(a1, b1) - max(a0, b0))


def union(lists):
    out = []
    for s, e in sorted(iv for lst in lists for iv in lst):
        if out and s <= out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], e))
        else:
            out.append((s, e))
    return out


def intersect(a, b):
    a, b, out, i, j = union([a]), union([b]), [], 0, 0
    while i < len(a) and j < len(b):
        s, e = max(a[i][0], b[j][0]), min(a[i][1], b[j][1])
        if s < e:
            out.append((s, e))
        if a[i][1] < b[j][1]:
            i += 1
        else:
            j += 1
    return out


def windows_in(windows, a, b):
    return sum(overlap(s, e, a, b) for s, e in windows)


def held_in(slices, a, b):
    total = 0
    for _, ts, dur, held in slices:
        if dur > 0:
            total += held * overlap(ts, ts + dur, a, b) // dur
        elif a <= ts < b:
            total += held
    return total


def epoch(frames, period):
    return min(f[J_SENSOR] - f[SEQ] * period for f in frames)


def keep_records(frames, period, n_frames):
    inside = [f for f in frames if f[SEQ] < n_frames]
    if not inside:
        return [], len(frames)
    floor = statistics.median(f[J_SENSOR] - f[SEQ] * period for f in inside) - period / 2
    kept = [f for f in inside if f[J_SENSOR] - f[SEQ] * period >= floor]
    return kept, len(frames) - len(kept)


def count(frames, period, n_frames, windows_by_cpu, slices, level):
    if not frames:
        raise ValueError("no frames")
    kept, torn = keep_records(frames, period, n_frames)
    if not kept:
        raise ValueError("no seq < frames")
    e0 = epoch(kept, period)
    recorded = {f[SEQ]: f for f in kept}
    late = {k for k, f in recorded.items() if f[J_ACTUATOR] > e0 + k * period + period}
    lists = list(windows_by_cpu.values())
    every = union(lists[:1])
    for w in lists[1:]:
        every = intersect(every, w)
    some = union(lists)
    c = dict(frames_sent=n_frames, recorded=len(recorded), torn_records=torn, dropped=n_frames - len(recorded), late=len(late),
             missed=0, missed_labelled=0, missed_held=0, missed_held_labelled=0, clear=0, clear_labelled=0, partial=0)
    for k in range(n_frames):
        r = e0 + k * period
        missed = int(k not in recorded or k in late)
        labelled = int(held_in(slices, r, r + period) >= HELD_NS)
        c["missed"] += missed
        c["missed_labelled"] += missed * labelled
        if level == "pc":
            continue
        if level == "vm" and windows_in(every, r, r + period) >= HELD_NS:
            c["missed_held"] += missed
            c["missed_held_labelled"] += missed * labelled
        elif level != "vm" or windows_in(some, r, r + period) == 0:
            c["clear"] += 1
            c["clear_labelled"] += labelled
        else:
            c["partial"] += 1
    a, b = e0, e0 + n_frames * period
    c["span_ns"] = b - a
    c["missed_frac"] = round(c["missed"] / n_frames, 6)
    c["injected_ns"] = windows_in(every, a, b) if level == "vm" else 0
    c["delayd_held_ns"] = held_in(slices, a, b)
    c["cpus_used"] = len({f[CPU_COMPUTE] for f in kept})
    return c


def kv(path):
    p = Path(path)
    if not p.exists():
        return {}
    return dict(t.split("=", 1) for t in p.read_text().split() if "=" in t)


def steal_ns(before, after):
    def ticks(text):
        lines = text.strip().split("\n")
        return int(lines[0].split()[STEAL_FIELD]), int(lines[1])
    try:
        (s0, hz), (s1, _) = ticks(before), ticks(after)
    except (IndexError, ValueError):
        return -1
    return (s1 - s0) * 1_000_000_000 // hz


def grant_of(status_text, tid):
    try:
        st = json.loads(status_text)
        sessions, grants = st.get("sessions", {}), st.get("grants", {})
    except (ValueError, AttributeError):
        return "none", 0
    for s in sessions.values():
        for host_tid, t in s.get("threads", {}).items():
            if t.get("ns_tid") == tid:
                runtime, period = (grants.get(host_tid) or [0, 0])[:2]
                bw = runtime / period if t.get("policy") == "deadline" and period else 0
                return t.get("policy", "none"), bw
    return "none", 0


def grant_over(texts, tid):
    got = [grant_of(t, tid) for t in texts]
    if not got:
        return "none", 0, 0
    policy = collections.Counter(p for p, _ in got).most_common(1)[0][0]
    return policy, round(sum(bw for _, bw in got) / len(got), 6), len(got)


def frame_cpu_over(texts, tid):
    got = []
    for t in texts:
        try:
            sessions = json.loads(t).get("sessions", {})
        except (ValueError, AttributeError):
            continue
        for s in sessions.values():
            for th in s.get("threads", {}).values():
                v = th.get("frame_cpu_ns")
                if th.get("ns_tid") == tid and isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0:
                    got.append(v)
    return int(statistics.median(got)) if got else 0


def counters_span(d):
    files = sorted(Path(d).glob("rtd-stat-[0-9]*.txt"))
    if len(files) < 2:
        return -1, 0
    try:
        first, last = (f.read_text().strip().split("\n") for f in (files[0], files[-1]))
        span = round((float(last[2].split()[0]) - float(first[2].split()[0])) * 1e9)
    except (IndexError, ValueError):
        return -1, 0
    steal = steal_ns("\n".join(first[:2]), "\n".join(last[:2]))
    return (steal, span) if steal >= 0 and span > 0 else (-1, 0)


def headroom_facts(text):
    calls = []
    for line in text.splitlines():
        m = re.fullmatch(r"H t_ns=(\d+) rc=(-?\d+) value=(\S+) call_us=\d+", line.strip())
        if m:
            calls.append((int(m.group(1)), int(m.group(2)), m.group(3)))
    start = calls[0][0] + HEADROOM_SKIP_NS if calls else 0
    late = [(rc, v) for t, rc, v in calls if t >= start]
    answers = [float(v) for rc, v in late if rc == 0 and v != "nan"]
    return {"headroom_calls": len(calls), "headroom_answers": len(answers),
            "headroom_nan": sum(rc == 0 and v == "nan" for rc, v in late), "headroom_errors": sum(rc != 0 for _, rc, _ in calls),
            "headroom_median": round(statistics.median(answers), 2) if answers else -1,
            "headroom_done": int(any(l.strip() == "HEADROOM done" for l in text.splitlines()))}


def rtd_facts(text, loop_ids):
    opened, paused, refused = {}, 0, 0
    for line in text.splitlines():
        m = re.search(r"\bsession (\S+) opened tgid=(\d+)", line)
        if m:
            opened[m.group(1)] = int(m.group(2))
            continue
        m = re.search(r"\bsession (\S+) paused\b", line)
        if m:
            paused += opened.get(m.group(1)) in loop_ids
            continue
        m = re.search(r"\brefused tid=(\d+) ", line)
        if m:
            refused += int(m.group(1)) in loop_ids
    return paused, refused


def run_facts(d):
    d = Path(d)
    conf = kv(d / "run.conf")
    period, level, n_frames, load_cpus = int(conf["period_ns"]), conf["level"], int(conf["frames"]), int(conf["load_cpus"])
    compute = int(conf["compute_tid"])
    watched = {int(conf["sensor_tid"]), compute, int(conf["actuator_tid"])}
    slices = [s for s in json.loads((d / "slices.json").read_text())["slices"] if s[0] in watched]
    log = (d / "cpu_load.log").read_text() if level == "vm" else ""
    read = read_windows(log)
    windows = {c: read.get(c, []) for c in range(load_cpus)} if level == "vm" else {}
    f = {k: conf[k] for k in ("label", "level", "adpf", "duty", "load_s")}
    f["load_cpus"] = load_cpus
    actuator = read_frames(d / "actuator.bin")
    f.update(count(actuator, period, n_frames, windows, slices, level))
    f["actuator_records"] = len(actuator)
    work = [r[3] - r[2] for r in actuator if r[3] > r[2]]
    f["compute_work_ns"] = int(statistics.median(work)) if work else 0
    f["telemetry_records"] = len(read_frames(d / "telemetry.bin"))
    f["recorder_lost"] = f["actuator_records"] - f["telemetry_records"]
    f["load_all_windows_ns"] = sum(e - s for w in windows.values() for s, e in w)
    f["load_held_ns"] = load_held(log)
    f["inject_cpu_ns"] = int(kv(d / "inject.out").get("cpu_consumed_ns", 0)) if level == "pc" else 0
    sb, sa = d / "stat-before.txt", d / "stat-after.txt"
    f["guest_steal_ns"] = steal_ns(sb.read_text(), sa.read_text()) if sb.exists() and sa.exists() else -1
    loop_ids = {int(p) for p in (d / "pids.txt").read_text().split()} | watched
    f["sessions_paused"], f["grant_refusals"] = rtd_facts((d / "rtd.log").read_text(), loop_ids)
    samples = [p.read_text() for p in sorted(d.glob("rtd-status-[0-9]*.json"))]
    f["compute_policy"], f["compute_grant_bw"], f["status_samples"] = grant_over(samples, compute)
    f["slot_us"], f["telemetry_adpf"] = conf.get("slot_us", "100000"), conf.get("telemetry_adpf", "off")
    tel = int(conf.get("telemetry_tid", "0"))
    f["telemetry_policy"] = grant_over(samples, tel)[0] if tel else "none"
    for name in ("sensor", "compute", "actuator"):
        f[f"{name}_frame_cpu_ns"] = frame_cpu_over(samples, int(conf[f"{name}_tid"]))
    f["loop_steal_ns"], f["loop_span_ns"] = counters_span(d)
    logs = [d / "android" / f"{n}.log" for n in ("sensor", "compute", "actuator", "telemetry")]
    f["hint_sessions_open"] = sum(p.exists() and any(l.startswith("OBS hint_session=open") for l in p.read_text().splitlines()) for p in logs)
    if conf.get("headroom") == "on":
        f["headroom"] = "on"
        f.update(headroom_facts((d / "android" / "headroom.log").read_text()))
    f["settle_s"] = int(kv(d / "settle.txt").get("settle_s", -1))
    for when in ("start", "end"):
        e = kv(d / f"exclusive-{when}.txt")
        f[f"exclusive_{when}"] = int(e.get("exclusive", 0))
        f[f"why_{when}"] = e.get("why", "missing")
        f[f"load1_{when}"] = e.get("load1", "-")
        f[f"vcpus_pinned_{when}"] = int(kv(d / f"vcpus-{when}.txt").get("vcpus_pinned", 0))
    f.update(kv(d / "versions.txt"))
    f["slices"] = len(slices)
    return f


def fact_line(f):
    return "FACT " + " ".join(f"{k}={v}" for k, v in f.items())


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) != 1:
        print(USAGE, file=sys.stderr)
        return 2
    try:
        print(fact_line(run_facts(argv[0])))
    except (OSError, KeyError, ValueError) as e:
        print(f"{argv[0]}: {e}", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
