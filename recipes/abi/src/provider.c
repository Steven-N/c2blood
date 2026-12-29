#include "probe.h"
static uint32_t bias = BASE;
int values[4] = { 0, 6, 7, 8 };
__attribute__((constructor)) static void prepare(void) { values[0] = 13; }
uint32_t invoke(uint32_t a) { return a + bias; }
uint32_t (*route)(uint32_t) = invoke;
