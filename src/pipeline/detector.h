#ifndef TEMPO_DETECTOR_H
#define TEMPO_DETECTOR_H

#include <errno.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <time.h>

#include "compare_u64.h"
#include "options.h"
#include "scheduling.h"

static long read_steal(void) {
    FILE *f = fopen("/proc/stat", "r");
    if (!f)
        return -1;
    char buf[512];
    long v = -1;
    if (fgets(buf, sizeof(buf), f)) {
        long u, ni, sy, id, io, irq, sirq, st;
        if (sscanf(buf, "cpu %ld %ld %ld %ld %ld %ld %ld %ld",
                   &u, &ni, &sy, &id, &io, &irq, &sirq, &st) == 8)
            v = st;
    }
    fclose(f);
    return v;
}

static int stage_detector(const struct options *options) {
    apply_sched(options);
    long steal0 = read_steal();

    long n = options->frames;
    uint64_t *late = malloc((size_t)n * sizeof(*late));
    if (!late) die("malloc detector");

    struct timespec next;
    clock_gettime(CLOCK_MONOTONIC, &next);
    uint64_t total_late = 0, worst = 0;
    for (long i = 0; i < n; i++) {
        next.tv_nsec += options->period_ns;
        while (next.tv_nsec >= 1000000000L) { next.tv_nsec -= 1000000000L; next.tv_sec++; }
        while (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &next, NULL) == EINTR)
            ;
        struct timespec now;
        clock_gettime(CLOCK_MONOTONIC, &now);
        uint64_t want = (uint64_t)next.tv_sec * 1000000000ull + (uint64_t)next.tv_nsec;
        uint64_t got = (uint64_t)now.tv_sec * 1000000000ull + (uint64_t)now.tv_nsec;
        uint64_t d = got > want ? got - want : 0;
        late[i] = d;
        total_late += d;
        if (d > worst) worst = d;
    }

    qsort(late, (size_t)n, sizeof(*late), compare_u64);
    long steal1 = read_steal();
    printf("OBS det_samples=%ld\n", n);
    printf("OBS det_p50_ns=%llu\nOBS det_p99_ns=%llu\nOBS det_p999_ns=%llu\nOBS det_max_ns=%llu\n",
           (unsigned long long)late[n / 2],
           (unsigned long long)late[(long)(n * 0.99)],
           (unsigned long long)late[(long)(n * 0.999)],
           (unsigned long long)worst);
    printf("OBS det_sum_late_ns=%llu\n", (unsigned long long)total_late);
    printf("OBS det_steal_ticks=%ld\n", steal1 >= 0 && steal0 >= 0 ? steal1 - steal0 : -1);
    printf("OBS det_window_ns=%llu\n", (unsigned long long)((uint64_t)n * (uint64_t)options->period_ns));
    printf("DONE frames=%ld\n", n);
    free(late);
    return 0;
}

#endif
