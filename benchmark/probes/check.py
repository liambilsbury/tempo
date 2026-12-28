import re
import sys
from pathlib import Path

PER_EVENT_USERSPACE = ("ksym", "usym", "kstack", "ustack", "system", "cat")
_HELPER = re.compile(r"\b(" + "|".join(PER_EVENT_USERSPACE) + r")\b")


def _strip_comments(text):
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    text = re.sub(r"//[^\n]*", "", text)
    return re.sub(r'"(?:\\.|[^"\\])*"', '""', text)


def probe_blocks(text):
    text = _strip_comments(text)
    out, i, n = [], 0, len(text)
    while i < n:
        j = text.find("{", i)
        if j < 0:
            break
        header = text[i:j].strip().splitlines()[-1].strip() if text[i:j].strip() else ""
        depth, k = 0, j
        while k < n:
            if text[k] == "{":
                depth += 1
            elif text[k] == "}":
                depth -= 1
                if depth == 0:
                    break
            k += 1
        out.append((header, text[j + 1:k]))
        i = k + 1
    return out


def lint(text):
    bad = []
    for header, body in probe_blocks(text):
        if header in ("BEGIN", "END") or header.startswith("interval:"):
            continue
        for m in _HELPER.finditer(body):
            bad.append((header, m.group(1)))
    return bad


def coverage(events_text, end_ns):
    last = None
    for line in events_text.splitlines():
        p = line.split()
        if len(p) >= 2 and p[0] == "EV":
            try:
                t = int(p[1])
            except ValueError:
                continue
            last = t if last is None else max(last, t)
    if not end_ns:
        return last, None
    return last, (last is not None and last >= end_ns)


def _covers_and_lost(cov, log_text):
    lost = sum(int(m) for m in re.findall(r"Lost (\d+) events", log_text))
    covers = 0 if lost > 0 else (None if cov is None else int(cov))
    return covers, lost


def _inject_end(meta_text):
    for line in meta_text.splitlines():
        if line.startswith("INJECT end_ns="):
            try:
                return int(line.split("=", 1)[1])
            except ValueError:
                return 0
    return 0


def main(argv):
    if len(argv) == 2 and argv[0] == "--lint":
        bad = lint(Path(argv[1]).read_text())
        for h, f in bad:
            print(f"{argv[1]}: {h} {f}()")
        return 1 if bad else 0
    if len(argv) in (3, 4) and argv[0] == "--coverage":
        ev = Path(argv[1]).read_text(errors="replace") if Path(argv[1]).exists() else ""
        end = _inject_end(Path(argv[2]).read_text()) if Path(argv[2]).exists() else 0
        last, cov = coverage(ev, end)
        print(f"probe_last_ns={last if last is not None else '-'}")
        if len(argv) == 4:
            try:
                log = Path(argv[3]).read_text(errors="replace")
            except OSError:
                print("probe_covers_inject=0")
                print("probe_lost=-")
                print(f"probe_check: no {argv[3]}",
                      file=sys.stderr)
                return 1
            covers, lost = _covers_and_lost(cov, log)
            print(f"probe_covers_inject={'-' if covers is None else covers}")
            print(f"probe_lost={lost}")
        else:
            print(f"probe_covers_inject={'-' if cov is None else int(cov)}")
        return 0
    print("usage: benchmark/probes/check.py --lint FILE | --coverage EVENTS INJECT_META [PROBE_LOG]",
          file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
