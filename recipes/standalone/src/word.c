/* Regression for small record promotion. All views are unsigned with no traps. */
#include <stdio.h>
#include <stdint.h>
#include <stdarg.h>
#include <string.h>

typedef union {
    struct { uint8_t a, b, c, d; } bytes;
    struct { uint16_t lo, hi; } halves;
    uint32_t u;
} Word;
typedef struct { unsigned char a, b, c, d; } Bytes;
_Static_assert(sizeof(Word)==4 && sizeof(Bytes)==4, "word size");
static Word alter(Word value) {
    Word ret;
    ret = value;
    ret.halves.hi += 1;
    return ret;
}
static unsigned whole(unsigned x) {
    Word w;
    w.u = x;
    unsigned first = w.bytes.c++;
    w.bytes.a *= 31;
    w.bytes.d ^= 15;
    w.halves.lo += first;
    return w.u;
}
static unsigned spilled(int n, ...) {
    va_list ap;
    va_start(ap,n);
    Word w = va_arg(ap,Word);
    va_end(ap);
    return w.u + (unsigned)n;
}
static void touch(uint8_t *p) { *p ^= 23; }
static Bytes save[2];
int main(void) {
    Word w, tmp, copy;
    Word stack[3];
    Bytes plain;
    volatile Word visible;
    Word addressable;
    for (unsigned i=0; i<=511; ++i) {
        w.u = 0xfeed0123u * i;
        stack[2] = w;
        tmp = alter(w);
        copy = tmp = stack[2];
        w.bytes.b = (w.bytes.d = 45, w.bytes.a+1);
        w.bytes.c = (uint8_t)++w.bytes.a;
        tmp.bytes.b = (i & 1u) ? w.bytes.b : copy.bytes.d;
        visible = tmp;
        addressable = copy;
        touch(&addressable.bytes.a);
        plain.a = 255;
        plain.b = w.bytes.c;
        plain.c = 99;
        plain.d = plain.a++;
        save[i & 1u] = plain;
        plain = save[i & 1u];
        printf("%u %u %u %u %u %u %d %d\n", whole(i), w.u, tmp.u,
               spilled(3, copy), visible.u, addressable.u, plain.a, plain.d);
    }
    Word initialized = { .u = 0x1234u };
    copy = initialized;
    Word *p = &copy;
    printf("%u %u\n", p->u, alter(initialized).u);
    return 0;
}
