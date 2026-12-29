/* A zero-test protects an indirect call. A second jump can cross the first group. */
#include <stdio.h>
#include <setjmp.h>
struct context { jmp_buf fallback; volatile int status; };
typedef void (*work)(struct context *, int);
static void run(struct context *c, int x) {
    c->status = x;
    if (x < 0) longjmp(c->fallback, 0);
    c->status += 42;
}
static int call(work f, int arg) {
    struct context c;
    if (setjmp(c.fallback) == 0) f(&c, arg);
    return c.status;
}
static int nested(int outer) {
    jmp_buf a, b;
    volatile int value = -1;
    if (!setjmp(a)) {
        if (setjmp(b) == 0) {
            if (outer) longjmp(a, 1);
            longjmp(b, 1);
        }
        value = 2;
    }
    return value;
}
int main(void) {
    printf("%d %d %d %d\n", call(run, -3), call(run, 8), nested(0), nested(1));
    return 0;
}
