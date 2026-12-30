#ifndef TEMPO_STREAM_H
#define TEMPO_STREAM_H

#include <limits.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

#include "ImageStreamIO.h"
#include "ImageStruct.h"
#include "frame.h"
#include "options.h"

static void stream_name(char *dst, size_t n, const char *tag, const char *which) {
    snprintf(dst, n, "tempo_%s_%s", tag, which);
}

static void create_stream(IMAGE *im, const struct options *options, const char *which, long payload) {
    char name[128];
    uint32_t size[1];
    stream_name(name, sizeof(name), options->tag, which);
    size[0] = (uint32_t)(HDR_FLOATS + payload);
    if (ImageStreamIO_createIm(im, name, 1, size, _DATATYPE_FLOAT, 1, 10, 0) != IMAGESTREAMIO_SUCCESS) {
        fprintf(stderr, "pipeline: create %s failed\n", name);
        exit(2);
    }
    printf("OBS created=%s\n", name);
    fflush(stdout);
}

static void open_stream(IMAGE *im, const struct options *options, const char *which, long expect) {
    char name[128], path[512];
    stream_name(name, sizeof(name), options->tag, which);
    if (ImageStreamIO_filename(path, sizeof(path), name) != IMAGESTREAMIO_SUCCESS) {
        fprintf(stderr, "pipeline: no path for %s\n", name);
        exit(2);
    }

    int ok = 0;
    for (int i = 0; i < 500; i++) {
        struct stat st;
        if (stat(path, &st) == 0 && st.st_size > (off_t)sizeof(IMAGE_METADATA)) {
            char ver[32] = {0};
            FILE *vf = fopen(path, "rb");
            if (vf) {
                size_t got = fread(ver, 1, sizeof(ver) - 1, vf);
                fclose(vf);
                if (got == sizeof(ver) - 1 && ver[0] != '\0') {
                    ok = 1;
                    break;
                }
            }
        }
        usleep(20000);
    }
    if (!ok) {
        fprintf(stderr, "pipeline: %s (%s) absent\n", name, path);
        exit(2);
    }
    int opened = 0;
    for (int i = 0; i < 25; i++) {
        if (ImageStreamIO_openIm(im, name) == IMAGESTREAMIO_SUCCESS && im->md
            && im->md->nelement) {
            opened = 1;
            break;
        }
        usleep(20000);
    }
    if (!opened) {
        fprintf(stderr, "pipeline: open %s failed\n", name);
        exit(2);
    }

    uint64_t want = (uint64_t)(HDR_FLOATS + expect);
    if (im->md->nelement != want) {
        fprintf(stderr,
                "pipeline: %s nelement %llu != %llu\n",
                name, (unsigned long long)im->md->nelement, (unsigned long long)want);
        exit(2);
    }
    if (im->md->datatype != _DATATYPE_FLOAT) {
        fprintf(stderr, "pipeline: %s datatype %d != FLOAT\n",
                name, (int)im->md->datatype);
        exit(2);
    }
    printf("OBS opened=%s\nOBS %s_nelement=%llu\n",
           name, which, (unsigned long long)im->md->nelement);
    fflush(stdout);
}

static void publish(IMAGE *im) {
    ImageStreamIO_UpdateIm(im);
}

static void ready_path(char *dst, size_t n, const struct options *options, const char *stage) {
    char sample[512];
    ImageStreamIO_filename(sample, sizeof(sample), "x");
    char *slash = strrchr(sample, '/');
    if (slash) *slash = '\0'; else strcpy(sample, "/tmp");
    snprintf(dst, n, "%s/tempo_%s_%s.ready", sample, options->tag, stage);
}

static void mark_ready(const struct options *options, const char *stage) {
    char p[640];
    ready_path(p, sizeof(p), options, stage);
    FILE *fp = fopen(p, "w");
    if (!fp) die("mark_ready");
    fclose(fp);
    printf("OBS ready=%s\n", stage);
    fflush(stdout);
}

static void wait_ready(const struct options *options, const char *const *stages, int n) {
    for (int i = 0; i < n; i++) {
        char p[640];
        struct stat st;
        ready_path(p, sizeof(p), options, stages[i]);
        int ok = 0;
        for (int t = 0; t < 1500 && !ok; t++) {
            if (stat(p, &st) == 0) ok = 1;
            else usleep(20000);
        }
        if (!ok) {
            fprintf(stderr, "pipeline: %s not ready (%s)\n", stages[i], p);
            exit(2);
        }
    }
    printf("OBS downstream_ready=1\n");
    fflush(stdout);
}

static void clear_ready(const struct options *options, const char *stage) {
    char p[640];
    ready_path(p, sizeof(p), options, stage);
    unlink(p);
}

#define STALL_SECONDS 5

static int wait_frame(IMAGE *im, int sem, uint64_t *last_count, uint64_t *spurious) {
    for (;;) {
        struct timespec to;
        clock_gettime(CLOCK_REALTIME, &to);
        to.tv_sec += STALL_SECONDS;
        if (ImageStreamIO_semtimedwait(im, sem, &to) != 0)
            return -1;
        uint64_t c = im->md->cnt0;
        if (c != *last_count) {
            uint64_t advance = c - *last_count;
            *last_count = c;
            return (int)(advance > INT32_MAX ? INT32_MAX : advance);
        }
        (*spurious)++;
    }
}

#endif
