/* VLA bounds are evaluated once, even if the variable changes before sizeof. */
#include <stdio.h>
#include <stdint.h>
static int sum(int count) {
    uint16_t items[count];
    int n2 = count + 2;
    unsigned char marks[n2];
    int total = 0;
    for (int i = 0; i < count; i++) {
        items[i] = (uint16_t)(i * 3);
        marks[i + 2] = (unsigned char)i;
    }
    ++count;
    n2 = 1;
    for (unsigned i = 0; i < sizeof items / sizeof *items; i++)
        total += items[i] + marks[i + 2];
    return total + (int)sizeof(marks) + (int)sizeof(items);
}
/* 16 MiB of allocations over time. At most one 4 KiB array is live. */
static int repeat(int n, int until) {
    int check = 0;
    for (int k = 0; k < 4096; k++) {
        int scratch[n];
        scratch[0] = k;
        scratch[n-1] = n;
        if (k == until) return check + scratch[0];
        if ((k & 1) == 0) continue;
        check += scratch[n-1] + scratch[0];
    }
    return check;
}
/* A jump inside an if must preserve array contents and the captured size. */
static int across_labels(int n) {
    int a[n];
    int x = 0;
    a[n-1] = 2;
    if (0)
    enter:
        a[sizeof(a) / sizeof(int) - 1] += n;
    if (n-- > 0) goto enter;
    x = a[sizeof(a) / sizeof(int) - 1];
    return x;
}
static int sibling_scopes(int n) {
    int x = 0;
    { char a[n]; a[n-1] = 4; x += a[n-1]; }
    { char b[n]; b[n-1] = 7; x += b[n-1]; }
    return x;
}
int main(void) {
    printf("%d %d\n", across_labels(12), sibling_scopes(65536));
    printf("%d %d\n", repeat(1024, -1), repeat(1024, 3073));
    for (int i = 1; i < 25; ++i) printf("%d\n", sum(i));
    return 0;
}
