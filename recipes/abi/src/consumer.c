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

enum __attribute__((packed)) Tiny { LOW = 1, HIGH = 255 };
enum __attribute__((packed)) Small { MINUS = -300, PLUS = 127 };
enum Wide { BIG = 0x100000000ULL, BIGGER };
enum Mix { BELOW = -1, ABOVE = 0xffffffffU };
enum Fixed : unsigned short { FLAG = 33 };
struct Enums { enum Tiny a; enum Small b; enum Wide c; enum Mix d; enum Fixed e; };
_Static_assert(sizeof(struct Enums) == 32 && sizeof(enum Tiny) == 1 && sizeof(enum Small) == 2, "packed enum");
_Static_assert(sizeof(enum Wide) == 8 && sizeof(enum Mix) == 8 && sizeof(enum Fixed) == 2, "wide enum");
int enum_layout(void) {
    struct Enums t = { HIGH, MINUS, BIGGER, BELOW, FLAG };
    if (sizeof t != 32 || sizeof t.a != 1 || sizeof t.b != 2) return 1;
    if (sizeof t.c != 8 || sizeof t.d != 8 || sizeof t.e != 2) return 2;
    if (t.a != 255 || t.b != -300 || t.c != 4294967297ULL || t.d != -1 || t.e != 33) return 3;
    t.d = ABOVE;
    return t.d != 4294967295LL;
}

#include <stdlib.h>
#include <stdio.h>
#include <wchar.h>
#include <math.h>
#include <fenv.h>
#include <stdalign.h>
#include <setjmp.h>
#include <errno.h>

struct Cell;
extern struct Cell *first_cell(void);
extern int cell_value(struct Cell *);
int opaque_cell(void) { return cell_value(first_cell()); }

extern inline int shared_inline_fn(int x);

static int check_if_label_jump(int x) {
    if (x)
        L: x += 10;
    else
        goto L;
    return x;
}

static int check_vla_with_goto(int n) {
    int sum = 0;
    if (n < 0) goto done;
    {
        int buf[n];
        for (int i = 0; i < n; i++) buf[i] = i + 1;
        for (int i = 0; i < n; i++) sum += buf[i];
    }
done:
    return sum;
}

static long long check_const_div_guard(long long x, int f) {
    if (f) return x + (LLONG_MIN / -1);
    return x + 1;
}

static volatile int vol_cell = 7;

static int opt_fn0(void) { return 7; }
static int opt_fn1(int a) { return a * 3; }
static int opt_fn6(int a, int b, int c, int d, int e, int f) { return a + b*2 + c*3 + d*4 + e*5 + f*6; }
static int opt_fn7(int a, int b, int c, int d, int e, int f, int g) { return a + b*2 + c*3 + d*4 + e*5 + f*6 + g*7; }
static void opt_write_u32(unsigned int *out, unsigned int v) { *out = v; }

