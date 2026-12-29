#include "common.h"
const U data[8] = {9u, 0xfffffffeu, 131u, 24u, 0u, 1221u, 303u, 41u};
const U *const middle = &data[3];

U combine(U a, U b) { return a * 7u + b; }
static U difference(U a, U b) { return a - b * 3u; }
Combine const operations[2] = {combine, difference};
U dispatch(Combine fn, U a, U b) { return fn(b, a); }

U add_many(U n, ...) {
    va_list args;
    va_start(args, n);
    U result = n;
    while (n--) result += va_arg(args, U);
    va_end(args);
    return result;
}

U weighted(U count, ...) {
    va_list args;
    va_start(args, count);
    U sum = 0;
    for (U i=0; i<count; ++i) {
        int k = va_arg(args, int);
        double x = va_arg(args, double);
        sum += (U)(int)(k*x);
    }
    va_end(args);
    return sum;
}

Pair adjust(Pair old, U n) {
    old.value += n + old.tag;
    old.delta = (int16_t)((int)(n % 30001u)-15000);
    old.tag ^= (uint8_t)n;
    return old;
}
U descend(U a, U depth) {
    if (!depth) return a;
    return descend(a + depth*depth, depth-1u) + depth;
}
int ascending(const void *a, const void *b) {
    U x = *(const U *)a, y = *(const U *)b;
    return (x > y) - (x < y);
}
void escape(jmp_buf target, U n, volatile U *out) {
    *out += n;
    if (n & 1u) longjmp(target, 1);
    *out += 101;
}
