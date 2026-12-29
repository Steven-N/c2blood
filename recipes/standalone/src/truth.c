/* A four-byte pointer relocation must never overwrite adjacent one-byte fields. */
#include <stdbool.h>
#include <stdio.h>

static int object;
static void callback(void) {}
struct Flags {
    bool ok;
    unsigned char a, b, c;
    bool callable;
    unsigned char d, e, f;
};
static struct Flags flags = {&object, 11, 22, 33, callback, 44, 55, 66};
static int wide[] = {(bool)&object, (bool)callback, (bool)(void *)0};
static unsigned char narrow[] = {(bool)&object, 9, 8, 7};
static bool floats[] = {0.0, -0.1, 2.50f, 0x1p-200, -0.0};
static int table[] = {2, 4, 6, 8, 10};
static int *p = 2 + table;
static int *q = &1[table];

static void show(const struct Flags *f) {
    printf("%d %d %d %d %d %d %d %d\n", f->ok, f->a, f->b, f->c,
           f->callable, f->d, f->e, f->f);
}

int main(void) {
    const struct Flags local = {"constant", 1, 2, 3, callback, 4, 5, 6};
    show(&flags);
    show(&local);
    printf("%d %d %d %d %d %d %d\n", wide[0], wide[1], wide[2],
           narrow[0], narrow[1], narrow[2], narrow[3]);
    for (int i = 0; i < 5; ++i) printf("%d\n", floats[i]);
    printf("%d %d\n", *p, *q);
    return 0;
}
