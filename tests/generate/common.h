#include <stdint.h>
#include <stddef.h>
#include <string.h>
#include <stdlib.h>
#include <stdarg.h>
#include <setjmp.h>
#include <limits.h>

typedef unsigned int U;
typedef unsigned long long Wide;
typedef U (*Combine)(U, U);
typedef struct Pair { uint8_t tag; U value; int16_t delta; } Pair;
typedef struct Box { Pair pair; U numbers[3]; } Box;
typedef union Storage { U value; uint8_t bytes[4]; } Storage;

_Static_assert(CHAR_BIT==8 && sizeof(U)==4 && sizeof(Wide)==8 && sizeof(short)==2, "integer model");
_Static_assert(sizeof(Pair)==12 && offsetof(Pair,value)==4 && offsetof(Pair,delta)==8, "record layout");
_Static_assert(__BYTE_ORDER__ == __ORDER_LITTLE_ENDIAN__, "byte order");

extern const U data[8];
extern const U *const middle;
extern Combine const operations[2];
U combine(U a, U b);
U dispatch(Combine fn, U a, U b);
U add_many(U n, ...);
U weighted(U count, ...);
Pair adjust(Pair old, U n);
U descend(U a, U depth);
int ascending(const void *a, const void *b);
void escape(jmp_buf target, U n, volatile U *out);
void run_all(U *out, U salt);
