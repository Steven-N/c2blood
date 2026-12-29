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
int main(void) {
    for (int i = 1; i < 25; ++i) printf("%d\n", sum(i));
    return 0;
}
