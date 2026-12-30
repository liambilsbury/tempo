#!/usr/bin/env python3
import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from benchmark import lib   # noqa: E402


def fields(facts, skip=()):
    return " ".join(f"{k}={v}" for k, v in facts.items() if k not in skip)


def underscored(text):
    return text.replace(" ", "_")


def print_start_state(args):
    exclusive = lib.check_exclusive()
    print(fields(exclusive, skip=("why",)))
    print("why=" + underscored(exclusive["why"]))
    topology = lib.host_topology()
    print(f"topology={topology['topology']} hypervisor_flag={topology['hypervisor_flag']} "
          f"detect_virt={topology['detect_virt']}")
    print("topology_why=" + underscored(topology["why"]))


def print_end_state(args):
    exclusive = lib.check_exclusive()
    print(f"exclusive_end={exclusive['exclusive']}")
    print(f"load1_end={exclusive['load1']} why_end={underscored(exclusive['why'])}")


def wait_for_load(args):
    print(fields(lib.settle(args.timeout_s, args.load)))


def print_pinned_idle(args):
    dedicated = lib.check_dedicated_idle(args.pin)
    print(fields(dedicated, skip=("why", "idle_frac")))
    print("why=" + underscored(dedicated["why"]))


def write_cpu_times(args):
    Path(args.file).write_text(json.dumps(lib.cpu_snapshot()))


def print_unpinned_busy(args):
    before = {int(cpu): times for cpu, times in json.loads(Path(args.file).read_text()).items()}
    busy = lib.off_pin_busy(before, lib.cpu_snapshot(), args.pin)
    print(f"off_pin_busy_cpus={busy['off_pin_busy_cpus']} off_pin_cores={busy['off_pin_cores']} "
          f"off_pin_why={busy['why']}")


def print_clock_offset(args):
    mono_before = time.clock_gettime_ns(time.CLOCK_MONOTONIC)
    real = time.clock_gettime_ns(time.CLOCK_REALTIME)
    mono_after = time.clock_gettime_ns(time.CLOCK_MONOTONIC)
    print(f"host_real_minus_mono_ns={real - (mono_before + (mono_after - mono_before) // 2)}")


def main():
    ap = argparse.ArgumentParser()
    commands = ap.add_subparsers(dest="command", required=True)
    for name, function, arguments in (
            ("start-state", print_start_state, ()),
            ("end-state", print_end_state, ()),
            ("wait-for-load", wait_for_load, (("timeout_s", int), ("load", float))),
            ("pinned-idle", print_pinned_idle, (("pin", str),)),
            ("write-cpu-times", write_cpu_times, (("file", str),)),
            ("unpinned-busy", print_unpinned_busy, (("file", str), ("pin", str))),
            ("clock-offset", print_clock_offset, ())):
        command = commands.add_parser(name)
        command.set_defaults(function=function)
        for argument, kind in arguments:
            command.add_argument(argument, type=kind, **({"nargs": "?", "default": lib.LOAD_CEILING} if argument == "load" else {}))
    args = ap.parse_args()
    args.function(args)
    return 0


if __name__ == "__main__":
    sys.exit(main())
