#!/usr/bin/env python3
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
from benchmark.run.paired import median, sign_test  # noqa: E402

ARMS = ("noload-noadpf", "noload-adpf", "vmload-noadpf", "vmload-adpf", "pcload-noadpf", "pcload-adpf")
KEEP_FLOOR = 12
RECALL_BAR, FALSE_BAR, BELOW_BAR, RATIO_BAR, P_BAR = 0.90, 0.02, 0.05, 0.5, 0.05
MIN_HELD, MIN_CLEAR, MIN_MISSED = 50, 1000, 50
GRANT_GROWTH = 1.25
RENDERER = {"on": "virgl", "off": "llvmpipe"}
DRIFT_SLOT_US = "97000"
DRIFT_GUEST_KERNEL = "steal"
USAGE = """usage: score.py <paired.json> [--gpu on|off] [--drift]
       score.py --compare <rhizo.json> <rhizo-nogpu.json>"""


def arm_of(label):
    return next((a for a in ARMS if label == f"rhizo-{a}" or label.endswith(f"-rhizo-{a}")), None)


def arrived(f):
    level, duty = f.get("level"), float(f.get("duty", 0)) / 100
    if level == "none":
        return True
    if level == "vm":
        return f["injected_ns"] >= 0.9 * duty * f["span_ns"] and f["load_held_ns"] >= 0.8 * f["load_all_windows_ns"]
    if level == "pc":
        return f["inject_cpu_ns"] >= 0.9 * duty * float(f["load_s"]) * 1e9 * int(f["load_cpus"])
    return False


def not_kept(f):
    if not isinstance(f, dict):
        return ["no run"]
    reason = [name for k, name in (("exclusive_start", "busy start"),
                                ("exclusive_end", "busy end"),
                                ("vcpus_pinned_start", "unpinned start"),
                                ("vcpus_pinned_end", "unpinned end")) if f.get(k) != 1]
    if not arrived(f):
        reason.append("no arrival")
    if f.get("adpf") == "on" and f.get("sessions_paused") != 0:
        reason.append("hint sessions paused")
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


def pooled(rounds, arms, num, den):
    return sum(r[a][num] for r in rounds for a in arms), sum(r[a][den] for r in rounds for a in arms)


def frac_line(name, n, d, bar, side, minimum, what):
    if d < minimum:
        return f"{name} MISS: {what} {n}/{d} < {minimum}"
    v = n / d
    ok = v >= bar if side == "at least" else v <= bar
    return f"{name} {'HIT' if ok else 'MISS'}: {what} {n}/{d} = {v:.3f} ({side} {bar})"


def ratio(rounds, arm, base):
    a = [r[arm]["missed_frac"] for r in rounds]
    b = [r[base]["missed_frac"] for r in rounds]
    mb = median(b)
    p, up, down = sign_test([x - y for x, y in zip(a, b)])
    return (median(a) / mb if mb else None), p, up, down


def _r(x):
    return "undefined" if x is None else f"{x:.4f}"


def gpu_disagreements(d, gpu):
    want = {"gpu": gpu, "renderer": RENDERER[gpu]}
    absent = want if gpu == "on" else {"gpu": "none", "renderer": "none"}
    out = []
    for i, r in enumerate(d["rounds"]):
        for label, f in r.items():
            got = {k: str(f.get(k, absent[k])) if isinstance(f, dict) else "none" for k in want}
            if got != want:
                out.append(f"run {label} round {i + 1} has gpu={got['gpu']} renderer={got['renderer']}, "
                           f"not gpu={gpu} renderer={want['renderer']}")
    return out


def slot_disagreements(d, slot):
    return [f"run {label} round {i + 1} has slot_us={f.get('slot_us', '100000') if isinstance(f, dict) else 'none'}, not {slot}"
            for i, r in enumerate(d["rounds"]) for label, f in r.items()
            if not isinstance(f, dict) or str(f.get("slot_us", "100000")) != slot]


def kernel_disagreements(d, kernel):
    return [f"run {label} round {i + 1} has guest_kernel={f.get('guest_kernel', 'stock') if isinstance(f, dict) else 'none'}, not {kernel}"
            for i, r in enumerate(d["rounds"]) for label, f in r.items()
            if not isinstance(f, dict) or str(f.get("guest_kernel", "stock")) != kernel]