static int check_opt_regressions(void) {
    /* Scalar type-pun rvalue reads (register-promoted) & lvalue writes (memory-backed) */
    uint64_t u64v = 0x8000000000000005ULL;
    int64_t s64v = *(int64_t *)&u64v;
    if (s64v != (int64_t)0x8000000000000005ULL) return 29;
    uint32_t fbits = 0x3fc00000u;
    float fv = *(float *)&fbits;
    if (fv != 1.5f) return 30;
    float lw = 0.0f;
    *(uint32_t *)&lw = 0x40200000u;
    if (lw != 2.5f) return 31;
    /* Big-endian + and | byte-order reconstruction */
    unsigned char be[8] = { 0x01, 0x23, 0x45, 0x67, 0x89, 0xab, 0xcd, 0xef };
    uint64_t be64 = ((uint64_t)be[0] << 56) + ((uint64_t)be[1] << 48) + ((uint64_t)be[2] << 40) +
                    ((uint64_t)be[3] << 32) + ((uint64_t)be[4] << 24) + ((uint64_t)be[5] << 16) +
                    ((uint64_t)be[6] << 8) + be[7];
    uint32_t be32 = ((uint32_t)be[0] << 24) + ((uint32_t)be[1] << 16) + ((uint32_t)be[2] << 8) + be[3];
    uint16_t be16 = (uint16_t)(((unsigned)be[0] << 8) + be[1]);
    if (be64 != 0x0123456789abcdefULL || be32 != 0x01234567u || be16 != 0x0123u) return 32;
    /* Non-capturing cast scalar pointer argument (same-type register-promoted and cross-type fallback) */
    uint32_t uv = 0;
    opt_write_u32((unsigned int *)&uv, 0x12345678U);
    int32_t sv = 0;
    opt_write_u32((unsigned int *)&sv, 0xfffffffeU);
    if (uv != 0x12345678U || sv != -2) return 33;
    /* Indirect call fast path (0, 1, 6 args) and wide fallback (7 args) */
    int (*volatile p0)(void) = opt_fn0;
    int (*volatile p1)(int) = opt_fn1;
    int (*volatile p6)(int, int, int, int, int, int) = opt_fn6;
    int (*volatile p7)(int, int, int, int, int, int, int) = opt_fn7;
    if (p0() != 7 || p1(5) != 15 || p6(1, 2, 3, 4, 5, 6) != 91 || p7(1, 2, 3, 4, 5, 6, 7) != 140) return 34;
    /* Constant-size memcpy / memset across 1..128 bytes */
    unsigned char src[128], dst[128];
    for (int i = 0; i < 128; i++) src[i] = (unsigned char)(i * 7 + 3);
    memset(dst, 0xaa, 128);
    if (dst[0] != 0xaa || dst[127] != 0xaa) return 35;
    memset(dst, 0x55, 24);
    if (dst[0] != 0x55 || dst[23] != 0x55 || dst[24] != 0xaa) return 36;
    memcpy(dst, src, 48);
    for (int i = 0; i < 48; i++) if (dst[i] != src[i]) return 37;
    if (dst[48] != 0xaa) return 38;
    /* Packed 9-byte wide bitfields (span == 9: shift=3, width=64 and signed shift=5, width=60) */
    struct __attribute__((packed)) WideBF {
        unsigned char a : 3;
        unsigned long long b : 64;
    };
    struct __attribute__((packed)) WideBFGuard {
        struct WideBF w;
        unsigned char guard[4];
    };
    if (sizeof(struct WideBF) != 9) return 39;
    struct WideBFGuard wg;
    memset(&wg, 0xA5, sizeof(wg));
    wg.w.a = 5u;
    wg.w.b = 0xfedcba9876543211ULL;
    (void)vol_cell;
    if (wg.w.a != 5u || wg.w.b != 0xfedcba9876543211ULL) return 40;
    wg.w.a = 7u;
    wg.w.b = 0x8000000000000001ULL;
    if (wg.w.a != 7u || wg.w.b != 0x8000000000000001ULL) return 41;
    for (int i = 0; i < 4; i++) if (wg.guard[i] != 0xA5) return 42;
    /* Hoisted-loop 9-byte packed bitfield reads/writes (unsigned m_bits & signed m_bits_signed) */
    struct WideBF wa[4];
    memset(wa, 0x3C, sizeof(wa));
    for (int i = 0; i < 4; i++) {
        wa[i].a = (unsigned char)(i + 1);
        wa[i].b = 0xfedcba9876543211ULL ^ ((unsigned long long)i * 0x1111111111111111ULL);
    }
    for (int i = 0; i < 4; i++) {
        unsigned long long expect = 0xfedcba9876543211ULL ^ ((unsigned long long)i * 0x1111111111111111ULL);
        if (wa[i].a != (unsigned char)(i + 1) || wa[i].b != expect) return 43;
    }
    struct __attribute__((packed)) WideBFSigned {
        unsigned char tag : 5;
        long long sval : 60;
    };
    if (sizeof(struct WideBFSigned) != 9) return 44;
    struct WideBFSigned ws[4];
    memset(ws, 0x5A, sizeof(ws));
    for (int i = 0; i < 4; i++) {
        ws[i].tag = (unsigned char)(17 + i);
        ws[i].sval = -((1LL << 58) + (long long)i * 0x123456789LL + 7LL);
    }
    for (int i = 0; i < 4; i++) {
        long long expect = -((1LL << 58) + (long long)i * 0x123456789LL + 7LL);
        if (ws[i].tag != (unsigned char)(17 + i) || ws[i].sval != expect) return 45;
    }
    /* Volatile read-in-loop (must not hoist) and standalone volatile reads across types */
    volatile int vloop = 0;
    volatile double vd = 3.25;
    volatile _Bool vb = 1;
    int vsum = 0;
    for (int i = 0; i < 4; i++) {
        vloop = i + 1;
        vsum += vloop;
    }
    (void)vol_cell;
    (void)vloop;
    (void)vd;
    (void)vb;
    if (vsum != 10) return 46;
    return 0;
}

