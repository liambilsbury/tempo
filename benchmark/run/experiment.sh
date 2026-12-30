#!/usr/bin/env bash
usage() {
    cat <<'EOF2'
usage: benchmark/run/experiment.sh --label NAME [--inject MODE] [--rate-hz N] [--duty PCT] [--rt-prio N]
           [--pin L] [--frames N] [--period-ns N] [--vcpus N] [--slopes N] [--acts N] [--inject-s N]
           [--sched P] [--kernel PATH] [--guest-args S]
env: TEMPO_NO_PROBE TEMPO_NO_EXIT_PROBE TEMPO_CHECK_DEDICATED TEMPO_TRIGGER TEMPO_LEVEL TEMPO_LATE_RANGE
     TEMPO_SETTLE_S TEMPO_SETTLE_LOAD TEMPO_SLOT_US TEMPO_KERNEL TEMPO_GUEST_ARGS TEMPO_RECONSTRUCT
     TEMPO_TIER TEMPO_IMPRECISE TEMPO_BLOCK TEMPO_BLOCK_NS
EOF2
}
set -uo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/../.." || exit
ROOT="$PWD"
. benchmark/probes/pid.sh
. benchmark/host/settings.conf

LABEL="" INJECT=none RATE=2000 DUTY=20 RT_PRIO=0 PIN="$HOST_PINS" FRAMES=5000 PERIOD=1000000
VCPUS=4 SCHED=fifo KERNEL="" GUEST_ARGS="" SLOPES=3200 ACTS=500 INJECT_S=0
NO_PROBE="${TEMPO_NO_PROBE:-0}"
NO_EXIT_PROBE="${TEMPO_NO_EXIT_PROBE:-0}"
KERNEL="${TEMPO_KERNEL:-$KERNEL}"
GUEST_ARGS="${TEMPO_GUEST_ARGS:-$GUEST_ARGS}"
RECONSTRUCT="${TEMPO_RECONSTRUCT:-dense}"
TIER="${TEMPO_TIER:-0}"
IMPRECISE="${TEMPO_IMPRECISE:-off}"
BLOCK="${TEMPO_BLOCK:-16}"
BLOCK_NS="${TEMPO_BLOCK_NS:-0}"
SLOT_US="${TEMPO_SLOT_US:-1000}"
TRIGGER="${TEMPO_TRIGGER:-timer}"

while [ $# -gt 0 ]; do
    case "$1" in
        --label) LABEL="$2"; shift 2;;
        --inject) INJECT="$2"; shift 2;;
        --rate-hz) RATE="$2"; shift 2;;
        --duty) DUTY="$2"; shift 2;;
        --rt-prio) RT_PRIO="$2"; shift 2;;
        --pin) PIN="$2"; shift 2;;
        --frames) FRAMES="$2"; shift 2;;
        --period-ns) PERIOD="$2"; shift 2;;
        --vcpus) VCPUS="$2"; shift 2;;
        --slopes) SLOPES="$2"; shift 2;;
        --acts) ACTS="$2"; shift 2;;
        --inject-s) INJECT_S="$2"; shift 2;;
        --sched) SCHED="$2"; shift 2;;
        --kernel) KERNEL="$2"; shift 2;;
        --guest-args) GUEST_ARGS="$2"; shift 2;;
        -h|--help) usage; exit 0;;
        *) echo "experiment: unknown argument '$1'" >&2; exit 2;;
    esac
done
[ -n "$LABEL" ] || { echo "experiment: no --label" >&2; exit 2; }
LEVEL="${TEMPO_LEVEL:-guest}"
case "$LEVEL" in
    guest) ;;
    host)
        [ -z "$KERNEL" ] || { echo "experiment: refusing -- TEMPO_LEVEL=host with TEMPO_KERNEL" >&2; exit 2; }
        [ -z "$GUEST_ARGS" ] || { echo "experiment: refusing -- TEMPO_LEVEL=host with TEMPO_GUEST_ARGS" >&2; exit 2; }
        [ "$TRIGGER" = timer ] || { echo "experiment: refusing -- TEMPO_LEVEL=host with TEMPO_TRIGGER=$TRIGGER" >&2; exit 2; }
        NO_EXIT_PROBE=1 ;;
    *) echo "experiment: refusing -- TEMPO_LEVEL='$LEVEL'" >&2; exit 2;;
