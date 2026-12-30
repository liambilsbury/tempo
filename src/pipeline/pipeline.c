#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <termios.h>
#include <time.h>
#include <unistd.h>

#include "ImageStreamIO.h"
#include "ImageStruct.h"
#include "deadline_margin.h"
#include "detector.h"
#include "frame.h"
#include "options.h"
#include "quality.h"
#include "reconstruct.h"
#include "scheduling.h"
#include "stream.h"

#ifndef telemetry_frame_written
#define telemetry_frame_written() ((void)0)
#endif

static int open_irq_dev(const char *path) {
    int fd = open(path, O_RDONLY | O_NOCTTY);
    if (fd < 0)
        die("open irq-dev");
    struct termios t;
    if (tcgetattr(fd, &t) != 0)
        die("tcgetattr irq-dev");
    cfmakeraw(&t);
    t.c_cflag |= CLOCAL;
    t.c_cc[VMIN] = 1;
    t.c_cc[VTIME] = 0;
    if (tcsetattr(fd, TCSANOW, &t) != 0)
        die("tcsetattr irq-dev");
    return fd;
}

static int stage_sensor(const struct options *options) {
    IMAGE sensor_stream;
    clear_ready(options, "compute");
    clear_ready(options, "actuator");
    clear_ready(options, "telemetry");
    create_stream(&sensor_stream, options, STREAM_SENSOR, options->slopes);
    apply_sched(options);

    static const char *const consumers[] = {"compute", "actuator", "telemetry"};
    wait_ready(options, consumers, 3);

    int irq_fd = !strcmp(options->trigger, "irq") ? open_irq_dev(options->irq_dev) : -1;

    {
        struct timespec m0, rt, m1;
        clock_gettime(CLOCK_MONOTONIC, &m0);
        clock_gettime(CLOCK_REALTIME, &rt);
        clock_gettime(CLOCK_MONOTONIC, &m1);
        uint64_t a = (uint64_t)m0.tv_sec * 1000000000ull + (uint64_t)m0.tv_nsec;
        uint64_t b = (uint64_t)m1.tv_sec * 1000000000ull + (uint64_t)m1.tv_nsec;
        printf("OBS clock_pair_real_ns=%llu\nOBS clock_pair_mono_ns=%llu\n",
               (unsigned long long)((uint64_t)rt.tv_sec * 1000000000ull + (uint64_t)rt.tv_nsec),
               (unsigned long long)(a + (b - a) / 2));
        fflush(stdout);
    }

    struct timespec next;
    clock_gettime(CLOCK_MONOTONIC, &next);
    next.tv_nsec += options->period_ns;
    while (next.tv_nsec >= 1000000000L) { next.tv_nsec -= 1000000000L; next.tv_sec++; }

    for (long f = 0; f < options->frames; f++) {
        if (irq_fd >= 0) {
            uint8_t b;
            ssize_t n;
            while ((n = read(irq_fd, &b, 1)) < 0 && errno == EINTR)
                ;
            if (n <= 0)
                die("read irq-dev");
        } else {
            while (clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &next, NULL) == EINTR)
                ;
        }

        struct frame_hdr header;
        memset(&header, 0, sizeof(header));
        header.seq = (uint64_t)f;
        header.cpu_sensor = (uint32_t)sched_getcpu();
        reconstruct_stimulus(sensor_stream.array.F + HDR_FLOATS, options->slopes, header.seq);
        header.t_sensor = now_ns();
        header.t_sensor_join = now_ns_join();
        hdr_put(sensor_stream.array.F, &header);
        publish(&sensor_stream);
        ImageStreamIO_sempost(&sensor_stream, -1);

        next.tv_nsec += options->period_ns;
        while (next.tv_nsec >= 1000000000L) { next.tv_nsec -= 1000000000L; next.tv_sec++; }
    }
    printf("DONE frames=%ld\n", options->frames);
    return 0;
}