int check_regressions(void) {
    /* B01: array & fn-ptr typedefs of unnamed structs */
    typedef struct { int x; } Arr3[3];
    typedef struct { int x; } (*FnPtr)(int);
    if (sizeof(Arr3) != 12 || sizeof(FnPtr) != 4) return 1;
    /* B02: typedef aligned(8) */
    typedef int aint8 __attribute__((aligned(8)));
    struct TA { char c; aint8 x; };
    if (sizeof(struct TA) != 16 || offsetof(struct TA, x) != 8 || _Alignof(struct TA) != 8) return 2;
    /* B03: unnamed bitfields do not inflate alignment */
    struct UnnamedBF { char a; int :4; char b; };
    union UnnamedBFU { char c; int :4; };
    if (sizeof(struct UnnamedBF) != 3 || _Alignof(struct UnnamedBF) != 1) return 3;
    if (sizeof(union UnnamedBFU) != 1 || _Alignof(union UnnamedBFU) != 1) return 4;
    /* B04: argumentless aligned == wasm32 max alignment (16) */
    struct __attribute__((aligned)) BigAl { int x; };
    if (sizeof(struct BigAl) != 16 || _Alignof(struct BigAl) != 16) return 5;
    /* B06: 64-bit pointer subtraction without 32-bit sign wrap */
    typedef char (*BigRow)[0x60000000];
    BigRow br = (BigRow)(uintptr_t)0x10000000u;
    if ((int)((br + 2) - br) != 2) return 6;
    /* B08: C99 inline cross-TU function pointer identity */
    int (*ia)(int) = provider_inline_addr();
    int (*ib)(int) = &shared_inline_fn;
    if (ia != ib || ia(35) != 42) return 7;
    /* B09: volatile read preservation */
    (void)vol_cell;
    if (vol_cell % -1 != 0) return 8;
    /* B10: sscanf wide %ls / %lc writes 4-byte wchar_t */
    wchar_t w[5] = { 0xAAAA, 0xAAAA, 0xAAAA, 0xAAAA, 0xAAAA };
    if (sscanf("abc", "%ls", w) != 1 || w[0] != 'a' || w[2] != 'c' || w[3] != 0 || w[4] != 0xAAAA) return 9;
    /* B12 + libm + stdalign + fenv */
    if (!signbit(fmin(-0.0, +0.0)) || !signbit(fmin(+0.0, -0.0))) return 10;
    if (signbit(fmax(-0.0, +0.0)) || signbit(fmax(+0.0, -0.0))) return 11;
    if (fpclassify(1.0) != FP_NORMAL || fpclassify(0.0) != FP_ZERO || !isnormal(1.0)) return 12;
    if (fabs(cos(0.0) - 1.0) > 1e-12 || fabs(hypot(3.0, 4.0) - 5.0) > 1e-12) return 13;
    if (labs(-9L) != 9L || llabs(-9000000000LL) != 9000000000LL) return 14;
    if (fegetround() != FE_TONEAREST || alignof(double) != 8) return 15;
    /* B13: large hex-float exponent cancellation & strtof */
    char *hx = (char *)malloc(3 + 249999 + 10);
    if (!hx) return 16;
    hx[0] = '0'; hx[1] = 'x'; hx[2] = '1';
    memset(hx + 3, '0', 249999);
    memcpy(hx + 3 + 249999, "p-1000000", 10);
    double hv = strtod(hx, NULL);
    free(hx);
    if (hv != 0.0625 || strtof("0.0", NULL) != 0.0f) return 17;
    /* B15: 1-byte packed uint64_t bitfield does not touch trailing bytes */
    struct __attribute__((packed)) P1 { uint64_t a : 1; };
    struct __attribute__((packed)) PGuard { struct P1 p; uint8_t pad[8]; };
    struct PGuard pg;
    memset(&pg, 0x5A, sizeof(pg));
    pg.p.a = 1;
    if (sizeof(struct P1) != 1 || pg.p.a != 1) return 18;
    for (int i = 0; i < 8; i++) if (pg.pad[i] != 0x5A) return 19;
    /* B16: invalid %ls stops emitting trailing format characters */
    wchar_t badw[2] = { (wchar_t)0xD800, 0 };
    char fbuf[32];
    memset(fbuf, 'Z', sizeof(fbuf));
    if (snprintf(fbuf, sizeof(fbuf), "ok:%ls:TRAIL", badw) >= 0 || strstr(fbuf, "TRAIL") != NULL) return 20;
    /* B18, B19, B20 */
    if (check_const_div_guard(41, 0) != 42) return 21;
    if (check_if_label_jump(0) != 10 || check_if_label_jump(1) != 11) return 22;
    if (check_vla_with_goto(5) != 15 || check_vla_with_goto(-1) != 0) return 23;
    /* Constant sizeof/offsetof array bounds (including nested & anonymous members) */
    struct OffSub { int x; int y; };
    struct OffOuter {
        char tag;
        struct { int anon_a; int anon_b; };
        struct OffSub arr[3];
        long long tail;
    };
    char tail_buf[sizeof(struct OffOuter) - offsetof(struct OffOuter, tail)];
    char nested_buf[sizeof(struct OffOuter) - offsetof(struct OffOuter, arr[2].y)];
    char anon_buf[offsetof(struct OffOuter, anon_b) + 4];
    char mat_buf[2][sizeof(struct OffOuter) - offsetof(struct OffOuter, tail)];
    char (*ptr_buf)[sizeof(struct OffOuter) - offsetof(struct OffOuter, tail)] = mat_buf;
    if (sizeof(tail_buf) != 8) return 24;
    if (sizeof(nested_buf) != 16) return 25;
    if (sizeof(anon_buf) != 12) return 26;
    if (sizeof(mat_buf) != 16 || sizeof(*ptr_buf) != 8) return 27;
    memset(tail_buf, 0x33, sizeof(tail_buf));
    memset(ptr_buf[1], 0x44, sizeof(*ptr_buf));
    if ((unsigned char)tail_buf[7] != 0x33 || (unsigned char)mat_buf[1][7] != 0x44) return 28;
    return check_opt_regressions();
}

