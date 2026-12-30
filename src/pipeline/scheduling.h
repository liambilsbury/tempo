#ifndef TEMPO_SCHEDULING_H
#define TEMPO_SCHEDULING_H

#include <errno.h>
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <unistd.h>

#include "options.h"

struct sched_attr_ {
    uint32_t size, sched_policy;
    uint64_t sched_flags;
    int32_t sched_nice;
    uint32_t sched_priority;
    uint64_t sched_runtime, sched_deadline, sched_period;
};

static int sched_setattr_(pid_t pid, struct sched_attr_ *a, unsigned int flags) {
    return (int)syscall(__NR_sched_setattr, pid, a, flags);
}

static void apply_sched(const struct options *options) {
    if (options->cpu >= 0) {
        cpu_set_t set;
        CPU_ZERO(&set);
        CPU_SET(options->cpu, &set);
        if (sched_setaffinity(0, sizeof(set), &set) != 0)
            die("sched_setaffinity");
    }

    if (strcmp(options->policy, "fifo") == 0) {
        struct sched_param p = {.sched_priority = options->prio};
        if (sched_setscheduler(0, SCHED_FIFO, &p) != 0)
            die("sched_setscheduler(SCHED_FIFO)");
    } else if (strcmp(options->policy, "deadline") == 0) {
        struct sched_attr_ a;
        memset(&a, 0, sizeof(a));
        a.size = sizeof(a);
        a.sched_policy = 6;
        a.sched_runtime = options->runtime_ns ? (uint64_t)options->runtime_ns : (uint64_t)options->period_ns / 2;
        a.sched_deadline = (uint64_t)options->period_ns;
        a.sched_period = (uint64_t)options->period_ns;
        if (sched_setattr_(0, &a, 0) != 0)
            die("sched_setattr(SCHED_DEADLINE)");
    } else if (strcmp(options->policy, "other") != 0) {
        fprintf(stderr, "pipeline: unknown --sched '%s'\n", options->policy);
        exit(2);
    }

    if (mlockall(MCL_CURRENT | MCL_FUTURE) != 0)
        fprintf(stderr, "pipeline: mlockall failed (%s)\n",
                strerror(errno));

    printf("OBS policy=%s\nOBS prio=%d\nOBS cpu=%d\nOBS period_ns=%ld\n",
           options->policy, options->prio, options->cpu, options->period_ns);
    fflush(stdout);
}

#endif
