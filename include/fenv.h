/* cenv/include/fenv.h: minimal C99 floating-point environment header (round-to-nearest). */
#pragma once
typedef unsigned int fenv_t;
typedef unsigned int fexcept_t;
#define FE_INVALID 0x01
#define FE_DIVBYZERO 0x02
#define FE_OVERFLOW 0x04
#define FE_UNDERFLOW 0x08
#define FE_INEXACT 0x10
#define FE_ALL_EXCEPT 0x1f
#define FE_TONEAREST 0
#define FE_DOWNWARD 1
#define FE_UPWARD 2
#define FE_TOWARDZERO 3
int feclearexcept(int);
int fetestexcept(int);
int fegetround(void);
int fesetround(int);
