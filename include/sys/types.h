/* cenv/include/sys/types.h: written by hand for the 32-bit target of the port. Constants and layouts follow macOS. */
#pragma once
#include <_types.h>
#ifndef _C2_FD_SET_DEFINED
#define _C2_FD_SET_DEFINED
#ifndef FD_SETSIZE
#define FD_SETSIZE 1024
#endif
typedef struct fd_set {
    int fds_bits[32];
} fd_set;
#define FD_ZERO(p) ((void)__builtin_memset((p), 0, sizeof(*(p))))
#define FD_SET(fd, p) \
    ((void)((p)->fds_bits[(unsigned int)(fd) >> 5] |= (int)(1U << ((unsigned int)(fd) & 31U))))
#define FD_CLR(fd, p) \
    ((void)((p)->fds_bits[(unsigned int)(fd) >> 5] &= ~(int)(1U << ((unsigned int)(fd) & 31U))))
#define FD_ISSET(fd, p) \
    ((((p)->fds_bits[(unsigned int)(fd) >> 5] & (int)(1U << ((unsigned int)(fd) & 31U))) != 0))
#define FD_COPY(src, dst) ((void)__builtin_memcpy((dst), (src), sizeof(*(dst))))
#endif
