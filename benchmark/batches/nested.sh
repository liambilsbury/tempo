#!/usr/bin/env bash
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.." || exit
DRY=0; [ "${1:-}" = "--dry-run" ] && { DRY=1; shift; }
B="${1:-}"
O=results/experiments/earlier-
BATCHES="steal-gap imprecise-computation quality"
[ "$B" = "--list" ] && { echo $BATCHES; exit 0; }
usage() { echo "usage: benchmark/batches/nested.sh [--dry-run] <batch> | --list" >&2; exit 2; }
[[ " $BATCHES " == *" $B "* ]] || usage
RC=0
topo="$(python3 -c "import sys; sys.path.insert(0, '.'); from benchmark import lib; print(lib.host_topology()['topology'])")"
[ "$topo" = nested ] || echo "topology is $topo, expected nested"
P() { echo "+ $*"; if [ "$DRY" = 1 ]; then "$@" --dry-run || RC=1; else "$@" || RC=1; fi; }
S() {
    echo "+ $*"
    local f; f="$(grep -oE '(benchmark|tools)/[a-z_0-9/]*\.py' <<<"$*" | head -1)"
    if [ "$DRY" = 1 ]; then
        [ -f "$f" ] || { echo "no $f" >&2; RC=1; }
    else "$@" || RC=1; fi
}
case "$B" in
steal-gap)
    P python3 benchmark/run/paired.py --repeats 8 --frames 30000 --inject-s 20 \
        --slopes 3200 --acts 500 --pin 8,9,10,11 --out ${O}paired-stealgap.json \
        --condition control:none \
        --condition hog20:cpu-load:20 \
        --condition tlb:tlb:500 \
        --condition tlbq:tlbq:500 \
        --condition wake20k:wake:20000
    S python3 benchmark/analysis/recall/steal_gap.py --paired ${O}paired-stealgap.json --live
    ;;
imprecise-computation)
    P env TEMPO_NO_EXIT_PROBE=1 python3 benchmark/run/paired.py --repeats 16 --frames 20000 --inject-s 12 \
        --slopes 2400 --acts 600 --pin 8,9,10,11 --metric over_deadline_frac \
        --out ${O}paired-imprecise-computation.json \
        --condition fixed-hi:cpu-load:20:TEMPO_RECONSTRUCT=modal,TEMPO_TIER=0,TEMPO_IMPRECISE=off,TEMPO_BLOCK_NS=23136 \
        --condition fixed-hi-probe:cpu-load:20:TEMPO_RECONSTRUCT=modal,TEMPO_TIER=0,TEMPO_IMPRECISE=observe,TEMPO_BLOCK_NS=23136 \
        --condition adaptive:cpu-load:20:TEMPO_RECONSTRUCT=modal,TEMPO_TIER=0,TEMPO_IMPRECISE=enforce,TEMPO_BLOCK_NS=23136 \
        --condition fixed-lo:cpu-load:20:TEMPO_RECONSTRUCT=modal,TEMPO_TIER=3,TEMPO_IMPRECISE=off,TEMPO_BLOCK_NS=23136
    S python3 benchmark/score/nested/quality_shedding.py --paired ${O}paired-imprecise-computation.json
    ;;
quality)
    P python3 benchmark/analysis/quality/quality.py --slopes 2400 --acts 600 --reps 3000
    ;;
esac
[ "$DRY" = 1 ] && { [ "$RC" = 0 ] && echo "plan ok" || echo "plan FAILS" >&2; }
exit "$RC"