static long feedback_mode_limit(const struct reconstruct_budget *budget, long mode_limit, uint64_t t_compute_in) {
    uint64_t block_ns = (budget->frame_blocks > 0 && budget->frame_ns > 0)
        ? budget->frame_ns / (uint64_t)budget->frame_blocks : budget->first_block_ns;
    if (block_ns == 0)
        block_ns = budget->first_block_ns;
    long blocks = budget->deadline_ns > t_compute_in
        ? (long)((budget->deadline_ns - t_compute_in) / block_ns) : 0;
    long modes = blocks * budget->block;
    if (modes < budget->block)
        modes = budget->block;
    return modes < mode_limit ? modes : mode_limit;
}

static void print_budget_stats(const struct reconstruct_budget *budget, long shed_frames) {
    printf("OBS det_gap_sum_ns=%llu\nOBS det_gap_count=%ld\nOBS det_gap_max_ns=%llu\n"
           "OBS det_observed_ns=%llu\nOBS det_blocks=%ld\nOBS det_stopped_frames=%ld\n"
           "OBS det_shed_frames=%ld\n",
           (unsigned long long)budget->gap_sum, budget->gap_count, (unsigned long long)budget->gap_max,
           (unsigned long long)budget->observed_ns, budget->blocks, budget->stopped_frames,
           shed_frames);
}

static void print_margin_stats(const struct margin_samples *samples, uint64_t fixed_margin_ns) {
    printf("OBS det_rs_accepted=%ld\nOBS det_rs_rejected=%ld\nOBS det_rs_held=%ld\n"
           "OBS det_rs_frames_learned=%ld\nOBS det_rs_frames_floor=%ld\n"
           "OBS det_rs_reserve_final_ns=%llu\nOBS det_rs_reserve_max_ns=%llu\n",
           samples->accepted, samples->rejected, margin_sample_count(samples),
           samples->frames_measured_margin, samples->frames_fixed_margin,
           (unsigned long long)measured_margin_ns(samples, fixed_margin_ns),
           (unsigned long long)samples->margin_max_ns);
}

