import os
import re
import shutil
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

HOST_CONF = ROOT / "benchmark" / "host" / "settings.conf"


def host_conf(key, path=HOST_CONF):
    for line in Path(path).read_text().splitlines():
        k, eq, v = line.partition("=")
        if eq and k.strip() == key and not k.lstrip().startswith("#"):
            return v.strip()
    raise SystemExit(f"benchmark/host/settings.conf: no {key}= in {path}")


RESULTS = ROOT / "results"


def need_input(path, flag, prog):
    if not (Path(path).exists() or (ROOT / path).exists()):
        raise SystemExit(f"{prog}: {path} not found")


BIN = ROOT / "build" / "pipeline"


def sha(path=ROOT):
    r = subprocess.run(["git", "-C", str(path), "rev-parse", "--short", "HEAD"],
                       capture_output=True, text=True)
    return r.stdout.strip() or "-"


def _read(path, default="-"):
    try:
        return Path(path).read_text().strip()
    except OSError:
        return default


def _cmd(argv, default="-"):
    try:
        r = subprocess.run(argv, capture_output=True, text=True, timeout=15)
        return r.stdout.strip() or default
    except (OSError, subprocess.SubprocessError):
        return default


TOPOLOGY_NESTED = "nested"
TOPOLOGY_SINGLE = "single-level"
TOPOLOGY_UNKNOWN = "unknown"
PUBLISHED_TOPOLOGIES = (TOPOLOGY_NESTED,)


def host_topology(cpuinfo=None, detect_virt=None):
    if cpuinfo is None:
        cpuinfo = _read("/proc/cpuinfo", "")
    flag = 1 if re.search(r"^flags\s*:.*\bhypervisor\b", cpuinfo, re.M) else 0
    if detect_virt is None:
        detect_virt = (_cmd(["systemd-detect-virt", "--vm"], "absent")
                       if shutil.which("systemd-detect-virt") else "absent")
    dv = (detect_virt.split() or ["absent"])[0]
    vm = dv not in ("none", "absent")
    if flag and dv != "none":
        topo, reason = TOPOLOGY_NESTED, f"hypervisor=1 virt={dv}"
    elif not flag and not vm:
        topo, reason = TOPOLOGY_SINGLE, f"hypervisor=0 virt={dv}"
    else:
        topo, reason = TOPOLOGY_UNKNOWN, f"disagree: hypervisor={flag} virt={dv}"
    return {"topology": topo, "hypervisor_flag": flag, "detect_virt": dv, "why": reason}


def experiment_topology(d):
    meta = Path(d) / "host.meta"
    try:
        for line in meta.read_text(errors="replace").splitlines():
            for tok in line.split():
                if tok.startswith("topology="):
                    return tok.partition("=")[2]
    except OSError:
        pass
    return host_topology()["topology"]


def refuse_unpublishable_experiments(exp=None):
    exp = Path(exp or RESULTS / "experiments")
    if not exp.is_dir():
        return
    bad = [d.name for d in sorted(exp.iterdir())
           if d.is_dir() and experiment_topology(d) not in PUBLISHED_TOPOLOGIES]
    if bad:
        raise SystemExit(f"{exp}: {len(bad)} non-nested "
                         f"({', '.join(bad[:6])}{' ...' if len(bad) > 6 else ''})")


LOAD_CEILING = 1.0
DISK_FLOOR_GB = 20


def check_exclusive(idle_required=True):
    facts = {}
    facts["load1"] = os.getloadavg()[0]
    facts["free_gb"] = round(shutil.disk_usage("/").free / 1e9, 1)

    listing = _cmd(["pgrep", "-af", "build/pipeline"], "").splitlines()
    mine = str(os.getpid())
    real = [l for l in listing
            if not any(w in l for w in ("until ", "pgrep", "sleep ")) and not l.startswith(mine)]
    facts["foreign_pipelines"] = len(real)

    reasons = []
    if facts["free_gb"] < DISK_FLOOR_GB:
        reasons.append(f"disk {facts['free_gb']}G<{DISK_FLOOR_GB}G")
    if facts["foreign_pipelines"]:
        reasons.append(f"foreign_pipelines={facts['foreign_pipelines']}")
    if facts["load1"] > LOAD_CEILING:
        reasons.append(f"load {facts['load1']:.2f}>{LOAD_CEILING}")

    facts["exclusive"] = 0 if reasons else 1
    facts["why"] = "; ".join(reasons) if reasons else "idle"
    if not idle_required:
        facts["exclusive"] = 1
    return facts


SETTLE_POLL_S = 5


def settle(timeout_s, target=LOAD_CEILING, _load=os.getloadavg, _sleep=None):
    import time
    _sleep = _sleep or time.sleep
    target = min(target, LOAD_CEILING)
    before = _load()[0]
    waited = 0
    while _load()[0] > target and waited < timeout_s:
        step = min(SETTLE_POLL_S, timeout_s - waited)
        _sleep(step)
        waited += step
    return {"settle_s": waited, "settled": 0 if _load()[0] > target else 1,
            "settle_target": target, "load1_before": round(before, 2)}


DEDICATED_IDLE_FLOOR = 0.95


def _cpu_times(n):
    with open("/proc/stat") as f:
        for line in f:
            if line.startswith(f"cpu{n} "):
                return [int(x) for x in line.split()[1:9]]
    return None


def check_dedicated_idle(pin_csv, seconds=1.0):
    import time
    cores = [int(c) for c in pin_csv.split(",") if c.strip()]
    before = {c: _cpu_times(c) for c in cores}
    time.sleep(seconds)
    after = {c: _cpu_times(c) for c in cores}
    idle_frac = {}
    for c in cores:
        b, a = before.get(c), after.get(c)
        if not b or not a:
            idle_frac[c] = None
            continue
        d = [x - y for x, y in zip(a, b)]
        total = sum(d)
        idle_frac[c] = (d[3] + d[4]) / total if total > 0 else None
    bad = [c for c, f in idle_frac.items() if f is None or f < DEDICATED_IDLE_FLOOR]
    return {
        "cores": cores, "idle_frac": idle_frac, "dedicated": 0 if bad else 1,
        "why": "idle" if not bad else "; ".join(
            f"core{c} idle {idle_frac[c]}" if idle_frac[c] is not None else f"core{c} unreadable"
            for c in bad),
    }


def cpu_snapshot():
    snap = {}
    with open("/proc/stat") as f:
        for line in f:
            head = line.split(" ", 1)[0]
            if head.startswith("cpu") and head[3:].isdigit():
                snap[int(head[3:])] = [int(x) for x in line.split()[1:9]]
    return snap


def off_pin_busy(before, after, pin_csv):
    pin = {int(c) for c in pin_csv.split(",") if c.strip()}
    cores = sorted(c for c in after if c not in pin)
    busy = total = 0
    for c in cores:
        b, a = before.get(c), after.get(c)
        if not b or not a:
            return {"off_pin_busy_cpus": "-", "off_pin_cores": len(cores), "why": f"core{c}_unreadable"}
        d = [x - y for x, y in zip(a, b)]
        t = sum(d)
        total += t
        busy += t - (d[3] + d[4])
    if total <= 0 or not cores:
        return {"off_pin_busy_cpus": "-", "off_pin_cores": len(cores), "why": "no_elapsed_time"}
    per_core_elapsed = total / len(cores)
    return {"off_pin_busy_cpus": round(busy / per_core_elapsed, 3), "off_pin_cores": len(cores),
            "why": "ok"}
