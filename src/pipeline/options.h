#ifndef TEMPO_OPTIONS_H
#define TEMPO_OPTIONS_H

#include <errno.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "reconstruct.h"

struct options {
    const char *stage;
    const char *tag;
    const char *out;
    long slopes, acts;
    long period_ns;
    long frames;
    int cpu;
    const char *policy;
    int prio;
    long runtime_ns;
    const char *reconstruct;
    long modes;
    int tier;
    double alpha;
    long stim;
    const char *imprecise;
    long block;
    long block_ns;
    long gap_threshold_ns;
    long reserve_ns;
    int curve;
    const char *trigger;
    const char *irq_dev;
};

static void die(const char *what) {
    fprintf(stderr, "pipeline: %s: %s\n", what, strerror(errno));
    exit(2);
}

static void usage(void) {
    fprintf(stderr,
            "usage: pipeline --stage sensor|compute|actuator|telemetry|detector|quality --tag ID\n"
            "                [--slopes N] [--acts N] [--period-ns N] [--frames N]\n"
            "                [--cpu N] [--sched other|fifo|deadline] [--prio N]\n"
            "                [--runtime-ns N] [--out PATH]\n"
            "                [--reconstruct dense|modal] [--modes N] [--tier N] [--alpha F]\n"
            "                [--stim N] [--imprecise off|observe|enforce|feedback|enforce-rs] [--block N]\n"
            "                [--block-ns N] [--gap-threshold-ns N] [--reserve-ns N]\n"
            "                [--curve] [--trigger timer|irq] [--irq-dev PATH]\n");
    exit(2);
}

static struct options parse_options(int argc, char **argv) {
    struct options options = {
        .stage = NULL, .tag = NULL, .out = "telemetry.bin",
        .slopes = 1600, .acts = 400,
        .period_ns = 1000000, .frames = 10000,
        .cpu = -1, .policy = "other", .prio = 80, .runtime_ns = 0,
        .reconstruct = "dense", .modes = 0, .tier = 0, .alpha = RECONSTRUCT_ALPHA_DEFAULT,
        .stim = RECONSTRUCT_STIM_PERIOD,
        .imprecise = "off", .block = 16, .block_ns = 0, .gap_threshold_ns = 2000, .reserve_ns = 0,
        .curve = 0,
        .trigger = "timer", .irq_dev = NULL,
    };

    for (int i = 1; i < argc; i++) {
        const char *a = argv[i];
        const char *v = (i + 1 < argc) ? argv[i + 1] : NULL;
#define NEED() do { if (!v) usage(); i++; } while (0)
        if (!strcmp(a, "--stage")) { NEED(); options.stage = v; }
        else if (!strcmp(a, "--tag")) { NEED(); options.tag = v; }
        else if (!strcmp(a, "--out")) { NEED(); options.out = v; }
        else if (!strcmp(a, "--slopes")) { NEED(); options.slopes = atol(v); }
        else if (!strcmp(a, "--acts")) { NEED(); options.acts = atol(v); }
        else if (!strcmp(a, "--period-ns")) { NEED(); options.period_ns = atol(v); }
        else if (!strcmp(a, "--frames")) { NEED(); options.frames = atol(v); }
        else if (!strcmp(a, "--cpu")) { NEED(); options.cpu = atoi(v); }
        else if (!strcmp(a, "--sched")) { NEED(); options.policy = v; }
        else if (!strcmp(a, "--prio")) { NEED(); options.prio = atoi(v); }
        else if (!strcmp(a, "--runtime-ns")) { NEED(); options.runtime_ns = atol(v); }
        else if (!strcmp(a, "--reconstruct")) { NEED(); options.reconstruct = v; }
        else if (!strcmp(a, "--modes")) { NEED(); options.modes = atol(v); }
        else if (!strcmp(a, "--tier")) { NEED(); options.tier = atoi(v); }
        else if (!strcmp(a, "--alpha")) { NEED(); options.alpha = atof(v); }
        else if (!strcmp(a, "--stim")) { NEED(); options.stim = atol(v); }
        else if (!strcmp(a, "--imprecise")) { NEED(); options.imprecise = v; }
        else if (!strcmp(a, "--block")) { NEED(); options.block = atol(v); }
        else if (!strcmp(a, "--block-ns")) { NEED(); options.block_ns = atol(v); }
        else if (!strcmp(a, "--gap-threshold-ns")) { NEED(); options.gap_threshold_ns = atol(v); }
        else if (!strcmp(a, "--reserve-ns")) { NEED(); options.reserve_ns = atol(v); }
        else if (!strcmp(a, "--curve")) { options.curve = 1; }
        else if (!strcmp(a, "--trigger")) { NEED(); options.trigger = v; }
        else if (!strcmp(a, "--irq-dev")) { NEED(); options.irq_dev = v; }
        else usage();
#undef NEED
    }
    if (!options.stage || !options.tag) usage();
    if (options.slopes <= 0 || options.acts <= 0 || options.period_ns <= 0 || options.frames <= 0) usage();
    if (strcmp(options.reconstruct, "dense") && strcmp(options.reconstruct, "modal")) {
        fprintf(stderr, "pipeline: unknown --reconstruct '%s'\n", options.reconstruct);
        exit(2);
    }
    if (options.tier < 0 || options.tier >= RECONSTRUCT_TIERS) {
        fprintf(stderr, "pipeline: --tier %d outside 0..%d\n", options.tier, RECONSTRUCT_TIERS - 1);
        exit(2);
    }
    if (options.alpha <= 0.0) {
        fprintf(stderr, "pipeline: --alpha %g <= 0\n", options.alpha);
        exit(2);
    }
    if (options.stim <= 0) {
        fprintf(stderr, "pipeline: --stim %ld <= 0\n", options.stim);
        exit(2);
    }
    if (strcmp(options.imprecise, "off") && strcmp(options.imprecise, "observe") && strcmp(options.imprecise, "enforce")
        && strcmp(options.imprecise, "feedback") && strcmp(options.imprecise, "enforce-rs")) {
        fprintf(stderr, "pipeline: unknown --imprecise '%s'\n", options.imprecise);
        exit(2);
    }
    if (options.block < 1) {
        fprintf(stderr, "pipeline: --block %ld < 1\n", options.block);
        exit(2);
    }
    if (strcmp(options.imprecise, "off") && options.block_ns <= 0) {
        fprintf(stderr, "pipeline: --imprecise %s needs --block-ns\n", options.imprecise);
        exit(2);
    }
    if (strcmp(options.imprecise, "off") && strcmp(options.reconstruct, "modal")) {
        fprintf(stderr, "pipeline: --imprecise %s needs --reconstruct modal\n", options.imprecise);
        exit(2);
    }
    if (strcmp(options.trigger, "timer") && strcmp(options.trigger, "irq")) {
        fprintf(stderr, "pipeline: unknown --trigger '%s'\n", options.trigger);
        exit(2);
    }
    if (!strcmp(options.trigger, "irq") && !options.irq_dev) {
        fprintf(stderr, "pipeline: --trigger irq needs --irq-dev\n");
        exit(2);
    }
    return options;
}

#endif
