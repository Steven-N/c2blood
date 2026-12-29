/* cenv/include/poll.h: written by hand for the 32-bit target of the port. Constants follow macOS. */
#pragma once

typedef unsigned int nfds_t;

#define POLLIN     0x0001
#define POLLPRI    0x0002
#define POLLOUT    0x0004
#define POLLERR    0x0008
#define POLLHUP    0x0010
#define POLLNVAL   0x0020
#define POLLRDNORM 0x0040
#define POLLWRNORM POLLOUT
#define POLLRDBAND 0x0080
#define POLLWRBAND 0x0100

struct pollfd {
    int   fd;
    short events;
    short revents;
};

int poll(struct pollfd *, nfds_t, int);
