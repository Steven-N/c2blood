/* cenv/include/malloc.h: written by hand for the 32-bit target of the port. */
#pragma once
#include <stdlib.h>
size_t malloc_usable_size(void *);
void *memalign(size_t, size_t);
void *valloc(size_t);
