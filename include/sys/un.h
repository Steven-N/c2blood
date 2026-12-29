/* cenv/include/sys/un.h: written by hand for the 32-bit target of the port. */
#pragma once
#include <sys/socket.h>

struct sockaddr_un {
    sa_family_t sun_family;
    char        sun_path[108];
};

#define SUN_LEN(su) (__builtin_offsetof(struct sockaddr_un, sun_path) + __builtin_strlen((su)->sun_path))
