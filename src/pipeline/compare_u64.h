#ifndef TEMPO_COMPARE_U64_H
#define TEMPO_COMPARE_U64_H

#include <stdint.h>

static int compare_u64(const void *a, const void *b) {
    uint64_t x = *(const uint64_t *)a, y = *(const uint64_t *)b;
    return x < y ? -1 : x > y;
}

#endif
