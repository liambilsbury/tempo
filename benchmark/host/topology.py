#!/usr/bin/env python3
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from benchmark import lib  # noqa: E402


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.parse_args()
    t = lib.host_topology()
    print(f"topology={t['topology']} hypervisor_flag={t['hypervisor_flag']} "
          f"detect_virt={t['detect_virt']}")
    print(f"table={lib.table_for(t['topology'])}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
