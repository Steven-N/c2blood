/* c2blood private compatibility shim for musl 1.2.6 getopt.c and getopt_long.c.
 * SPDX-License-Identifier: MIT
 *
 * Isolated under __c2private__/<unit>/ and never visible to user TUs.
 * Routes getopt diagnostics directly to the active c2blood stderr sink
 * (`stdio`, `os_stdio`, or `capture`) via standard fputs/fwrite/putc.
 */
#ifndef _C2BLOOD_MUSL_GETOPT_STDIO_IMPL_H
#define _C2BLOOD_MUSL_GETOPT_STDIO_IMPL_H

#include <stddef.h>
#include <stdio.h>

#ifndef FLOCK
#define FLOCK(f) do { (void)(f); } while (0)
#endif

#ifndef FUNLOCK
#define FUNLOCK(f) do { (void)(f); } while (0)
#endif

#ifndef weak_alias
#define weak_alias(old, new) \
    extern __typeof(old) new __attribute__((__weak__, __alias__(#old)))
#endif

void __getopt_msg(const char *a, const char *b, const char *c, size_t l);

#endif
