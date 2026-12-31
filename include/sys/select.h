/* cenv/include/sys/select.h: written by hand for the 32-bit target of the port. Constants follow macOS. */
#pragma once
#include <_types.h>
#include <stdint.h>
#include <sys/types.h>
#include <sys/time.h>

int select(int, fd_set *, fd_set *, fd_set *, struct timeval *);
