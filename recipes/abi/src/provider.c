#include "probe.h"
static uint32_t bias = BASE;
int values[4] = { 0, 6, 7, 8 };
__attribute__((constructor)) static void prepare(void) { values[0] = 13; }
uint32_t invoke(uint32_t a) { return a + bias; }
uint32_t (*route)(uint32_t) = invoke;

struct Cell { int value; struct Cell *next; };
static struct Cell cell = {42, 0};
struct Cell *first_cell(void) { cell.next = &cell; return &cell; }
int cell_value(struct Cell *p) { return p->next->value; }
int (*provider_inline_addr(void))(int) { return &shared_inline_fn; }
