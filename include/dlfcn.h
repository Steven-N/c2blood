/* cenv/include/dlfcn.h: written by hand for the 32-bit target of the port. Constants follow macOS. */
#pragma once

#define RTLD_LAZY     0x1
#define RTLD_NOW      0x2
#define RTLD_LOCAL    0x4
#define RTLD_GLOBAL   0x8

#define RTLD_NEXT     ((void *)-1)
#define RTLD_DEFAULT  ((void *)-2)

void *dlopen(const char *filename, int flags);
void *dlsym(void *handle, const char *symbol);
int dlclose(void *handle);
char *dlerror(void);
