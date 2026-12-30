#ifndef TEMPO_QUALITY_H
#define TEMPO_QUALITY_H

#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

#include "compare_u64.h"
#include "options.h"
#include "reconstruct.h"

static int stage_quality(const struct options *options) {
    struct reconstruct reconstruct;
    memset(&reconstruct, 0, sizeof(reconstruct));
    if (reconstruct_init(&reconstruct, options->slopes, options->acts, options->modes, options->alpha) != 0)
        die("reconstruct_init");

    float *x = aligned_alloc(64, ((size_t)options->slopes * sizeof(float) + 63) / 64 * 64);
    float *reference = aligned_alloc(64, ((size_t)options->acts * sizeof(float) + 63) / 64 * 64);
    float *got = aligned_alloc(64, ((size_t)options->acts * sizeof(float) + 63) / 64 * 64);
    long reps = options->frames;
    uint64_t *ns = malloc((size_t)reps * sizeof(*ns));
    if (!x || !reference || !got || !ns)
        die("aligned_alloc quality");

    printf("OBS quality_slopes=%ld\nOBS quality_acts=%ld\nOBS quality_modes=%ld\n"
           "OBS quality_alpha=%.6f\nOBS quality_reps=%ld\nOBS quality_stim=%ld\n"
           "OBS quality_dense_macs=%ld\n",
           options->slopes, options->acts, reconstruct.modes, options->alpha, reps, options->stim,
           options->acts * options->slopes);

    {
        const long n = 200000;
        uint64_t sink = 0;
        uint64_t a = now_ns();
        for (long i = 0; i < n; i++)
            sink += now_ns();
        uint64_t b = now_ns();
        double raw = (double)(b - a) / (double)n;

        a = now_ns();
        for (long i = 0; i < n; i++)
            sink += now_ns_join();
        b = now_ns();
        double join = (double)(b - a) / (double)n;

        printf("OBS clock_raw_ns=%.2f\nOBS clock_join_ns=%.2f\nOBS clock_read_ns=%.2f\n"
               "OBS clock_reads=%ld\nOBS clock_sink=%llu\n",
               raw, join, raw, n, (unsigned long long)(sink & 1));
        fflush(stdout);
    }

    double t0_median = 0.0;
    for (int tier = 0; tier < RECONSTRUCT_TIERS; tier++) {
        reconstruct_stimulus(x, options->slopes, 0);
        for (long i = 0; i < reps; i++) {
            uint64_t a = now_ns();
            reconstruct_apply(&reconstruct, tier, options->block, x, got);
            ns[i] = now_ns() - a;
        }
        qsort(ns, (size_t)reps, sizeof(*ns), compare_u64);
        double median = (double)ns[reps / 2];
        if (tier == 0)
            t0_median = median;

        double relerr = reconstruct_tier_relerr(&reconstruct, tier, options->stim, options->block, x, reference, got);

        printf("OBS tier%d_modes=%ld tier%d_macs=%ld tier%d_min_ns=%llu tier%d_p50_ns=%llu "
               "tier%d_p99_ns=%llu tier%d_cost_ratio=%.4f tier%d_relerr=%.6f\n",
               tier, reconstruct_tier_modes(&reconstruct, tier),
               tier, reconstruct_tier_macs(&reconstruct, tier),
               tier, (unsigned long long)ns[0],
               tier, (unsigned long long)ns[reps / 2],
               tier, (unsigned long long)ns[(long)(reps * 0.99)],
               tier, t0_median > 0.0 ? median / t0_median : 0.0,
               tier, relerr);
        fflush(stdout);
    }

    if (options->curve) {
        float *prefix = malloc((size_t)reconstruct.modes * (size_t)options->acts * sizeof(float));
        double *num = malloc((size_t)(reconstruct.modes + 1) * sizeof(double));
        double *curve = malloc((size_t)(reconstruct.modes + 1) * sizeof(double));
        if (!prefix || !num || !curve)
            die("malloc curve");
        reconstruct_relerr_curve(&reconstruct, options->stim, x, prefix, num, curve);
        for (long m = 0; m <= reconstruct.modes; m++)
            printf("CURVE %ld %.9f\n", m, curve[m]);
        free(curve); free(num); free(prefix);
    }

    printf("DONE frames=%ld\n", reps);
    free(ns); free(got); free(reference); free(x);
    reconstruct_free(&reconstruct);
    return 0;
}

#endif
