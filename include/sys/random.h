/* cenv/include/sys/random.h: written by hand for the 32-bit target of the port. Constants and layouts follow macOS. */
#pragma once
#include <_types.h>
#include <sys/types.h>

#define GRND_NONBLOCK 0x0001u
#define GRND_RANDOM   0x0002u
#define GRND_INSECURE 0x0004u

int getentropy(void *, size_t);
ssize_t getrandom(void *, size_t, unsigned int);