def drift_lines(keep):
    def cpu(arm):
        got = [r[arm]["compute_frame_cpu_ns"] for r in keep if r[arm].get("compute_frame_cpu_ns", 0) > 0]
        return median(got) if got else 0
    base = cpu("noload-adpf")
    vm, pc = (cpu("vmload-adpf") / base, cpu("pcload-adpf") / base) if base else (None, None)

    def over_work(arm):
        got = [r[arm]["compute_frame_cpu_ns"] / r[arm]["compute_work_ns"] for r in keep
               if r[arm].get("compute_frame_cpu_ns", 0) > 0 and r[arm].get("compute_work_ns", 0) > 0]
        return median(got) if got else None

    def steal(arm):
        runs = [r[arm] for r in keep if r[arm]["loop_steal_ns"] >= 0 and r[arm]["loop_span_ns"] > 0]
        span = sum(4 * f["loop_span_ns"] for f in runs)
        return sum(f["loop_steal_ns"] for f in runs) / span if span else None
    adpf = [r[a] for r in keep for a in ARMS if a.endswith("-adpf")]
    dl = sum(f.get("telemetry_policy") == "deadline" for f in adpf)
    lost, sent = pooled(keep, ["vmload-adpf"], "recorder_lost", "frames_sent")
    return [f"reported: compute CPU/frame, VM/none {_r(vm)}, PC/none {_r(pc)}",
            f"reported: compute CPU/work, "
            f"none {_r(over_work('noload-adpf'))}, VM {_r(over_work('vmload-adpf'))}, PC {_r(over_work('pcload-adpf'))}",
            f"reported: PC steal, "
            f"noadpf {_r(steal('pcload-noadpf'))}, adpf {_r(steal('pcload-adpf'))}",
            f"reported: SCHED_DEADLINE telemetry {dl}/{len(adpf)}",
            f"reported: vmload-adpf recorder lost {lost}/{sent}"]


def score(d, gpu="on", drift=False):
    disagree = gpu_disagreements(d, gpu)
    if disagree:
        return [f"VOID: {l}" for l in disagree], 4
    if drift:
        off = slot_disagreements(d, DRIFT_SLOT_US) or kernel_disagreements(d, DRIFT_GUEST_KERNEL)
        if off:
            return [f"VOID: {l}" for l in off], 4
    keep, notes = rounds_kept(d)
    lines = [f"rounds kept {len(keep)} of {len(d['rounds'])} (floor {KEEP_FLOOR})"] + [f"not kept: {n}" for n in notes]
    if len(keep) < KEEP_FLOOR:
        return lines + [f"VOID: kept < {KEEP_FLOOR}"], 4
    lines.append(frac_line("P1", *pooled(keep, ["vmload-noadpf"], "missed_held_labelled", "missed_held"),
                           RECALL_BAR, "at least", MIN_HELD, "VM-load missed frames held by the load that Android was told of"))
    lines.append(frac_line("P2", *pooled(keep, ["noload-noadpf", "noload-adpf", "vmload-noadpf", "vmload-adpf"],
                                         "clear_labelled", "clear"),
                           FALSE_BAR, "at most", MIN_CLEAR, "load-free frames Android was told were held"))
    lines.append(frac_line("P3", *pooled(keep, ["pcload-noadpf"], "missed_labelled", "missed"),
                           BELOW_BAR, "at most", MIN_MISSED, "PC-load missed frames Android was told were held"))
    r4, p4, up4, dn4 = ratio(keep, "vmload-adpf", "vmload-noadpf")
    ok4 = r4 is not None and r4 <= RATIO_BAR and p4 < P_BAR and dn4 > up4
    lines.append(f"P4 {'HIT' if ok4 else 'MISS'}: VM load, missed_frac with ADPF over without {_r(r4)} "
                 f"(a HIT is at most {RATIO_BAR} with p below {P_BAR} and more down), sign test p={p4:.4f}, "
                 f"{dn4} down / {up4} up")
    r5, p5, up5, dn5 = ratio(keep, "pcload-adpf", "pcload-noadpf")
    recovered = r5 is not None and r5 <= RATIO_BAR and p5 < P_BAR and dn5 > up5
    p5_word = "MISS" if recovered or r5 is None else "HIT"
    p5_none = ", none missed without ADPF" if r5 is None else ""
    lines.append(f"P5 {p5_word}: PC load, missed_frac with ADPF over without {_r(r5)}{p5_none} "
                 f"(a recovery is at most {RATIO_BAR} with p below {P_BAR} and more down), sign test p={p5:.4f}, "
                 f"{dn5} down / {up5} up")
    rc, pc, _, _ = ratio(keep, "noload-adpf", "noload-noadpf")
    lines.append(f"reported: no load, missed_frac with ADPF over without {_r(rc)}, sign test p={pc:.4f}")
    hv, iv = pooled(keep, ["vmload-noadpf"], "delayd_held_ns", "injected_ns")
    lines.append(f"reported: VM load, held time Android was told of, summed over the three deadline threads, over the time "
                 f"the load held every vCPU inside the run {_r(hv / iv if iv else None)}")
    hp, ip = pooled(keep, ["pcload-noadpf"], "delayd_held_ns", "inject_cpu_ns")
    lines.append(f"reported: PC load, held time Android was told of over the load's own CPU time on four CPUs across its whole run "
                 f"{_r(hp / ip if ip else None)}")
    sp, _ = pooled(keep, ["pcload-noadpf"], "guest_steal_ns", "inject_cpu_ns")
    lines.append(f"reported: PC load, the VM's own steal time over the load's own CPU time {_r(sp / ip if ip else None)}")
    g_no = median([r["noload-adpf"]["compute_grant_bw"] for r in keep])
    grant = median([r["pcload-adpf"]["compute_grant_bw"] for r in keep]) / g_no if g_no else None
    lines.append(f"reported: the compute thread's granted bandwidth across the loop, PC load over no load {_r(grant)}")
    torn, sent = pooled(keep, ARMS, "torn_records", "frames_sent")
    lost, _ = pooled(keep, ARMS, "recorder_lost", "frames_sent")
    lines.append(f"reported: all kept runs, torn records {torn} and frames the telemetry recorder lost {lost}, of {sent} frames sent")
    if drift:
        lines += drift_lines(keep)
    if recovered:
        reading = "helps: missed at recovery bar"
    elif grant is not None and grant >= GRANT_GROWTH:
        reading = (f"hides: the granted bandwidth rose to {GRANT_GROWTH} times or more and the missed frames "
                   f"did not fall to the recovery bar")
    else:
        reading = f"neither: grant < {GRANT_GROWTH}x, missed above bar"
    lines.append(f"interpretation: {reading}")
    return lines, 0