static int stage_compute(const struct options *options) {
    IMAGE sensor_stream, compute_stream;
    open_stream(&sensor_stream, options, STREAM_SENSOR, options->slopes);
    create_stream(&compute_stream, options, STREAM_COMPUTE, options->acts);
    apply_sched(options);

    const int modal = strcmp(options->reconstruct, "modal") == 0;
    float *dense_matrix = NULL;
    struct reconstruct reconstruct;
    memset(&reconstruct, 0, sizeof(reconstruct));

    struct reconstruct_budget budget;
    memset(&budget, 0, sizeof(budget));
    const int measure_blocks = strcmp(options->imprecise, "off") != 0;
    const int limit_modes_from_last_frame = strcmp(options->imprecise, "feedback") == 0;
    long shed_frames = 0;
    const int use_measured_margin = strcmp(options->imprecise, "enforce-rs") == 0;
    static struct margin_samples margin_samples;
    IMAGE actuator_stream;
    margin_samples_init(&margin_samples);
    budget.enforce = strcmp(options->imprecise, "enforce") == 0 || use_measured_margin;
    budget.block = options->block;
    budget.first_block_ns = (uint64_t)options->block_ns;
    budget.threshold_ns = (uint64_t)options->gap_threshold_ns;
    const uint64_t fixed_margin_ns = (uint64_t)(options->reserve_ns > 0 ? options->reserve_ns : options->period_ns / 10);

    if (modal) {
        if (reconstruct_init(&reconstruct, options->slopes, options->acts, options->modes, options->alpha) != 0)
            die("reconstruct_init");
        printf("OBS recon=modal\nOBS modes=%ld\nOBS tier=%d\nOBS tier_modes=%ld\n"
               "OBS alpha=%.3f\nOBS macs=%ld\nOBS imprecise=%s\nOBS block=%ld\n"
               "OBS block_ns=%ld\nOBS gap_threshold_ns=%ld\nOBS reserve_ns=%llu\n",
               reconstruct.modes, options->tier, reconstruct_tier_modes(&reconstruct, options->tier), options->alpha,
               reconstruct_tier_macs(&reconstruct, options->tier), options->imprecise, options->block, options->block_ns,
               options->gap_threshold_ns, (unsigned long long)fixed_margin_ns);
    } else {
        dense_matrix = aligned_alloc(64, (size_t)options->acts * (size_t)options->slopes * sizeof(float));
        if (!dense_matrix) die("aligned_alloc");
        for (long i = 0; i < options->acts * options->slopes; i++)
            dense_matrix[i] = (float)(i % 97) * 1e-4f;
        printf("OBS recon=dense\nOBS macs=%ld\n", options->acts * options->slopes);
    }
    fflush(stdout);

    int sem = ImageStreamIO_getsemwaitindex(&sensor_stream, 0);
    ImageStreamIO_semflush(&sensor_stream, sem);
    if (use_measured_margin)
        open_stream(&actuator_stream, options, STREAM_ACTUATOR, 1);
    mark_ready(options, "compute");

    uint64_t last_count = sensor_stream.md->cnt0, spurious = 0, dropped = 0;
    long seen = 0;
    for (;;) {
        int frames_advanced = wait_frame(&sensor_stream, sem, &last_count, &spurious);
        if (frames_advanced < 0) {
            fprintf(stderr, "pipeline: compute stalled %ld/%ld\n",
                    seen, options->frames);
            break;
        }
        dropped += (uint64_t)(frames_advanced - 1);
        seen++;
        uint64_t t_in = now_ns();

        struct frame_hdr header;
        hdr_get(sensor_stream.array.F, &header);
        header.t_compute_in = t_in;
        header.cpu_compute = (uint32_t)sched_getcpu();

        const float *slopes = sensor_stream.array.F + HDR_FLOATS;
        float *cmd = compute_stream.array.F + HDR_FLOATS;
        if (modal) {
            const uint64_t margin_ns = deadline_margin_ns(&margin_samples, use_measured_margin, fixed_margin_ns);
            budget.deadline_ns = header.t_sensor + (uint64_t)options->period_ns - margin_ns;
            if (use_measured_margin) {
                if (margin_ns > fixed_margin_ns)
                    margin_samples.frames_measured_margin++;
                else
                    margin_samples.frames_fixed_margin++;
                if (margin_ns > margin_samples.margin_max_ns)
                    margin_samples.margin_max_ns = margin_ns;
            }

            long mode_limit = reconstruct_tier_modes(&reconstruct, options->tier);

            if (limit_modes_from_last_frame) {
                mode_limit = feedback_mode_limit(&budget, mode_limit, t_in);
                if (mode_limit < reconstruct_tier_modes(&reconstruct, options->tier))
                    shed_frames++;
            }

            header.modes_done = (uint32_t)reconstruct_apply_blocks(
                &reconstruct, mode_limit, options->block, slopes, cmd,
                measure_blocks ? &budget : NULL);
        } else {
            for (long a = 0; a < options->acts; a++) {
                const float *row = dense_matrix + a * options->slopes;
                float acc = 0.0f;
                for (long s = 0; s < options->slopes; s++)
                    acc += row[s] * slopes[s];
                cmd[a] = acc;
            }
        }

        header.t_compute_out = now_ns();
        hdr_put(compute_stream.array.F, &header);
        publish(&compute_stream);
        ImageStreamIO_sempost(&compute_stream, -1);
        if (use_measured_margin) {
            struct frame_hdr actuator_header;
            record_compute_out(&margin_samples, header.seq, header.t_compute_out);
            hdr_get(actuator_stream.array.F, &actuator_header);
            add_margin_sample(&margin_samples, actuator_header.seq, actuator_header.t_actuator,
                              (uint64_t)options->period_ns);
        }
        if (header.seq + 1 >= (uint64_t)options->frames)
            break;
    }
    if (modal && measure_blocks)
        print_budget_stats(&budget, shed_frames);
    if (modal && use_measured_margin)
        print_margin_stats(&margin_samples, fixed_margin_ns);
    printf("OBS spurious_wakes=%llu\nOBS dropped=%llu\nOBS seen=%ld\nDONE frames=%ld\n",
           (unsigned long long)spurious, (unsigned long long)dropped, seen, options->frames);
    if (modal)
        reconstruct_free(&reconstruct);
    free(dense_matrix);
    return 0;
}