esac
LATE_RANGE="${TEMPO_LATE_RANGE:-}"
if [ -n "$LATE_RANGE" ]; then
    [[ "$LATE_RANGE" =~ ^([0-9]+)-([0-9]+)$ ]] && [ "${BASH_REMATCH[1]}" -lt "${BASH_REMATCH[2]}" ] \
        || { echo "experiment: refusing -- TEMPO_LATE_RANGE='$LATE_RANGE'" >&2; exit 2; }
fi

OUT="$ROOT/results/experiments/$LABEL"
RUN_S=$(( FRAMES * PERIOD / 1000000000 + 1 ))
[ "$RUN_S" -lt 2 ] && RUN_S=2
[ "$INJECT_S" -gt 0 ] && RUN_S="$INJECT_S"
CPU_TIMES="$OUT/.off_pin-before.json"
QEMU_PID="" IRQ_TRIGGER_PID="" EXIT_PROBE_ON=0
WATCH=(--watch qemu) SUDO_WATCH=()
[ "$LEVEL" = host ] && WATCH=(--watch pipeline) SUDO_WATCH=(--watch pipeline)

host_state() { python3 benchmark/host/host_state.py "$@" 2>/dev/null; }

check_host() {
    local settle=""
    if [ "${TEMPO_SETTLE_S:-0}" -gt 0 ]; then
        settle="$(host_state wait-for-load "$TEMPO_SETTLE_S" ${TEMPO_SETTLE_LOAD:+"$TEMPO_SETTLE_LOAD"})"
    fi
    host_state start-state > "$OUT/host.meta"
    [ -n "$settle" ] && echo "$settle" >> "$OUT/host.meta"
    if [ "${TEMPO_CHECK_DEDICATED:-0}" = 1 ]; then
        host_state pinned-idle "$PIN" >> "$OUT/host.meta"
    fi
}

build_programs() {
    make -s >/dev/null || { echo "experiment: build failed" >&2; exit 2; }
    bash tools/build/make_image.sh >/dev/null || exit 2
}

start_ipi_probe() {
    BPFTRACE_BIN="$(command -v bpftrace || echo /usr/bin/bpftrace)"
    IPIPROBE_CMD="$BPFTRACE_BIN benchmark/probes/ipi_origin.bt -o $OUT/l1-events.txt"
    IPIPROBE_RE="$(exact_re "$IPIPROBE_CMD")"
    IPIPROBE_PIDFILE="$OUT/.ipiprobe.pid"
    LEFTOVER="$(pgrep -f 'bpftrace benchmark/probes/ipi_origin.bt' | wc -l)"
    echo "leftover_ipi_probes=$LEFTOVER" > "$OUT/probe.meta.pre"
    [ "$LEFTOVER" -gt 0 ] && echo "experiment: WARNING leftover_ipi_probes=$LEFTOVER" >&2
    if [ "$NO_PROBE" = 1 ]; then
        : > "$OUT/l1-events.txt"
    else
        # shellcheck disable=SC2024
        sudo "$BPFTRACE_BIN" benchmark/probes/ipi_origin.bt -o "$OUT/l1-events.txt" >"$OUT/l1-probe.log" 2>&1 &
        PROBE_WAIT=0
        while [ ! -s "$OUT/l1-events.txt" ] && [ "$PROBE_WAIT" -lt 30 ]; do
            sleep 1; PROBE_WAIT=$((PROBE_WAIT+1))
        done
        [ -s "$OUT/l1-events.txt" ] || echo "experiment: WARNING probe empty" >&2
        record_exact_pid "$IPIPROBE_RE" "$IPIPROBE_PIDFILE" || \
            echo "experiment: WARNING ipi probe matches=$(count_matching "$IPIPROBE_RE")" >&2
    fi
}

