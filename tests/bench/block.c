/* Native harness. The linked lz4.c is an unmodified release file. */
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include "lz4.h"

static uint64_t now(void) {
    return clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
}

int main(void) {
    uint32_t n, loops;
    if (fread(&n, 4, 1, stdin) != 1 || fread(&loops, 4, 1, stdin) != 1 ||
        !n || n > 16777216 || !loops) return 2;
    char *data = malloc(n);
    if (!data || fread(data, 1, n, stdin) != n) return 3;
    uint64_t a = now();
    int cap = LZ4_compressBound((int)n);
    char *src = malloc(n), *block = malloc(cap), *out = malloc(n);
    if (!src || !block || !out) return 4;
    uint64_t setup = now()-a;
    memcpy(src, data, n);
    // Two warmups followed by seven timed trials. No cross-TU LTO.
    for (int trial = -2; trial < 7; ++trial) {
        int k = 0, m = 0;
        a = now();
        for (uint32_t j = 0; j < loops; ++j)
            k = LZ4_compress_default(src, block, n, cap);
        uint64_t encode = now()-a;
        if (k <= 0) return 5;
        a = now();
        for (uint32_t j = 0; j < loops; ++j)
            m = LZ4_decompress_safe(block, out, k, n);
        uint64_t decode = now()-a;
        if (m != (int)n || memcmp(data, out, n)) return 6;
        if (trial >= 0)
            printf("%llu %llu %llu %d\n", (unsigned long long)setup,
                   (unsigned long long)encode, (unsigned long long)decode, k);
    }
    free(out); free(block); free(src); free(data);
    return 0;
}
