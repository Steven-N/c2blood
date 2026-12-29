#include "probe.h"
_Static_assert(sizeof(void *) == 4 && sizeof(long) == 4 && sizeof(size_t) == 4, "ILP32");
_Static_assert(sizeof(int) == 4 && sizeof(short) == 2 && CHAR_BIT == 8 && (char)-1 < 0, "scalar model");
_Static_assert(sizeof(long long) == 8 && _Alignof(double) == 8, "wide types");
_Static_assert(_Alignof(Padded) == 4 && sizeof(Padded) == 12, "record padding");
_Static_assert(__builtin_offsetof(Padded, count) == 4, "count offset");
_Static_assert(__BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__, "endianness");
/* A long double field can enforce alignment without any floating-point operation. */
union Aligned { long double storage; unsigned char first; };
struct Envelope { char start; union Aligned item; char end; };
_Static_assert(sizeof(union Aligned) == 16 && _Alignof(union Aligned) == 16, "wasm32 storage");
static uint32_t bias = 8;
static int *const at = &values[2];
static uint32_t (*const other)(uint32_t) = invoke;
static unsigned add(unsigned n, ...) {
    va_list ap; va_start(ap, n);
    unsigned r = 0;
    while(n--) r += va_arg(ap, unsigned);
    va_end(ap);
    return r;
}
uint32_t probe(void) {
    struct Envelope e;
    e.item.first = 43;
    if (sizeof(e) != 48 || (char *)&e.item - (char *)&e != 16 ||
        (char *)&e.end - (char *)&e != 32 || e.item.first != 43) return 7;
    Padded p = { .left = 3, .tag = 1, .count = 42 };
    Storage s = { .word = 0x12345678u };
    unsigned char b[4]; memcpy(b, &s, sizeof b);
    int8_t narrow = -7;
    if (sizeof p != 12 || offsetof(Padded, left) != 8 || b[0] != 0x78) return 1;
    if (values[0] != 13 || at-values != 2 || at[-1] != 6 || bias != 8) return 2;
    if (route(1) != 10 || other(11) != 20 || route != other) return 3;
    if ((unsigned)narrow + 7u || (uint8_t)narrow != 249 || (uint16_t)65535 + 1 != 65536) return 4;
    if (sizeof(void*) != 4 || sizeof(long) != 4 || _Alignof(double) != 8) return 5;
    if (sizeof(wchar_t) != 4 || (char)0xff >= 0) return 6;
    return add(3, p.count, (unsigned)p.left, (unsigned)*at);
}

int scope_bytes(unsigned n) {
    int x = 0;
    { unsigned char a[n]; a[n-1] = 4; x += a[n-1]; }
    { unsigned char b[n]; b[n-1] = 7; x += b[n-1]; }
    return x;
}