abort_loop() {
    kill "$LOOP_PID" 2>/dev/null
    wait "$LOOP_PID" 2>/dev/null
    if [ "$NO_PROBE" != 1 ]; then
        stop_exact "$IPIPROBE_PIDFILE" "$IPIPROBE_RE" 2>>"$OUT/probe-stop.log" || \
            echo "experiment: WARNING ipi probe not stopped" >&2
    fi
    rm -f "$IPIPROBE_PIDFILE"
    exit 4
}

start_host_loop() {
    bash benchmark/run/l0.sh --label "$LABEL" --frames "$FRAMES" --period-ns "$PERIOD" \
          --sched "$SCHED" --pin "$PIN" --outdir "$OUT/l2" \
          --slopes "$SLOPES" --acts "$ACTS" \
          --reconstruct "$RECONSTRUCT" --tier "$TIER" --imprecise "$IMPRECISE" --block "$BLOCK" --block-ns "$BLOCK_NS" \
          >"$OUT/l0-run.log" 2>&1 &
    LOOP_PID=$!
    READY=0
    for i in $(seq 1 600); do
        [ -e "$OUT/l2/ready" ] && { READY=1; break; }
        kill -0 "$LOOP_PID" 2>/dev/null || break
        sleep 0.05
    done
    echo "experiment: ready=$READY $(echo "$i" | awk '{print $1/20}')s"
    if [ "$READY" != 1 ]; then
        echo "experiment: host loop not ready" >&2
        abort_loop
    fi
}

start_guest() {
    ( bash benchmark/run/l2.sh --label "$LABEL" --frames "$FRAMES" --period-ns "$PERIOD" \
          --vcpus "$VCPUS" --sched "$SCHED" --pin "$PIN" --outdir "$OUT/l2" \
          --slopes "$SLOPES" --acts "$ACTS" \
          --reconstruct "$RECONSTRUCT" --tier "$TIER" --imprecise "$IMPRECISE" --block "$BLOCK" --block-ns "$BLOCK_NS" \
          --trigger "$TRIGGER" \
          ${KERNEL:+--kernel "$KERNEL"} ${GUEST_ARGS:+--guest-args "$GUEST_ARGS"} \
          >"$OUT/l2-run.log" 2>&1 ) &
    LOOP_PID=$!

    BOOTED=0
    for i in $(seq 1 60); do
        if grep -q qemu < <(ps -eo comm); then BOOTED=1; break; fi
        sleep 0.5
    done
    echo "experiment: booted=$BOOTED $(echo "$i" | awk '{print $1/2}')s"

    QEMU_PID=""
    for i in $(seq 1 40); do
        for p in $(pgrep qemu-system-x86 2>/dev/null); do
            if grep -q "tempo\.label=$LABEL\b" < <(tr '\0' ' ' < "/proc/$p/cmdline" 2>/dev/null); then
                QEMU_PID="$p"; break
            fi
        done
        [ -n "$QEMU_PID" ] && break
        sleep 0.25
    done
    echo "experiment: qemu pid=${QEMU_PID:-none}"

    if [ -z "$QEMU_PID" ]; then
        echo "experiment: no guest booted" >&2
        abort_loop
    fi
}

start_irq_trigger() {
    [ "$TRIGGER" = irq ] || return 0
    ./build/irq_trigger --sock "$OUT/l2/irq_trigger.sock" --period-ns "$PERIOD" --duration-s "$RUN_S" \
        --start-delay-s 2 \
        > "$OUT/irq_trigger.meta" 2>&1 &
    IRQ_TRIGGER_PID=$!
}

