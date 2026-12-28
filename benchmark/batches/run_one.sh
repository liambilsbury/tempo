#!/usr/bin/env bash
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.." || exit
DRY=0; [ "${1:-}" = "--dry-run" ] && { DRY=1; shift; }
. benchmark/host/settings.conf
case "${1:-}" in
    preview-l2) PINS="$VM_PINS";;
    *) PINS="$HOST_PINS";;
esac
KDIR="${TEMPO_BATCHES_KERNEL_DIR:-build}"
num() { [[ "$2" =~ ^[0-9]+$ ]] || { echo "batches: refusing -- $1='$2' not integer" >&2; exit 2; }; echo "$2"; }
REPEATS="$(num TEMPO_BATCHES_REPEATS "${TEMPO_BATCHES_REPEATS:-16}")" || exit 2
FR="$(num TEMPO_BATCHES_FRAMES "${TEMPO_BATCHES_FRAMES:-6000}")" || exit 2
SETTLE_S="$(num TEMPO_BATCHES_SETTLE_S "${TEMPO_BATCHES_SETTLE_S:-900}")" || exit 2
PFX="${TEMPO_BATCHES_PREFIX:-}"
[[ "$PFX" =~ ^[a-z0-9-]*$ ]] || { echo "batches: refusing -- TEMPO_BATCHES_PREFIX='$PFX'" >&2; exit 2; }
SETTLE="TEMPO_SETTLE_S=$SETTLE_S TEMPO_SETTLE_LOAD=0.3"
need() {
    for k in "$@"; do
        [ -f "$KDIR/$k/vmlinuz" ] && continue
        echo "batches: refusing -- $KDIR/$k/vmlinuz missing" >&2
        [ "$DRY" = 1 ] || exit 3
    done
    if [ "${SKIP_VM_CHECK:-0}" != 1 ] && pgrep -f -- '-name tempo-l1' >/dev/null; then
        echo "batches: refusing -- L1 VM is running" >&2
        [ "$DRY" = 1 ] || exit 3
    fi
    [ "$DRY" = 1 ] && return 0
    sudo -n bpftrace --version >/dev/null 2>&1 || { echo "batches: refusing -- no NOPASSWD sudo for bpftrace" >&2; exit 3; }
    sudo -n -l "$PWD/build/inject" >/dev/null 2>&1 || { echo "batches: refusing -- no NOPASSWD sudo for $PWD/build/inject" >&2; exit 3; }
}
want_topology() {
    [ "$DRY" = 1 ] && return 0
    t="$(python3 -c "import sys; sys.path.insert(0, '.'); from benchmark import lib; print(lib.host_topology()['topology'])")"
    [ "$t" = "$1" ] || { echo "batches: refusing -- topology=$t != $1" >&2; exit 3; }
}
run() { echo "+ $*"; [ "$DRY" = 1 ] || bash -c "$*"; }
case "${1:-}" in
  preview-l0|preview-l1|preview-l2)
    LV="${1#preview-}"
    case "$LV" in
        l0) need; want_topology single-level;;
        l1) need kernel-nonrt kernel-rt; want_topology single-level;;
        l2) SKIP_VM_CHECK=1; need kernel-nonrt; want_topology nested;;
    esac
    PV="python3 benchmark/batches/preview.py"
    N="$($PV name "$LV")"
    PR="$(num TEMPO_BATCHES_REPEATS "${TEMPO_BATCHES_REPEATS:-$($PV repeats)}")" || exit 2
    PF="$(num TEMPO_BATCHES_FRAMES "${TEMPO_BATCHES_FRAMES:-$($PV frames)}")" || exit 2
    PI="$(num TEMPO_BATCHES_INJECT_S "${TEMPO_BATCHES_INJECT_S:-$($PV inject-s)}")" || exit 2
    PS=""; [ -n "${TEMPO_BATCHES_STOP_AFTER_S:-}" ] && { PS=" --stop-after-s $(num TEMPO_BATCHES_STOP_AFTER_S "$TEMPO_BATCHES_STOP_AFTER_S")" || exit 2; }
    C=""; while read -r c; do C+=" --condition $c"; done < <($PV conditions "$LV" --kernel-dir "$KDIR" --prefix "$PFX")
    run "TEMPO_NO_EXIT_PROBE=1 $SETTLE python3 benchmark/run/paired.py --repeats $PR --frames $PF --inject-s $PI --slopes 2400 --acts 600 --pin $PINS$PS --metric over_deadline_frac --out results/experiments/${PFX}$N.json$C"
    ;;
  rhizo|rhizo-nogpu|rhizo-drift|rhizo-drift-nogpu|rhizo-headroom)
    want_topology single-level
    RT="${RHIZO_TREE:-}"
    if [ -z "$RT" ]; then
        echo "batches: refusing -- RHIZO_TREE unset" >&2
        [ "$DRY" = 1 ] || exit 3
        RT="<RHIZO_TREE>"
    fi
    case "$1" in
        rhizo) H="${PFX}rhizo" GPU=on OUTN=rhizo E="";;
        rhizo-nogpu) H="${PFX}nogpu-rhizo" GPU=off OUTN=rhizo-nogpu E="";;
        rhizo-drift) H="${PFX}drift-rhizo" GPU=on OUTN=rhizo-drift E=",TEMPO_RHIZO_SLOT_US=97000,TEMPO_RHIZO_TELEMETRY_ADPF=on,TEMPO_RHIZO_CPU_COUNTERS=on";;
        rhizo-drift-nogpu) H="${PFX}drift-nogpu-rhizo" GPU=off OUTN=rhizo-drift-nogpu E=",TEMPO_RHIZO_SLOT_US=97000,TEMPO_RHIZO_TELEMETRY_ADPF=on,TEMPO_RHIZO_CPU_COUNTERS=on";;
        rhizo-headroom) H="${PFX}headroom-rhizo" GPU=on OUTN=rhizo-headroom E=",TEMPO_RHIZO_SLOT_US=97000,TEMPO_RHIZO_CPU_COUNTERS=on,TEMPO_RHIZO_HEADROOM=on";;
    esac
    if [ "$1" = rhizo-headroom ]; then
        HR=on
        C="--condition $H-noload:none:0:TEMPO_RHIZO_ADPF=off$E --condition $H-vmload:cpu-load:30:TEMPO_RHIZO_LEVEL=vm,TEMPO_RHIZO_ADPF=off$E"
        C+=" --condition $H-pcload:cpu-load:30:TEMPO_RHIZO_LEVEL=pc,TEMPO_RHIZO_ADPF=off$E"
    else
        HR=off
        C="--condition $H-noload-noadpf:none:0:TEMPO_RHIZO_ADPF=off$E --condition $H-noload-adpf:none:0:TEMPO_RHIZO_ADPF=on$E"
        C+=" --condition $H-vmload-noadpf:cpu-load:30:TEMPO_RHIZO_LEVEL=vm,TEMPO_RHIZO_ADPF=off$E --condition $H-vmload-adpf:cpu-load:30:TEMPO_RHIZO_LEVEL=vm,TEMPO_RHIZO_ADPF=on$E"
        C+=" --condition $H-pcload-noadpf:cpu-load:30:TEMPO_RHIZO_LEVEL=pc,TEMPO_RHIZO_ADPF=off$E --condition $H-pcload-adpf:cpu-load:30:TEMPO_RHIZO_LEVEL=pc,TEMPO_RHIZO_ADPF=on$E"
    fi
    GK=stock; [[ "$1" == rhizo-drift* || "$1" == rhizo-headroom ]] && GK=steal
    run "bash benchmark/run/rhizo/batch.sh --rhizo $RT --gpu $GPU$([ "$HR" = on ] && echo " --headroom on")$([ "$GK" = steal ] && echo " --guest-kernel steal") -- python3 benchmark/run/paired.py --runner benchmark/run/rhizo/run.sh --repeats $REPEATS --frames $FR --period-ns 10000000 --slopes 1600 --acts 400 --pin $RHIZO_VCPU_CPUS --metric missed_frac --out results/experiments/${PFX}${OUTN}.json $C"
    ;;
  *) echo "usage: benchmark/batches/run_one.sh [--dry-run] rhizo|rhizo-nogpu|rhizo-drift|rhizo-drift-nogpu|rhizo-headroom|preview-l0|preview-l1|preview-l2" >&2; exit 2;;
esac
