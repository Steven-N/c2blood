/* cenv/include/sys/uio.h: written by hand for the 32-bit target of the port. */
#pragma once
#include <sys/types.h>

struct iovec {
    void *iov_base;
    size_t iov_len;
};

#ifndef IOV_MAX
#define IOV_MAX 1024
#endif

ssize_t readv(int, const struct iovec *, int);
ssize_t writev(int, const struct iovec *, int);