def compare(gpu_d, nogpu_d):
    for d, gpu, name in ((gpu_d, "on", "rhizo"), (nogpu_d, "off", "rhizo-nogpu")):
        if gpu_disagreements(d, gpu):
            return [f"no comparison: {name} gpu != {gpu}"], 4
    on, off = rounds_kept(gpu_d)[0], rounds_kept(nogpu_d)[0]
    short = [f"{n} kept {len(k)}" for n, k in (("rhizo", on), ("rhizo-nogpu", off)) if len(k) < KEEP_FLOOR]
    if short:
        return [f"no comparison: {', '.join(short)} < {KEEP_FLOOR}"], 4
    lines = []
    for a in ARMS:
        m_on, m_off = median([r[a]["missed_frac"] for r in on]), median([r[a]["missed_frac"] for r in off])
        lines.append(f"reported: {a}, missed_frac off/on {_r(m_off / m_on if m_on else None)}, kept {len(off)}/{len(on)}")
    return lines, 0


def read(path):
    try:
        d = json.loads(Path(path).read_text())
        assert isinstance(d.get("rounds"), list)
        return d
    except (OSError, ValueError, AssertionError) as e:
        print(f"{path}: {e}", file=sys.stderr)
        return None


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if len(argv) == 3 and argv[0] == "--compare":
        ds = [read(a) for a in argv[1:]]
        if None in ds:
            return 2
        lines, rc = compare(*ds)
        print("\n".join(lines))
        return rc
    gpu, drift = "on", "--drift" in argv
    argv = [a for a in argv if a != "--drift"]
    if len(argv) == 3 and argv[1] == "--gpu" and argv[2] in RENDERER:
        argv, gpu = argv[:1], argv[2]
    if len(argv) != 1 or argv[0].startswith("-"):
        print(USAGE, file=sys.stderr)
        return 2
    d = read(argv[0])
    if d is None:
        return 2
    lines, rc = score(d, gpu, drift)
    print("\n".join(lines))
    return rc


if __name__ == "__main__":
    sys.exit(main())
