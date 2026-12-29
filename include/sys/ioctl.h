/* cenv/include/sys/ioctl.h: written by hand for the 32-bit target of the port. Constants follow macOS. */
#pragma once
#include <_types.h>
#include <sys/types.h>

#define IOCPARM_MASK 0x1fffUL
#define IOC_VOID     0x20000000UL
#define IOC_OUT      0x40000000UL
#define IOC_IN       0x80000000UL
#define IOC_INOUT    (IOC_IN | IOC_OUT)

#define _IOC(inout, group, num, len) \
    ((unsigned long)((inout) | (((unsigned long)(len) & IOCPARM_MASK) << 16) | \
                     ((unsigned long)(group) << 8) | (unsigned long)(num)))
#define _IO(g, n)      _IOC(IOC_VOID, (g), (n), 0)
#define _IOR(g, n, t)  _IOC(IOC_OUT, (g), (n), sizeof(t))
#define _IOW(g, n, t)  _IOC(IOC_IN, (g), (n), sizeof(t))
#define _IOWR(g, n, t) _IOC(IOC_INOUT, (g), (n), sizeof(t))

#define FIOCLEX  _IO('f', 1)
#define FIONCLEX _IO('f', 2)
#define FIONREAD _IOR('f', 127, int)
#define FIONBIO  _IOW('f', 126, int)

int ioctl(int, unsigned long, ...);