start_exit_probe() {
    EXIT_PROBE_PIDFILE="$OUT/.exit_probe.pid"
    EXIT_PROBE_CMD="$BPFTRACE_BIN benchmark/probes/vmexit.bt $QEMU_PID -o $OUT/exits.txt"
    EXIT_PROBE_RE="$(exact_re "$EXIT_PROBE_CMD")"
    rm -f "$EXIT_PROBE_PIDFILE"
    if [ "$NO_EXIT_PROBE" = 1 ]; then
        : > "$OUT/exits.txt"
    elif [ -z "$QEMU_PID" ]; then
        echo "experiment: WARNING no qemu pid" >&2
        : > "$OUT/exits.txt"
    else
        # shellcheck disable=SC2024
        sudo "$BPFTRACE_BIN" benchmark/probes/vmexit.bt "$QEMU_PID" -o "$OUT/exits.txt" \
            >"$OUT/exit_probe.log" 2>&1 &
        EXIT_PROBE_ON=1
        EXIT_PROBE_WAIT=0
        while [ ! -s "$OUT/exits.txt" ] && [ "$EXIT_PROBE_WAIT" -lt 30 ]; do sleep 1; EXIT_PROBE_WAIT=$((EXIT_PROBE_WAIT+1)); done
        [ -s "$OUT/exits.txt" ] || echo "experiment: WARNING exit counter empty" >&2
        if ! record_exact_pid "$EXIT_PROBE_RE" "$EXIT_PROBE_PIDFILE"; then
            EXIT_PROBE_PIDS="$(pgrep -f -x "$EXIT_PROBE_RE" 2>/dev/null)"
            echo "experiment: WARNING exit counter pids=${EXIT_PROBE_PIDS:-none}" >&2
        fi
    fi
}

write_loop_times() {
    python3 benchmark/analysis/level0.py snap "$OUT/l2/stages.pid" > "$1" 2>>"$OUT/l0-run.log"
}

run_injector() {
    if [ "$INJECT" != none ]; then
        if [ "$RT_PRIO" -gt 0 ]; then
            # shellcheck disable=SC2024
            sudo ./build/inject --mode "$INJECT" --cpus "$PIN" --duration-s "$RUN_S" \
                --rate-hz "$RATE" --duty "$DUTY" --rt-prio "$RT_PRIO" --slot-us "$SLOT_US" "${SUDO_WATCH[@]}" \
                > "$OUT/inject.meta" 2>&1
        else
            ./build/inject --mode "$INJECT" --cpus "$PIN" --duration-s "$RUN_S" \
                --rate-hz "$RATE" --duty "$DUTY" --slot-us "$SLOT_US" "${WATCH[@]}" \
                > "$OUT/inject.meta" 2>&1
        fi
    else
        ./build/inject --mode none --cpus "$PIN" --duration-s "$RUN_S" "${WATCH[@]}" \
            > "$OUT/inject.meta" 2>&1
    fi
}

write_loop_window() {
    write_loop_times "$OUT/.l0-after"
    python3 benchmark/analysis/level0.py window "$OUT/.l0-before" "$OUT/.l0-after" > "$OUT/l0.meta" 2>>"$OUT/l0-run.log"
    rm -f "$OUT/.l0-before" "$OUT/.l0-after"
}

stop_exit_probe() {
    if [ "$EXIT_PROBE_ON" = 1 ]; then
        if [ -s "$EXIT_PROBE_PIDFILE" ]; then
            if stop_exact "$EXIT_PROBE_PIDFILE" "$EXIT_PROBE_RE" 2>>"$OUT/probe-stop.log"
            then
                sleep 2
                echo "exit_probe=on pid=$QEMU_PID" > "$OUT/exits.meta"
            else
                echo "experiment: WARNING exit counter not stopped" >&2
                echo "exit_probe=lost" > "$OUT/exits.meta"
            fi
        else
            echo "experiment: WARNING exit counter no pid" >&2
            echo "exit_probe=lost" > "$OUT/exits.meta"
        fi
        rm -f "$EXIT_PROBE_PIDFILE"
    else
        echo "exit_probe=off" > "$OUT/exits.meta"
    fi
}

