#ifndef TEMPO_DEADLINE_MARGIN_H
#define TEMPO_DEADLINE_MARGIN_H

#include <stdint.h>
#include <string.h>

#define MARGIN_SAMPLES_MAX 1000
#define MARGIN_SAMPLES_MIN 100
#define COMPUTE_OUT_RING_SIZE 64

struct margin_samples {
    uint32_t insertion_order[MARGIN_SAMPLES_MAX];
    uint32_t sorted[MARGIN_SAMPLES_MAX];
    long count, head;
    uint64_t compute_out_seq[COMPUTE_OUT_RING_SIZE], compute_out_ns[COMPUTE_OUT_RING_SIZE];
    int compute_out_valid[COMPUTE_OUT_RING_SIZE];
    uint64_t last_seq;
    int have_last;
    long accepted, rejected;
    uint64_t margin_max_ns;
    long frames_measured_margin, frames_fixed_margin;
};

static inline void margin_samples_init(struct margin_samples *samples) {
    memset(samples, 0, sizeof(*samples));
}

static inline long margin_sample_count(const struct margin_samples *samples) {
    return samples->count;
}

static inline void record_compute_out(struct margin_samples *samples, uint64_t seq, uint64_t t_compute_out) {
    int i = (int)(seq % COMPUTE_OUT_RING_SIZE);
    samples->compute_out_seq[i] = seq;
    samples->compute_out_ns[i] = t_compute_out;
    samples->compute_out_valid[i] = 1;
}

static inline void insert_margin_sample(struct margin_samples *samples, uint32_t sample_ns) {
    if (samples->count == MARGIN_SAMPLES_MAX) {
        uint32_t oldest = samples->insertion_order[samples->head];
        long lo = 0, hi = samples->count - 1;
        while (lo < hi) {
            long mid = (lo + hi) / 2;
            if (samples->sorted[mid] < oldest) lo = mid + 1; else hi = mid;
        }
        memmove(&samples->sorted[lo], &samples->sorted[lo + 1], (size_t)(samples->count - lo - 1) * sizeof(uint32_t));
        samples->count--;
    }
    long lo = 0, hi = samples->count;
    while (lo < hi) {
        long mid = (lo + hi) / 2;
        if (samples->sorted[mid] <= sample_ns) lo = mid + 1; else hi = mid;
    }
    memmove(&samples->sorted[lo + 1], &samples->sorted[lo], (size_t)(samples->count - lo) * sizeof(uint32_t));
    samples->sorted[lo] = sample_ns;
    samples->count++;
    samples->insertion_order[samples->head] = sample_ns;
    samples->head = (samples->head + 1) % MARGIN_SAMPLES_MAX;
}

static inline int add_margin_sample(struct margin_samples *samples, uint64_t seq, uint64_t t_actuator, uint64_t period_ns) {
    if (samples->have_last && seq == samples->last_seq)
        return 0;
    int i = (int)(seq % COMPUTE_OUT_RING_SIZE);
    if (!samples->compute_out_valid[i] || samples->compute_out_seq[i] != seq)
        return 0;
    samples->last_seq = seq;
    samples->have_last = 1;
    uint64_t t_compute_out = samples->compute_out_ns[i];
    if (t_actuator < t_compute_out || t_actuator - t_compute_out >= period_ns) {
        samples->rejected++;
        return -1;
    }
    insert_margin_sample(samples, (uint32_t)(t_actuator - t_compute_out));
    samples->accepted++;
    return 1;
}

static inline uint64_t margin_p99_ns(const struct margin_samples *samples) {
    if (samples->count == 0)
        return 0;
    long rank = (99 * samples->count + 99) / 100;
    return samples->sorted[rank - 1];
}

static inline uint64_t measured_margin_ns(const struct margin_samples *samples, uint64_t fixed_margin_ns) {
    if (samples->count < MARGIN_SAMPLES_MIN)
        return fixed_margin_ns;
    uint64_t p99_ns = margin_p99_ns(samples);
    return p99_ns > fixed_margin_ns ? p99_ns : fixed_margin_ns;
}

static inline uint64_t deadline_margin_ns(const struct margin_samples *samples, int use_measured_margin, uint64_t fixed_margin_ns) {
    if (!use_measured_margin || !samples)
        return fixed_margin_ns;
    return measured_margin_ns(samples, fixed_margin_ns);
}

#endif
