/* The lifetime of an object in an initializer depends on its enclosing scope. */
#include <stdio.h>

struct Pointers { int *a, *b; };
static struct Pointers saved = {&(int){3}, (int[]){1, 2, 3}};

static int step(int n) {
    struct Pointers local = {&(int){3}, (int[]){1, 2, 3}};
    *local.a += n;
    local.b[2] += n;
    *saved.a += n;
    saved.b[2] += n;
    return 100 * (*local.a + local.b[2]) + *saved.a + saved.b[2];
}

struct Pack { const int *value; };
static int number = 43;
static const int other = 17;
static struct Pack writable = {&number};
static const struct Pack readonly = {&other};
struct Mixed { const struct Pack *a, *b; int count; };

static int check(int n) {
    /* Discovering a dynamic field must preserve both dependencies' relocations. */
    struct Mixed info = {&writable, &readonly, n};
    return *info.a->value + *info.b->value + info.count;
}

int main(void) {
    for (int i = 0; i < 5; ++i) printf("%d %d\n", step(i), check(i));
    return 0;
}