static void do_longjmp(jmp_buf env, int v) { longjmp(env, v); }

static int check_rearm_env(void) {
    jmp_buf env;
    volatile int stage = 0;
    if (setjmp(env)) { return stage + 100; }
    stage = 1;
    if (setjmp(env)) { return stage + 20; }
    stage = 2;
    do_longjmp(env, 1);
    return -1;
}

int check_setjmp_soundness(void) {
    /* Rest extent after if (setjmp(e) == 0) */
    {
        jmp_buf env;
        volatile int x = 0, n = 1;
        if (setjmp(env) == 0) { x = 10; }
        if (n) { n = 0; x += 5; do_longjmp(env, 2); }
        if (x != 15) return 1;
    }
    /* Sequential re-arming of the same jmp_buf */
    if (check_rearm_env() != 22) return 2;
    /* if (setjmp(e) == 0) A else B; rest */
    {
        jmp_buf env;
        volatile int out = 0;
        if (setjmp(env) == 0) { out = 1; do_longjmp(env, 1); out = 2; }
        else { out += 50; }
        out += 100;
        if (out != 151) return 6;
    }
    return 0;
}

static int cmp_i32(const void *a, const void *b) {
    int x = *(const int *)a, y = *(const int *)b;
    return (x > y) - (x < y);
}

