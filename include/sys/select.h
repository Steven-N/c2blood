/* cenv/include/sys/select.h: written by hand for the 32-bit target of the port. Constants follow macOS. */
#pragma once
#include <_types.h>
#include <stdint.h>
#include <sys/types.h>
#include <sys/time.h>

#define FD_SETSIZE 1024

typedef struct fd_set {
    int32_t fds_bits[32];
} fd_set;

#define FD_ZERO(p) ((void)__builtin_memset((p), 0, sizeof(*(p))))
#define FD_SET(fd, p) \
    ((void)((p)->fds_bits[(unsigned int)(fd) >> 5] |= (int32_t)(1U << ((unsigned int)(fd) & 31U))))
#define FD_CLR(fd, p) \
    ((void)((p)->fds_bits[(unsigned int)(fd) >> 5] &= ~(int32_t)(1U << ((unsigned int)(fd) & 31U))))
#define FD_ISSET(fd, p) \
    ((((p)->fds_bits[(unsigned int)(fd) >> 5] & (int32_t)(1U << ((unsigned int)(fd) & 31U))) != 0))
#define FD_COPY(src, dst) ((void)__builtin_memcpy((dst), (src), sizeof(*(dst))))

int select(int, fd_set *, fd_set *, fd_set *, struct timeval *);