static int stage_actuator(const struct options *options) {
    IMAGE compute_stream, actuator_stream;
    open_stream(&compute_stream, options, STREAM_COMPUTE, options->acts);
    create_stream(&actuator_stream, options, STREAM_ACTUATOR, 1);
    apply_sched(options);

    int sem = ImageStreamIO_getsemwaitindex(&compute_stream, 0);
    ImageStreamIO_semflush(&compute_stream, sem);
    mark_ready(options, "actuator");

    uint64_t last_count = compute_stream.md->cnt0, spurious = 0, dropped = 0;
    long seen = 0;
    for (;;) {
        int frames_advanced = wait_frame(&compute_stream, sem, &last_count, &spurious);
        if (frames_advanced < 0) {
            fprintf(stderr, "pipeline: actuator stalled %ld/%ld\n",
                    seen, options->frames);
            break;
        }
        dropped += (uint64_t)(frames_advanced - 1);
        seen++;

        struct frame_hdr header;
        hdr_get(compute_stream.array.F, &header);
        header.cpu_actuator = (uint32_t)sched_getcpu();
        header.t_actuator = now_ns();
        header.t_actuator_join = now_ns_join();

        hdr_put(actuator_stream.array.F, &header);
        publish(&actuator_stream);
        ImageStreamIO_sempost(&actuator_stream, -1);
        if (header.seq + 1 >= (uint64_t)options->frames)
            break;
    }
    printf("OBS spurious_wakes=%llu\nOBS dropped=%llu\nOBS seen=%ld\nDONE frames=%ld\n",
           (unsigned long long)spurious, (unsigned long long)dropped, seen, options->frames);
    return 0;
}

static int stage_telemetry(const struct options *options) {
    IMAGE actuator_stream;
    open_stream(&actuator_stream, options, STREAM_ACTUATOR, 1);
    apply_sched(options);

    FILE *fp = fopen(options->out, "wb");
    if (!fp) die("fopen telemetry");

    int sem = ImageStreamIO_getsemwaitindex(&actuator_stream, 0);
    ImageStreamIO_semflush(&actuator_stream, sem);
    mark_ready(options, "telemetry");

    long got = 0;
    uint64_t last_count = actuator_stream.md->cnt0, spurious = 0, dropped = 0;
    for (;;) {
        int frames_advanced = wait_frame(&actuator_stream, sem, &last_count, &spurious);
        if (frames_advanced < 0) {
            fprintf(stderr, "pipeline: telemetry stalled %ld/%ld\n",
                    got, options->frames);
            break;
        }
        dropped += (uint64_t)(frames_advanced - 1);
        struct frame_hdr header;
        hdr_get(actuator_stream.array.F, &header);
        if (fwrite(&header, sizeof(header), 1, fp) != 1) die("fwrite telemetry");
        telemetry_frame_written();
        got++;
        if (header.seq + 1 >= (uint64_t)options->frames)
            break;
    }
    fclose(fp);
    printf("OBS records=%ld\nOBS spurious_wakes=%llu\nOBS dropped=%llu\nDONE frames=%ld\n",
           got, (unsigned long long)spurious, (unsigned long long)dropped, got);
    return 0;
}

int main(int argc, char **argv) {
    const struct options options = parse_options(argc, argv);

    printf("OBS stage=%s\nOBS tag=%s\nOBS slopes=%ld\nOBS acts=%ld\nOBS frames=%ld\n",
           options.stage, options.tag, options.slopes, options.acts, options.frames);
    fflush(stdout);

    if (!strcmp(options.stage, "sensor")) return stage_sensor(&options);
    if (!strcmp(options.stage, "compute")) return stage_compute(&options);
    if (!strcmp(options.stage, "actuator")) return stage_actuator(&options);
    if (!strcmp(options.stage, "telemetry")) return stage_telemetry(&options);
    if (!strcmp(options.stage, "detector")) return stage_detector(&options);
    if (!strcmp(options.stage, "quality")) return stage_quality(&options);
    usage();
    return 2;
}