stop_ipi_probe() {
    if [ "$NO_PROBE" = 1 ]; then
        echo "probe=off" > "$OUT/probe.meta"
    else
        if stop_exact "$IPIPROBE_PIDFILE" "$IPIPROBE_RE" 2>>"$OUT/probe-stop.log"; then
            sleep 2
            echo "probe=on" > "$OUT/probe.meta"
        else
            echo "experiment: WARNING ipi probe not stopped" >&2
            echo "probe=lost" > "$OUT/probe.meta"
        fi
        python3 benchmark/probes/check.py --coverage "$OUT/l1-events.txt" "$OUT/inject.meta" "$OUT/l1-probe.log" \
            >> "$OUT/probe.meta" 2>"$OUT/probe_check.err"
        [ -s "$OUT/probe_check.err" ] && echo "experiment: WARNING probe coverage check failed" >&2
        grep -q '^probe_covers_inject=0$' "$OUT/probe.meta" && \
            echo "experiment: WARNING probe_covers_inject=0" >&2
    fi
    cat "$OUT/probe.meta.pre" >> "$OUT/probe.meta"
    rm -f "$OUT/probe.meta.pre" "$IPIPROBE_PIDFILE"
    [ -s "$OUT/probe-stop.log" ] || rm -f "$OUT/probe-stop.log"
}

write_host_end_state() {
    host_state unpinned-busy "$CPU_TIMES" "$PIN" >> "$OUT/host.meta" \
        || echo "off_pin_busy_cpus=- off_pin_why=snapshot_failed" >> "$OUT/host.meta"
    rm -f "$CPU_TIMES"
    host_state end-state >> "$OUT/host.meta" || echo "exclusive_end=" >> "$OUT/host.meta"
}

print_summary() {
    python3 benchmark/analysis/exits/compare.py --outdir "$OUT" --pin "$PIN" --period-ns "$PERIOD" ${LATE_RANGE:+--late-range "$LATE_RANGE"} \
        | tee "$OUT/summary.txt"
    if [ "$EXIT_PROBE_ON" = 1 ]; then
        python3 benchmark/analysis/exits/exits.py --outdir "$OUT" | tee "$OUT/exits-summary.txt"
    fi
}

rm -rf "$OUT"; mkdir -p "$OUT"
check_host
build_programs

echo "experiment: $LABEL  inject=$INJECT pin=$PIN frames=$FRAMES loop=~${RUN_S}s probe=$([ "$NO_PROBE" = 1 ] && echo off || echo on)"
echo "experiment: recon=$RECONSTRUCT tier=$TIER imprecise=$IMPRECISE block=$BLOCK block_ns=$BLOCK_NS slot_us=$SLOT_US"

start_ipi_probe
host_state write-cpu-times "$CPU_TIMES"
if [ "$LEVEL" = host ]; then start_host_loop; else start_guest; fi
start_irq_trigger
start_exit_probe

[ "$LEVEL" = host ] && write_loop_times "$OUT/.l0-before"
[ -n "$LATE_RANGE" ] && host_state clock-offset > "$OUT/clock.meta"
run_injector
[ "$LEVEL" = host ] && write_loop_window

stop_exit_probe
[ -n "$IRQ_TRIGGER_PID" ] && wait "$IRQ_TRIGGER_PID" 2>/dev/null
wait "$LOOP_PID"; LOOP_STATUS=$?
grep -E "watched_cpu_window_ns" "$OUT/inject.meta" | tr "\n" " "; echo
stop_ipi_probe
write_host_end_state

echo "experiment: l2 exit=$LOOP_STATUS"
[ -f "$OUT/l2/telemetry.bin" ] || { echo "experiment: no telemetry" >&2; exit 1; }
print_summary