int check_oom_qsort(void) {
    int arr[64];
    for (int i = 0; i < 64; i++) arr[i] = (i * 37 + 13) & 63;
    if (malloc(2 * 1024 * 1024) != NULL || errno != ENOMEM) return 1;
    void *held[32];
    int n = 0;
    while (n < 32) {
        void *q = malloc(65536);
        if (!q) break;
        held[n++] = q;
    }
    qsort(arr, 64, sizeof(int), cmp_i32);
    for (int i = 0; i < n; i++) free(held[i]);
    for (int i = 1; i < 64; i++) if (arr[i - 1] > arr[i]) return 2;
    void *ok = malloc(65536);
    if (!ok) return 3;
    free(ok);
    return 0;
}

#include <time.h>
#include <sys/types.h>
#include <sys/time.h>
#include <wctype.h>
#include <byteswap.h>
#include <endian.h>
#include <malloc.h>

static int atexit_order = 0;
static void on_exit_first(void) { atexit_order = atexit_order * 10 + 1; }
static void on_exit_second(void) { atexit_order = atexit_order * 10 + 2; }

int check_stdio_time_wchar(void) {
    /* stderr + stdout output */
    fprintf(stderr, "warn:%d", 7);
    fputs("!", stderr);
    printf("out=%s", "ok");
    /* fmemopen read/write + seek + ungetc */
    char mbuf[32] = "hello world";
    FILE *fm = fmemopen(mbuf, 11, "r+");
    if (!fm) return 1;
    char head[6] = {0};
    if (fread(head, 1, 5, fm) != 5 || strcmp(head, "hello") != 0) return 2;
    if (fseek(fm, 6, SEEK_SET) != 0 || ftell(fm) != 6) return 3;
    int ch = fgetc(fm);
    if (ch != 'w' || ungetc('W', fm) != 'W' || fgetc(fm) != 'W') return 4;
    fclose(fm);
    /* open_memstream */
    char *ms_buf = NULL;
    size_t ms_len = 0;
    FILE *ms = open_memstream(&ms_buf, &ms_len);
    if (!ms) return 5;
    fprintf(ms, "n=%d,x=%04x", 42, 0xab);
    fclose(ms);
    if (!ms_buf || ms_len != 11 || strcmp(ms_buf, "n=42,x=00ab") != 0) return 6;
    free(ms_buf);
    /* time.h deterministic UTC calendar + strftime + timegm + mktime */
    time_t ts = 1767225600; /* 2026-01-01 00:00:00 UTC */
    struct tm tm_val;
    if (!gmtime_r(&ts, &tm_val)) return 7;
    if (tm_val.tm_year != 126 || tm_val.tm_mon != 0 || tm_val.tm_mday != 1 || tm_val.tm_wday != 4) return 8;
    char tstr[64];
    if (strftime(tstr, sizeof(tstr), "%Y-%m-%d %H:%M:%S %Z", &tm_val) == 0) return 9;
    if (strcmp(tstr, "2026-01-01 00:00:00 UTC") != 0) return 10;
    if (timegm(&tm_val) != ts || mktime(&tm_val) != ts) return 11;
    /* wchar / wctype / UTF-8 conversion */
    if (!iswspace(L' ') || !iswalnum(L'9') || towupper(L'a') != L'A') return 12;
    wchar_t wbuf[16];
    size_t wn = mbstowcs(wbuf, "hi\xC3\xA9", 16);
    if (wn != 3 || wbuf[0] != L'h' || wbuf[1] != L'i' || wbuf[2] != 0xE9 || wcslen(wbuf) != 3) return 13;
    char back[16];
    size_t bn = wcstombs(back, wbuf, 16);
    if (bn != 4 || strcmp(back, "hi\xC3\xA9") != 0) return 14;
    if (wcwidth(L'A') != 1 || wcwidth(0x4E2D) != 2) return 15;
    /* byteswap / malloc_usable_size */
    if (bswap_32(0x12345678u) != 0x78563412u) return 16;
    void *blk = malloc(48);
    if (!blk || malloc_usable_size(blk) < 48) return 17;
    free(blk);
    return 0;
}

int check_exit_atexit(void) {
    atexit_order = 0;
    if (atexit(on_exit_first) != 0) return 1;
    if (atexit(on_exit_second) != 0) return 2;
    exit(42);
    return 99;
}
