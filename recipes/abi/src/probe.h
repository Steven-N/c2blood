#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include <limits.h>
#include <stdarg.h>

typedef struct { uint8_t tag; uint32_t count; uint16_t left; } Padded;
typedef union { uint32_t word; unsigned char bytes[4]; } Storage;
typedef struct { unsigned flags : 3; unsigned kind : 5; } PackedBits;
enum Mode { match = -3, loop = 7 };
extern int values[4];
extern uint32_t (*route)(uint32_t);
uint32_t invoke(uint32_t);
inline int shared_inline_fn(int x) { return x + 7; }
int (*provider_inline_addr(void))(int);
