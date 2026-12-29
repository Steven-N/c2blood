#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include <limits.h>
#include <stdarg.h>

typedef struct { uint8_t tag; uint32_t count; uint16_t left; } Padded;
typedef union { uint32_t word; unsigned char bytes[4]; } Storage;
enum Mode { match = -3, loop = 7 };
extern int values[4];
extern uint32_t (*route)(uint32_t);
uint32_t invoke(uint32_t);
