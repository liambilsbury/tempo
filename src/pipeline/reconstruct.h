#ifndef TEMPO_RECONSTRUCT_H
#define TEMPO_RECONSTRUCT_H

#include <math.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>

#include "frame.h"

#define RECONSTRUCT_TIERS 4
#define RECONSTRUCT_ALPHA_DEFAULT 1.0

static inline uint32_t reconstruct_hash(uint32_t tag, uint32_t i, uint32_t j) {
    uint32_t x = tag * 0x9E3779B1u + i * 0x85EBCA77u + j * 0xC2B2AE3Du + 0x27D4EB2Fu;
    x ^= x >> 16;
    x *= 0x7FEB352Du;
    x ^= x >> 15;
    x *= 0x846CA68Bu;
    x ^= x >> 16;
    return x;
}

static inline double reconstruct_val(uint32_t tag, uint32_t i, uint32_t j) {
    return (double)reconstruct_hash(tag, i, j) * (2.0 / 4294967296.0) - 1.0;
}

#define RECONSTRUCT_TAG_V 1u
#define RECONSTRUCT_TAG_U 2u

struct reconstruct {
    long slopes, acts, modes;
    double alpha;
    float *vt;
    float *u;
    float *s;
};

static inline long reconstruct_auto_modes(long slopes, long acts) {
    long m = (acts * slopes) / (slopes + acts);
    if (m < RECONSTRUCT_TIERS) m = RECONSTRUCT_TIERS;
    return m;
}

static inline long reconstruct_tier_modes(const struct reconstruct *reconstruct, int tier) {
    long m = reconstruct->modes >> (tier < 0 ? 0 : tier);
    return m < 1 ? 1 : m;
}

static inline long reconstruct_tier_macs(const struct reconstruct *reconstruct, int tier) {
    return reconstruct_tier_modes(reconstruct, tier) * (reconstruct->slopes + reconstruct->acts);
}

static inline int reconstruct_init(struct reconstruct *reconstruct, long slopes, long acts, long modes, double alpha) {
    reconstruct->slopes = slopes;
    reconstruct->acts = acts;
    reconstruct->modes = modes > 0 ? modes : reconstruct_auto_modes(slopes, acts);
    reconstruct->alpha = alpha;

    reconstruct->vt = aligned_alloc(64, (size_t)reconstruct->modes * (size_t)slopes * sizeof(float));
    reconstruct->u = aligned_alloc(64, (size_t)reconstruct->modes * (size_t)acts * sizeof(float));
    reconstruct->s = aligned_alloc(64, ((size_t)reconstruct->modes * sizeof(float) + 63) / 64 * 64);
    if (!reconstruct->vt || !reconstruct->u || !reconstruct->s)
        return -1;

    for (long k = 0; k < reconstruct->modes; k++) {
        for (long i = 0; i < slopes; i++)
            reconstruct->vt[k * slopes + i] = (float)reconstruct_val(RECONSTRUCT_TAG_V, (uint32_t)k, (uint32_t)i);
        for (long a = 0; a < acts; a++)
            reconstruct->u[k * acts + a] = (float)reconstruct_val(RECONSTRUCT_TAG_U, (uint32_t)k, (uint32_t)a);
        reconstruct->s[k] = (float)pow((double)(k + 1), -alpha);
    }
    return 0;
}

static inline void reconstruct_free(struct reconstruct *reconstruct) {
    free(reconstruct->vt); free(reconstruct->u); free(reconstruct->s);
    reconstruct->vt = reconstruct->u = reconstruct->s = NULL;
}

struct reconstruct_budget {
    uint64_t deadline_ns;
    int enforce;
    uint64_t frame_ns;
    long frame_blocks;
    long block;
    uint64_t first_block_ns;
    uint64_t threshold_ns;
    uint64_t gap_sum, gap_max, observed_ns;
    long gap_count, blocks, stopped_frames;
};

