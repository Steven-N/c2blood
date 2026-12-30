/* c2blood private compatibility shim for musl 1.2.6 getopt.c.
 * SPDX-License-Identifier: MIT
 *
 * Isolated under __c2private__/c2libc_getopt/ and never visible to user TUs.
 */
#ifndef _C2BLOOD_MUSL_GETOPT_LOCALE_IMPL_H
#define _C2BLOOD_MUSL_GETOPT_LOCALE_IMPL_H

#include <stdlib.h>

static inline const char *__lctrans_cur(const char *msg)
{
    return msg;
}

#ifndef weak_alias
#define weak_alias(old, new) \
    extern __typeof(old) new __attribute__((__weak__, __alias__(#old)))
#endif

#endif
