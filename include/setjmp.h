/* cenv/include/setjmp.h: written by hand for the 32-bit target of the port. Constants and layouts follow macOS. */
#pragma once
/* c2blood supports structured if (setjmp(env)) landing pads. */
typedef int jmp_buf[48];
typedef int sigjmp_buf[49];
int setjmp(jmp_buf) __attribute__((returns_twice));
__attribute__((noreturn)) void longjmp(jmp_buf, int);
int _setjmp(jmp_buf) __attribute__((returns_twice));
__attribute__((noreturn)) void _longjmp(jmp_buf, int);
int sigsetjmp(sigjmp_buf, int) __attribute__((returns_twice));
__attribute__((noreturn)) void siglongjmp(sigjmp_buf, int);