static inline long reconstruct_apply_blocks(struct reconstruct *reconstruct, long mode_limit, long block_modes, const float *x,
                                      float *cmd, struct reconstruct_budget *budget) {
    const long slopes = reconstruct->slopes, acts = reconstruct->acts;
    if (block_modes < 1)
        block_modes = mode_limit;

    for (long a = 0; a < acts; a++)
        cmd[a] = 0.0f;

    long done = 0, frame_blocks = 0;
    uint64_t min_block_ns = 0, t_prev = 0, t_start = 0;
    if (budget)
        t_start = t_prev = now_ns();

    while (done < mode_limit) {
        long m = mode_limit - done;
        if (m > block_modes)
            m = block_modes;

        for (long k = done; k < done + m; k++) {
            const float *v_row = reconstruct->vt + k * slopes;
            float sum = 0.0f;
            for (long i = 0; i < slopes; i++)
                sum += v_row[i] * x[i];
            const float coefficient = sum * reconstruct->s[k];
            const float *u_row = reconstruct->u + k * acts;
            for (long a = 0; a < acts; a++)
                cmd[a] += coefficient * u_row[a];
        }
        done += m;

        if (!budget)
            continue;

        const uint64_t t = now_ns();
        const uint64_t block_ns = t - t_prev;
        t_prev = t;
        budget->blocks++;
        frame_blocks++;

        if (m == block_modes) {
            const uint64_t ref = min_block_ns ? min_block_ns : budget->first_block_ns;
            if (block_ns > ref + budget->threshold_ns) {
                const uint64_t gap_ns = block_ns - ref;
                budget->gap_sum += gap_ns;
                budget->gap_count++;
                if (gap_ns > budget->gap_max)
                    budget->gap_max = gap_ns;
            }
            if (!min_block_ns || block_ns < min_block_ns)
                min_block_ns = block_ns;
        }

        if (budget->enforce && done < mode_limit) {
            const uint64_t next = min_block_ns ? min_block_ns : budget->first_block_ns;
            if (t + next > budget->deadline_ns) {
                budget->stopped_frames++;
                break;
            }
        }
    }
    if (budget) {
        budget->observed_ns += t_prev - t_start;
        budget->frame_ns = t_prev - t_start;
        budget->frame_blocks = frame_blocks;
    }
    return done;
}

static inline void reconstruct_apply(struct reconstruct *reconstruct, int tier, long block_modes, const float *x, float *cmd) {
    reconstruct_apply_blocks(reconstruct, reconstruct_tier_modes(reconstruct, tier), block_modes, x, cmd, NULL);
}

static inline void reconstruct_stimulus(float *payload, long n, uint64_t seq) {
    for (long i = 0; i < n; i++)
        payload[i] = (float)((seq + (uint64_t)i) % 1024u) * 0.001f;
}

#define RECONSTRUCT_STIM_PERIOD 1024

static inline double reconstruct_tier_relerr(struct reconstruct *reconstruct, int tier, long nstim, long block_modes,
                                       float *x, float *ref, float *got) {
    double num = 0.0, den = 0.0;
    for (long f = 0; f < nstim; f++) {
        reconstruct_stimulus(x, reconstruct->slopes, (uint64_t)f);
        reconstruct_apply(reconstruct, 0, block_modes, x, ref);
        reconstruct_apply(reconstruct, tier, block_modes, x, got);
        for (long a = 0; a < reconstruct->acts; a++) {
            double d = (double)got[a] - (double)ref[a];
            num += d * d;
            den += (double)ref[a] * (double)ref[a];
        }
    }
    return den > 0.0 ? sqrt(num / den) : 0.0;
}

static inline void reconstruct_relerr_curve(struct reconstruct *reconstruct, long nstim, float *x, float *prefix,
                                      double *num, double *curve) {
    const long slopes = reconstruct->slopes, acts = reconstruct->acts, modes = reconstruct->modes;
    double den = 0.0;

    for (long m = 0; m <= modes; m++)
        num[m] = 0.0;

    for (long f = 0; f < nstim; f++) {
        reconstruct_stimulus(x, slopes, (uint64_t)f);

        for (long k = 0; k < modes; k++) {
            const float *v_row = reconstruct->vt + k * slopes;
            float sum = 0.0f;
            for (long i = 0; i < slopes; i++)
                sum += v_row[i] * x[i];
            const float coefficient = sum * reconstruct->s[k];
            const float *u_row = reconstruct->u + k * acts;
            float *dst = prefix + k * acts;
            const float *src = k ? prefix + (k - 1) * acts : NULL;
            for (long a = 0; a < acts; a++)
                dst[a] = (src ? src[a] : 0.0f) + coefficient * u_row[a];
        }

        const float *full = prefix + (modes - 1) * acts;
        for (long a = 0; a < acts; a++)
            den += (double)full[a] * (double)full[a];
        for (long a = 0; a < acts; a++)
            num[0] += (double)full[a] * (double)full[a];
        for (long m = 1; m < modes; m++) {
            const float *p = prefix + (m - 1) * acts;
            for (long a = 0; a < acts; a++) {
                const double d = (double)p[a] - (double)full[a];
                num[m] += d * d;
            }
        }
    }
    for (long m = 0; m <= modes; m++)
        curve[m] = den > 0.0 ? sqrt(num[m] / den) : 0.0;
    curve[modes] = 0.0;
}

#endif
