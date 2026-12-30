#!/usr/bin/env bash
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/../.." || exit
DRY_RUN=0; [ "${1:-}" = "--dry-run" ] && { DRY_RUN=1; shift; }
BATCH="${1:-}"
OUT_PREFIX=results/experiments/earlier-
ACCURACY_CURVE=results/earlier_phase/frozen/quality-frozen.json
BATCHES="steal-gap imprecise-computation quality"
[ "$BATCH" = "--list" ] && { echo $BATCHES; exit 0; }
usage() { echo "usage: benchmark/batches/nested.sh [--dry-run] <batch> | --list" >&2; exit 2; }
[[ " $BATCHES " == *" $BATCH "* ]] || usage
STATUS=0
topology="$(python3 -c "import sys; sys.path.insert(0, '.'); from benchmark import lib; print(lib.host_topology()['topology'])")"
[ "$topology" = nested ] || echo "topology is $topology, expected nested"

run_measurement() {
    echo "+ $*"
    if [ "$DRY_RUN" = 1 ]; then "$@" --dry-run || STATUS=1; else "$@" || STATUS=1; fi
}

run_scorer() {
    echo "+ $*"
    if [ "$DRY_RUN" = 1 ]; then
        local script; script="$(grep -oE '(benchmark|tools)/[a-z_0-9/]*\.py' <<<"$*" | head -1)"
        [ -f "$script" ] || { echo "no $script" >&2; STATUS=1; }
    else "$@" || STATUS=1; fi
}

run_steal_gap() {
    run_measurement python3 benchmark/run/paired.py --repeats 8 --frames 30000 --inject-s 20 \
        --slopes 3200 --acts 500 --pin 8,9,10,11 --out ${OUT_PREFIX}paired-stealgap.json \
        --condition control:none \
        --condition cpu20:cpu-load:20 \
        --condition tlb:tlb:500 \
        --condition tlbq:tlbq:500 \
        --condition wake20k:wake:20000
    run_scorer python3 benchmark/analysis/recall/steal_gap.py --paired ${OUT_PREFIX}paired-stealgap.json
}

run_imprecise_computation() {
    local full=TEMPO_RECONSTRUCT=modal,TEMPO_TIER=0 eighth=TEMPO_RECONSTRUCT=modal,TEMPO_TIER=3
    local block=TEMPO_BLOCK_NS=23136
    [ -f "$ACCURACY_CURVE" ] || run_quality --freeze
    run_measurement env TEMPO_NO_EXIT_PROBE=1 python3 benchmark/run/paired.py --repeats 16 --frames 20000 --inject-s 12 \
        --slopes 2400 --acts 600 --pin 8,9,10,11 --metric over_deadline_frac \
        --out ${OUT_PREFIX}paired-imprecise-computation.json \
        --condition fixed-hi:cpu-load:20:$full,TEMPO_IMPRECISE=off,$block \
        --condition fixed-hi-probe:cpu-load:20:$full,TEMPO_IMPRECISE=observe,$block \
        --condition adaptive:cpu-load:20:$full,TEMPO_IMPRECISE=enforce,$block \
        --condition fixed-lo:cpu-load:20:$eighth,TEMPO_IMPRECISE=off,$block
    run_scorer python3 benchmark/score/nested/quality_shedding.py --paired ${OUT_PREFIX}paired-imprecise-computation.json
}

run_quality() {
    run_measurement python3 benchmark/analysis/quality/quality.py --slopes 2400 --acts 600 --reps 3000 "$@"
}

"run_${BATCH//-/_}"
[ "$DRY_RUN" = 1 ] && { [ "$STATUS" = 0 ] && echo "plan ok" || echo "plan FAILS" >&2; }
exit "$STATUS"
